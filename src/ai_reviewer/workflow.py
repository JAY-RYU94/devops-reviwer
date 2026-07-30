from __future__ import annotations

import asyncio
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
    loop = asyncio.get_running_loop()
    context_deadline = loop.time() + min(max(settings.max_context_total_seconds, 1), 120)

    for batch in build_review_batches(review_input, diff_prompt_limit):
        context: list[CodeContext] = []
        if context_enabled and loop.time() < context_deadline:
            collector = RepositoryContextCollector(
                settings.repository_root,
                batch.pull_request.source_commit,
                policy,
                max_files=context_files,
                max_file_chars=settings.max_context_file_chars,
                git_timeout_seconds=min(
                    settings.context_git_timeout_seconds,
                    max(1, int(context_deadline - loop.time())),
                ),
            )
            try:
                for _ in range(context_rounds):
                    seconds_left = context_deadline - loop.time()
                    if seconds_left <= 0:
                        break
                    requests = await asyncio.wait_for(
                        llm.context_requests(
                            _bounded_prompt(
                                build_context_request_prompt(batch, context),
                                settings.max_prompt_chars,
                            ),
                            context_requests,
                        ),
                        timeout=seconds_left,
                    )
                    if not requests:
                        break
                    final_prompt_without_new_context = build_review_prompt(batch, context)
                    remaining = min(
                        settings.max_context_chars - sum(len(item.content) for item in context),
                        settings.max_prompt_chars - len(final_prompt_without_new_context),
                    )
                    seconds_left = context_deadline - loop.time()
                    if seconds_left <= 0:
                        break
                    additions = await asyncio.wait_for(
                        asyncio.to_thread(collector.collect, requests, max_chars=remaining),
                        timeout=seconds_left,
                    )
                    if not additions:
                        break
                    context.extend(additions)
            except Exception as error:
                log.warning("Codebase context collection failed; continuing with diff-only review: %s", error)

        final_prompt = build_review_prompt(batch, context)
        while context and len(final_prompt) > settings.max_prompt_chars:
            context.pop()
            final_prompt = build_review_prompt(batch, context)
        final_prompt = _bounded_prompt(final_prompt, settings.max_prompt_chars)
        results.append(
            await llm.review_result(final_prompt, {file.path for file in batch.files})
        )

    return merge_review_results(results)


def _bounded_prompt(prompt: str, max_prompt_chars: int) -> str:
    if len(prompt) > max_prompt_chars:
        raise RuntimeError(
            f"model prompt has {len(prompt)} characters; limit is {max_prompt_chars}"
        )
    return prompt
