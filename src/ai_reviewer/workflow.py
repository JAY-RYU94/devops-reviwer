from __future__ import annotations

import logging
from typing import Protocol

from .code_context import RepositoryContextCollector
from .config import Settings
from .policy import ReviewPolicy
from .review import (
    CodeContext,
    ContextRequest,
    ReviewInput,
    ReviewResult,
    build_context_request_prompt,
    build_review_batches,
    build_review_prompt,
    merge_review_results,
)

log = logging.getLogger(__name__)


class ReviewModelClient(Protocol):
    async def context_requests(self, prompt: str, max_requests: int) -> list[ContextRequest]: ...

    async def review_result(self, prompt: str, known_paths: set[str]) -> ReviewResult: ...


async def review_with_codebase_context(
    llm: ReviewModelClient,
    review_input: ReviewInput,
    settings: Settings,
    policy: ReviewPolicy,
) -> ReviewResult:
    context_rounds = min(max(settings.max_context_rounds, 0), 3)
    context_requests = min(max(settings.max_context_requests, 0), 20)
    context_files = min(max(settings.max_context_files, 0), 50)
    context_enabled = (
        context_rounds > 0
        and context_requests > 0
        and context_files > 0
        and settings.max_context_chars > 0
    )
    context_reserve = min(settings.max_context_chars, settings.max_prompt_chars // 3) if context_enabled else 0
    diff_prompt_limit = max(1_000, settings.max_prompt_chars - context_reserve)
    results: list[ReviewResult] = []

    for batch in build_review_batches(review_input, diff_prompt_limit):
        context: list[CodeContext] = []
        if context_enabled:
            collector = RepositoryContextCollector(
                settings.repository_root,
                batch.pull_request.source_commit,
                policy,
                max_files=context_files,
                max_file_chars=settings.max_context_file_chars,
            )
            try:
                for _ in range(context_rounds):
                    requests = await llm.context_requests(
                        build_context_request_prompt(batch, context),
                        context_requests,
                    )
                    if not requests:
                        break
                    final_prompt_without_new_context = build_review_prompt(batch, context)
                    remaining = min(
                        settings.max_context_chars - sum(len(item.content) for item in context),
                        settings.max_prompt_chars - len(final_prompt_without_new_context),
                    )
                    additions = collector.collect(requests, max_chars=remaining)
                    if not additions:
                        break
                    context.extend(additions)
            except Exception as error:
                log.warning("Codebase context collection failed; continuing with diff-only review: %s", error)

        final_prompt = build_review_prompt(batch, context)
        while context and len(final_prompt) > settings.max_prompt_chars:
            context.pop()
            final_prompt = build_review_prompt(batch, context)
        results.append(
            await llm.review_result(final_prompt, {file.path for file in batch.files})
        )

    return merge_review_results(results)
