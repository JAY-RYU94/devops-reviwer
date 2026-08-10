from __future__ import annotations

import argparse
import asyncio
import logging
import os
from dataclasses import replace

from .clients import AzureDevOpsClient, OpenAICompatibleClient
from .config import Settings
from .comment_templates import ReviewCommentBuilder, finding_stage
from .policy import ReviewPolicy
from .review import build_review_id
from .sanitization import SecretMasker
from .workflow import review_with_codebase_context

log = logging.getLogger(__name__)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Review an Azure DevOps pull request with an OpenAI-compatible model.")
    result.add_argument("--project", default=os.environ.get("AZDO_PROJECT") or os.environ.get("SYSTEM_TEAMPROJECT"))
    result.add_argument("--repository-id", default=os.environ.get("AZDO_REPOSITORY_ID") or os.environ.get("BUILD_REPOSITORY_ID"))
    result.add_argument("--pull-request-id", type=int, default=os.environ.get("AZDO_PULL_REQUEST_ID") or os.environ.get("SYSTEM_PULLREQUEST_PULLREQUESTID"))
    return result


async def review_pull_request(settings: Settings, project: str, repository_id: str, pr_id: int) -> int:
    azdo = AzureDevOpsClient(settings)
    llm: OpenAICompatibleClient | None = None
    try:
        review_input = await azdo.fetch_review_input(project, repository_id, pr_id, settings.max_changed_files, settings.max_file_chars, settings.max_commits)
        policy_path = ReviewPolicy.repository_path(settings.review_policy_path, settings.repository_root)
        policy_content = await azdo.fetch_repository_file(
            project,
            repository_id,
            policy_path,
            review_input.pull_request.target_commit,
        )
        policy = ReviewPolicy.from_yaml(policy_content)
        review_input = replace(review_input, files=policy.filter_files(review_input.files), coding_rules=policy.coding_rules)
        review_input = SecretMasker().sanitize(review_input)
        source_commit = review_input.pull_request.source_commit
        review_id = build_review_id(
            source_commit,
            review_input.pull_request.target_commit,
            policy.fingerprint(),
            settings.openai_model,
        )
        markers = await azdo.review_markers(project, repository_id, pr_id, review_id)
        if "review-blocked" in markers:
            log.error("PR %s source commit %s was already reviewed and blocked.", pr_id, source_commit)
            return 1
        if "review-complete" in markers:
            log.info("PR %s source commit %s was already reviewed; skipping.", pr_id, source_commit)
            return 0
        if not review_input.files:
            log.info("PR %s has no reviewable changed text files; skipping.", pr_id)
            return 0
        if not review_input.ai_user:
            raise RuntimeError(f"PR {pr_id} does not have an AI request user")
        llm = OpenAICompatibleClient(settings, review_input.ai_user)
        result = await review_with_codebase_context(llm, review_input, settings, policy)
        result = replace(result, findings=policy.filter_findings(result.findings))
        result = SecretMasker().sanitize_result(result)
        comments = ReviewCommentBuilder()
        changed_files = {file.path: file for file in review_input.files}
        if "summary" not in markers:
            await azdo.post_comment(project, repository_id, pr_id, comments.summary(review_input.pull_request, result, source_commit, review_id))
        for finding in result.findings:
            if finding_stage(finding) in markers:
                continue
            await azdo.post_comment(
                project,
                repository_id,
                pr_id,
                comments.inline_finding(finding, source_commit, review_id),
                file_path=finding.file,
                line=None if changed_files[finding.file].is_deleted else finding.line,
            )
        blocked = [finding for finding in result.findings if finding.severity in policy.blocking_severities]
        # The outcome marker is intentionally posted last, after all finding comments.
        await azdo.post_comment(project, repository_id, pr_id, comments.completion(source_commit, review_id, blocked=bool(blocked)))
        log.info("PR %s reviewed; posted %d findings.", pr_id, len(result.findings))
        if blocked:
            log.error("PR %s has %d finding(s) that match blocking_severities.", pr_id, len(blocked))
            return 1
        return 0
    finally:
        clients = [azdo.close()]
        if llm is not None:
            clients.append(llm.close())
        await asyncio.gather(*clients)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(message)s")
    args = parser().parse_args()
    settings = Settings.from_env()
    missing = settings.missing()
    required_args = {"--project": args.project, "--repository-id": args.repository_id, "--pull-request-id": args.pull_request_id}
    missing.extend(name for name, value in required_args.items() if not value)
    if missing:
        parser().error(f"missing required configuration: {', '.join(missing)}")
    raise SystemExit(asyncio.run(review_pull_request(settings, args.project, args.repository_id, args.pull_request_id)))
