from __future__ import annotations

from base64 import b64encode
import json
import re
from typing import Any

import httpx
from pydantic import ValidationError
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from .config import Settings
from .review import ChangedFile, CommitContext, PullRequestContext, ReviewInput, ReviewResult, parse_review_result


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
        iteration_id = iterations["value"][-1]["id"]
        changes = await self._get(
            f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/iterations/{iteration_id}/changes",
            **{"$top": str(max_files)},
        )
        files: list[ChangedFile] = []
        for change in changes.get("changeEntries", []):
            if change.get("changeType") == "delete":
                continue
            item = change.get("item", {})
            path = item.get("path")
            if not path or item.get("gitObjectType") != "blob":
                continue
            after = await self._item_content(project, repository_id, path, source_commit)
            before = await self._item_content(project, repository_id, path, target_commit, allow_missing=True)
            if after is not None and (before or "") != after:
                files.append(ChangedFile(path, (before or "")[:max_chars], after[:max_chars]))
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

    async def review_markers(self, project: str, repository_id: str, pr_id: int, source_commit: str) -> set[str]:
        threads = await self._get(f"/{project}/_apis/git/repositories/{repository_id}/pullRequests/{pr_id}/threads")
        pattern = re.compile(r"ai-reviewer:([a-z0-9-]+):source-commit=" + re.escape(source_commit))
        return {
            match.group(1)
            for thread in threads.get("value", [])
            for comment in thread.get("comments", [])
            for match in pattern.finditer(comment.get("content", ""))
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
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            base_url=settings.openai_base_url,
            headers={"Authorization": f"Bearer {settings.openai_api_key}"}, timeout=90,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def review_result(self, prompt: str, known_paths: set[str]) -> ReviewResult:
        retry_errors = (httpx.HTTPError, json.JSONDecodeError, ValidationError)
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.settings.max_retries),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type(retry_errors),
            reraise=True,
        ):
            with attempt:
                response = await self.client.post("/chat/completions", json={
            "model": self.settings.openai_model,
            "messages": [{"role": "system", "content": "You return valid JSON and no markdown."}, {"role": "user", "content": prompt}],
            "temperature": 0.1,
                })
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                return parse_review_result(content, known_paths)
        raise RuntimeError("Unreachable retry state")
