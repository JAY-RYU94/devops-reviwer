from __future__ import annotations

import asyncio
from base64 import b64encode
import json
import re
from typing import Any, Callable, TypeVar

import httpx
from openai import APIError, OpenAI
from pydantic import ValidationError
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from .config import Settings
from .review import ContextRequest, ChangedFile, CommitContext, PullRequestContext, ReviewInput, ReviewResult, parse_context_requests, parse_review_result

T = TypeVar("T")

_PROFILE_USER_PATTERN = re.compile(r"(?:^|[\\/])([0-9]{1,64})$")


def extract_profile_user(profile: str) -> str:
    """Extract the numeric account portion from an Azure DevOps profile name."""
    match = _PROFILE_USER_PATTERN.search((profile or "").strip())
    if not match:
        raise ValueError(
            "Azure DevOps profile must be a numeric account or end with "
            "a numeric account, for example ASIA\\250213"
        )
    return match.group(1)


def exact_endpoint_hook(endpoint: str) -> Callable[[httpx.Request], None]:
    """Keep the SDK call surface while posting to a non-standard exact endpoint."""
    endpoint_url = httpx.URL(endpoint)

    def rewrite_url(request: httpx.Request) -> None:
        request.url = endpoint_url

    return rewrite_url


class AzureDevOpsClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        token = b64encode(f":{settings.azdo_pat}".encode()).decode()
        self.client = client or httpx.AsyncClient(
            base_url=settings.azdo_collection_url,
            headers={"Authorization": f"Basic {token}"}, timeout=30,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _get(self, url: str, **params: str) -> Any:
        response = await self.client.get(url, params={"api-version": "7.0", **params})
        response.raise_for_status()
        return response.json()

    async def fetch_review_input(self, project: str, repository_id: str, pr_id: int, max_files: int, max_chars: int, max_commits: int) -> ReviewInput:
        pr = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}")
        created_by = pr.get("createdBy") or {}
        creator_profile = created_by.get("uniqueName") or created_by.get("directoryAlias") or ""
        try:
            ai_user = extract_profile_user(str(creator_profile))
        except ValueError as error:
            raise RuntimeError(
                f"PR {pr_id} creator profile does not contain a numeric account id"
            ) from error
        source_commit = pr["lastMergeSourceCommit"]["commitId"]
        target_commit = pr["lastMergeTargetCommit"]["commitId"]
        commit_response = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/commits", **{"$top": str(max_commits)})
        commits = [
            CommitContext(
                commit_id=commit.get("commitId", ""),
                message=commit.get("comment", "").replace("\n", " ")[:500],
                author=commit.get("author", {}).get("name", "Unknown"),
            )
            for commit in commit_response.get("value", [])
        ]
        iterations = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/iterations")
        iteration = iterations["value"][-1]
        iteration_id = iteration["id"]
        comparison_base = iteration.get("commonRefCommit", {}).get("commitId")
        if not comparison_base:
            iteration = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/iterations/{iteration_id}")
            comparison_base = iteration.get("commonRefCommit", {}).get("commitId")
        if not comparison_base:
            raise RuntimeError(f"PR {pr_id} iteration {iteration_id} has no common reference commit")
        changes = await self._get(
            f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/iterations/{iteration_id}/changes",
            **{"$top": str(max_files), "$compareTo": "0"},
        )
        files: list[ChangedFile] = []
        for change in changes.get("changeEntries", []):
            item = change.get("item", {})
            path = item.get("path")
            object_type = item.get("gitObjectType")
            if not path or (object_type and object_type != "blob"):
                continue
            change_types = {part.strip().lower() for part in change.get("changeType", "").split(",")}
            is_deleted = "delete" in change_types
            before_path = change.get("originalPath") or path
            previous_path = before_path if before_path != path else None
            before = await self._item_content(project, repository_id, before_path, comparison_base, allow_missing=True)
            after = None if is_deleted else await self._item_content(project, repository_id, path, source_commit, allow_missing=True)
            if after is not None and ((before or "") != after or previous_path):
                files.append(
                    ChangedFile(
                        path,
                        (before or "")[:max_chars],
                        after[:max_chars],
                        previous_path=previous_path,
                    )
                )
            elif is_deleted and before is not None:
                files.append(ChangedFile(path, before[:max_chars], "", is_deleted=True))
        return ReviewInput(
            pull_request=PullRequestContext(
                pull_request_id=pr_id,
                title=pr.get("title", ""),
                description=pr.get("description", ""),
                source_branch=pr.get("sourceRefName", ""),
                target_branch=pr.get("targetRefName", ""),
                source_commit=source_commit,
                target_commit=target_commit,
                commits=commits,
            ),
            files=files,
            ai_user=ai_user,
        )

    async def _item_content(self, project: str, repository_id: str, path: str, commit: str, allow_missing: bool = False) -> str | None:
        response = await self.client.get(
            f"/{project}/_apis/git/repositories/{repository_id}/items",
            params={"path": path, "includeContent": "true", "$format": "text", "versionDescriptor.version": commit, "versionDescriptor.versionType": "commit", "api-version": "7.0"},
        )
        if allow_missing and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.text

    async def fetch_repository_file(self, project: str, repository_id: str, path: str, commit: str) -> str | None:
        return await self._item_content(project, repository_id, path, commit, allow_missing=True)

    async def authenticated_user_id(self) -> str:
        connection = await self._get("/_apis/connectionData", connectOptions="1")
        user_id = connection.get("authenticatedUser", {}).get("id")
        if not user_id:
            raise RuntimeError("Azure DevOps connection data did not include an authenticated user id")
        return user_id

    async def review_markers(self, project: str, repository_id: str, pr_id: int, review_id: str) -> set[str]:
        threads = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/threads")
        author_id = (await self.authenticated_user_id()).casefold()
        pattern = re.compile(
            r"<!--\s*ai-reviewer:([a-z0-9-]+):review-id="
            + re.escape(review_id)
            + r"\s*-->\s*$"
        )
        return {
            match.group(1)
            for thread in threads.get("value", [])
            for comment in thread.get("comments", [])
            if str(comment.get("author", {}).get("id", "")).casefold() == author_id
            for match in pattern.finditer(comment.get("content") or "")
        }

    async def post_comment(self, project: str, repository_id: str, pr_id: int, content: str, *, file_path: str | None = None, line: int | None = None) -> None:
        payload: dict[str, Any] = {"comments": [{"parentCommentId": 0, "content": content, "commentType": 1}], "status": 1}
        if file_path and line:
            payload["threadContext"] = {
                "filePath": file_path,
                "rightFileStart": {"line": line, "offset": 1},
                "rightFileEnd": {"line": line, "offset": 1},
            }
        response = await self.client.post(
            f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/threads",
            params={"api-version": "7.0"},
            json=payload,
        )
        response.raise_for_status()


class OpenAICompatibleClient:
    def __init__(self, settings: Settings, user: str, client: OpenAI | None = None):
        self.settings = settings
        self.user = user
        if client is None:
            http_client_without_ssl_verify = httpx.Client(
                verify=False,
                timeout=90,
                event_hooks={"request": [exact_endpoint_hook(settings.openai_base_url)]},
            )
            client = OpenAI(
                http_client=http_client_without_ssl_verify,
                base_url=settings.openai_base_url,
                api_key="",
                max_retries=0,
            )
        self.client = client

    async def close(self) -> None:
        await asyncio.to_thread(self.client.close)

    async def _structured_result(self, prompt: str, parser: Callable[[str], T]) -> T:
        if len(prompt) > self.settings.max_prompt_chars:
            raise RuntimeError(
                f"model prompt has {len(prompt)} characters; limit is {self.settings.max_prompt_chars}"
            )
        retry_errors = (APIError, json.JSONDecodeError, ValidationError)
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.settings.max_retries),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type(retry_errors),
            reraise=True,
        ):
            with attempt:
                response = await asyncio.to_thread(
                    self.client.chat.completions.create,
                    model=self.settings.openai_model,
                    messages=[
                        {"role": "system", "content": "You return valid JSON and no markdown."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1,
                    user=self.user,
                )
                content = response.choices[0].message.content
                if content is None:
                    raise json.JSONDecodeError("model returned empty content", "", 0)
                return parser(content)
        raise RuntimeError("Unreachable retry state")

    async def context_requests(self, prompt: str, max_requests: int) -> list[ContextRequest]:
        return await self._structured_result(
            prompt,
            lambda content: parse_context_requests(content, max_requests),
        )

    async def review_result(self, prompt: str, known_paths: set[str]) -> ReviewResult:
        return await self._structured_result(
            prompt,
            lambda content: parse_review_result(content, known_paths),
        )
