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
