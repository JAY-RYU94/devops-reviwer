from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    azdo_collection_url: str
    azdo_pat: str
    openai_base_url: str
    openai_api_key: str
    openai_model: str
    webhook_token: str | None
    max_changed_files: int
    max_file_chars: int
    max_commits: int
    max_prompt_chars: int
    max_retries: int
    review_policy_path: str
    repository_root: str = "."
    max_context_rounds: int = 1
    max_context_requests: int = 8
    max_context_files: int = 12
    max_context_chars: int = 20_000
    max_context_file_chars: int = 6_000
    context_git_timeout_seconds: int = 10
    max_context_total_seconds: int = 60

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            azdo_collection_url=os.environ.get("AZDO_COLLECTION_URL", os.environ.get("SYSTEM_COLLECTIONURI", "")).rstrip("/"),
            azdo_pat=os.environ.get("AZDO_PAT", os.environ.get("SYSTEM_ACCESSTOKEN", "")),
            openai_base_url=os.environ.get("OPENAI_BASE_URL", "").rstrip("/"),
            openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
            webhook_token=os.environ.get("WEBHOOK_TOKEN") or None,
            max_changed_files=int(os.environ.get("MAX_CHANGED_FILES", "20")),
            max_file_chars=int(os.environ.get("MAX_FILE_CHARS", "12000")),
            max_commits=int(os.environ.get("MAX_COMMITS", "30")),
            max_prompt_chars=int(os.environ.get("MAX_PROMPT_CHARS", "60000")),
            max_retries=int(os.environ.get("MAX_RETRIES", "3")),
            review_policy_path=os.environ.get("REVIEW_POLICY_PATH", ".ai-reviewer.yml"),
            repository_root=os.environ.get("REPOSITORY_ROOT", "."),
            max_context_rounds=int(os.environ.get("MAX_CONTEXT_ROUNDS", "1")),
            max_context_requests=int(os.environ.get("MAX_CONTEXT_REQUESTS", "8")),
            max_context_files=int(os.environ.get("MAX_CONTEXT_FILES", "12")),
            max_context_chars=int(os.environ.get("MAX_CONTEXT_CHARS", "20000")),
            max_context_file_chars=int(os.environ.get("MAX_CONTEXT_FILE_CHARS", "6000")),
            context_git_timeout_seconds=int(os.environ.get("CONTEXT_GIT_TIMEOUT_SECONDS", "10")),
            max_context_total_seconds=int(os.environ.get("MAX_CONTEXT_TOTAL_SECONDS", "60")),
        )

    def missing(self) -> list[str]:
        required = {
            "AZDO_COLLECTION_URL": self.azdo_collection_url,
            "AZDO_PAT": self.azdo_pat,
            "OPENAI_BASE_URL": self.openai_base_url,
            "OPENAI_API_KEY": self.openai_api_key,
        }
        return [name for name, value in required.items() if not value]

    def missing_llm(self) -> list[str]:
        required = {
            "OPENAI_BASE_URL": self.openai_base_url,
            "OPENAI_API_KEY": self.openai_api_key,
        }
        return [name for name, value in required.items() if not value]
