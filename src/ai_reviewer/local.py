from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
from dataclasses import asdict, replace
from pathlib import Path

from .clients import OpenAICompatibleClient, extract_profile_user
from .comment_templates import ReviewCommentBuilder
from .config import Settings
from .policy import ReviewPolicy
from .review import ChangedFile, CommitContext, PullRequestContext, ReviewInput, ReviewResult, build_review_batches, build_review_id, parse_review_result
from .sanitization import SecretMasker
from .workflow import review_with_codebase_context


def git(*args: str, allow_failure: bool = False) -> str:
    result = subprocess.run(["git", *args], text=True, capture_output=True, check=False)
    if result.returncode and not allow_failure:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def git_review_input(base: str, head: str, title: str, description: str, max_files: int, max_chars: int, max_commits: int) -> ReviewInput:
    target_commit = git("merge-base", base, head).strip()
    source_commit = git("rev-parse", head).strip()
    changes = git(
        "diff",
        "--name-status",
        "--find-renames",
        "--diff-filter=ACMRD",
        target_commit,
        source_commit,
    ).splitlines()[:max_files]
    files: list[ChangedFile] = []
    for change in changes:
        fields = change.split("\t")
        status = fields[0]
        if status.startswith(("C", "R")):
            before_path, path = fields[1:3]
        else:
            before_path = path = fields[1]
        is_added = status.startswith("A")
        is_deleted = status.startswith("D")
        previous_path = f"/{before_path.lstrip('/')}" if before_path != path else None
        before = "" if is_added else git("show", f"{target_commit}:{before_path}", allow_failure=True)[:max_chars]
        after = "" if is_deleted else git("show", f"{source_commit}:{path}", allow_failure=True)[:max_chars]
        if before != after or previous_path:
            files.append(
                ChangedFile(
                    f"/{path.lstrip('/')}",
                    before,
                    after,
                    is_deleted=is_deleted,
                    previous_path=previous_path,
                )
            )
    commits = []
    for line in git("log", f"--max-count={max_commits}", "--format=%H%x1f%an%x1f%s", f"{target_commit}..{source_commit}").splitlines():
        commit_id, author, message = line.split("\x1f", 2)
        commits.append(CommitContext(commit_id, message, author))
    return ReviewInput(
        pull_request=PullRequestContext(
            pull_request_id=0,
            title=title,
            description=description,
            source_branch=head,
            target_branch=base,
            source_commit=source_commit,
            target_commit=target_commit,
            commits=commits,
        ),
        files=files,
    )


def markdown_report(review_input: ReviewInput, result: ReviewResult, review_id: str) -> str:
    builder = ReviewCommentBuilder()
    source_commit = review_input.pull_request.source_commit
    parts = [builder.summary(review_input.pull_request, result, source_commit, review_id)]
    parts.extend(builder.inline_finding(finding, source_commit, review_id) for finding in result.findings)
    return "\n\n---\n\n".join(parts)


async def run_local(args: argparse.Namespace, settings: Settings) -> int:
    policy = ReviewPolicy.load(settings.review_policy_path)
    review_input = git_review_input(args.base, args.head, args.title, args.description, settings.max_changed_files, settings.max_file_chars, settings.max_commits)
    review_input = replace(review_input, files=policy.filter_files(review_input.files), coding_rules=policy.coding_rules)
    review_input = SecretMasker().sanitize(review_input)
    if not review_input.files:
        raise RuntimeError("No reviewable changed files found.")
    if args.response_file:
        if len(build_review_batches(review_input, settings.max_prompt_chars)) != 1:
            raise RuntimeError("--response-file requires a review that fits in one batch.")
        result = parse_review_result(Path(args.response_file).read_text(encoding="utf-8"), {file.path for file in review_input.files})
    else:
        missing = settings.missing_llm()
        if missing:
            raise RuntimeError(f"Missing configuration: {', '.join(missing)}")
        if not args.user:
            raise RuntimeError("Missing configuration: --user or AI_REQUEST_USER")
        try:
            ai_user = extract_profile_user(args.user)
        except ValueError as error:
            raise RuntimeError(str(error)) from error
        review_input = replace(review_input, ai_user=ai_user)
        llm = OpenAICompatibleClient(settings, ai_user)
        try:
            result = await review_with_codebase_context(llm, review_input, settings, policy)
        finally:
            await llm.close()
    result = replace(result, findings=policy.filter_findings(result.findings))
    result = SecretMasker().sanitize_result(result)
    review_id = build_review_id(
        review_input.pull_request.source_commit,
        review_input.pull_request.target_commit,
        policy.fingerprint(),
        settings.openai_model,
    )
    output = (
        json.dumps(asdict(result), ensure_ascii=False, indent=2)
        if args.format == "json"
        else markdown_report(review_input, result, review_id)
    )
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return 1 if any(finding.severity in policy.blocking_severities for finding in result.findings) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Review a local Git comparison without Azure DevOps access or comments.")
    parser.add_argument("--base", required=True, help="Base branch or revision, for example main")
    parser.add_argument("--head", default="HEAD", help="Head branch or revision (default: HEAD)")
    parser.add_argument("--title", default="Local Git review")
    parser.add_argument("--description", default="Local review; no Azure DevOps PR description is available.")
    parser.add_argument(
        "--user",
        default=os.environ.get("AI_REQUEST_USER"),
        help="AI request user; accepts 250213 or an Azure profile such as ASIA\\250213",
    )
    parser.add_argument("--response-file", help="Use a saved model JSON response instead of calling an LLM")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--output", help="Write report to this path instead of stdout")
    args = parser.parse_args()
    logging.basicConfig(level="INFO", format="%(levelname)s %(message)s")
    try:
        raise SystemExit(asyncio.run(run_local(args, Settings.from_env())))
    except RuntimeError as error:
        parser.error(str(error))
