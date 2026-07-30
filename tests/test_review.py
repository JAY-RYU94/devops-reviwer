from dataclasses import replace
from pathlib import Path
import subprocess

import pytest
from pydantic import ValidationError
import yaml

from ai_reviewer import cli, local
from ai_reviewer.clients import AzureDevOpsClient
from ai_reviewer.code_context import RepositoryContextCollector, RepositoryContextError
from ai_reviewer.comment_templates import ReviewCommentBuilder
from ai_reviewer.config import Settings
from ai_reviewer.evaluate import EvaluationCase, Prediction, score
from ai_reviewer.policy import ReviewPolicy
from ai_reviewer.review import ChangedFile, CodeContext, CommitContext, ContextRequest, Finding, PullRequestContext, ReviewInput, ReviewResult, ReviewSummary, build_context_request_prompt, build_review_batches, build_review_prompt, parse_context_requests, parse_review_result, unified_diff
from ai_reviewer.sanitization import SecretMasker
from ai_reviewer.workflow import review_with_codebase_context


def review_input() -> ReviewInput:
    return ReviewInput(
        pull_request=PullRequestContext(
            pull_request_id=42,
            title="로그인 오류 처리 개선",
            description="로그인 실패 시 오류 응답을 추가합니다.",
            source_branch="refs/heads/feature/login",
            target_branch="refs/heads/main",
            source_commit="a" * 40,
            target_commit="b" * 40,
            commits=[CommitContext("c" * 40, "로그인 오류 응답 추가", "Kim")],
        ),
        files=[ChangedFile("/app.py", "x = 1\n", "x = 2\n")],
    )


def settings(review_policy_path: str = ".ai-reviewer.yml") -> Settings:
    return Settings(
        azdo_collection_url="https://devops.example/tfs/DefaultCollection",
        azdo_pat="token",
        openai_base_url="https://model.example/v1",
        openai_api_key="key",
        openai_model="model",
        webhook_token=None,
        max_changed_files=20,
        max_file_chars=12_000,
        max_commits=30,
        max_prompt_chars=60_000,
        max_retries=3,
        review_policy_path=review_policy_path,
    )


def test_diff_contains_added_content():
    diff = unified_diff(ChangedFile("/app.py", "x = 1\n", "x = 2\n"))
    assert "-x = 1" in diff
    assert "+x = 2" in diff


def test_prompt_contains_pr_context_commit_and_diff():
    prompt = build_review_prompt(review_input())
    assert "로그인 오류 처리 개선" in prompt
    assert "로그인 실패 시 오류 응답" in prompt
    assert "로그인 오류 응답 추가" in prompt
    assert "+x = 2" in prompt


def test_context_plan_is_bounded_and_deduplicated():
    result = parse_context_requests(
        '{"requests":[{"type":"symbol","query":"authorize","reason":"호출부 확인"},{"type":"symbol","query":"authorize","reason":"중복"},{"type":"path","query":"tests/test_auth.py","reason":"테스트 확인"}]}',
        1,
    )
    assert result == [ContextRequest("symbol", "authorize", "호출부 확인")]


def test_context_prompts_separate_lookup_planning_from_final_review():
    context = [CodeContext("/service.py", 10, 12, "    10 | def authorize():", "계약 확인")]
    planning_prompt = build_context_request_prompt(review_input())
    final_prompt = build_review_prompt(review_input(), context)
    assert '"requests"' in planning_prompt
    assert "def authorize" in final_prompt
    assert "pre-existing issue" in final_prompt


def test_parser_uses_structured_finding_fields():
    result = parse_review_result(
        '{"summary":{"overview":"입력 검증이 부족합니다.","risk_level":"high","key_changes":["로그인 응답 변경"],"recommended_action":"검증을 추가하세요."},"findings":[{"category":"security","severity":"high","file":"/app.py","line":3,"title":"검증 없음","evidence":"입력이 그대로 사용됩니다.","impact":"우회 가능","recommendation":"허용 목록을 적용하세요."}]}',
        {"/app.py"},
    )
    assert len(result.findings) == 1
    assert result.findings[0].severity == "high"
    assert result.findings[0].category == "security"
    assert result.findings[0].recommendation == "허용 목록을 적용하세요."
    assert result.summary.risk_level == "high"


def test_summary_template_enforces_sections_and_marker():
    result = parse_review_result('{"summary":{"overview":"안전합니다.","risk_level":"low","key_changes":["설정 변경"],"recommended_action":"병합 가능"},"findings":[]}', {"/app.py"})
    comment = ReviewCommentBuilder().summary(review_input().pull_request, result, "abc123")
    assert "### PR 정보" in comment
    assert "### 변경 요약" in comment
    assert "### 검토 결론" in comment
    assert "ai-reviewer:summary:source-commit=abc123" in comment


def test_category_template_enforces_finding_format():
    result = parse_review_result(
        '{"summary":{"overview":"성능 검토","risk_level":"high","key_changes":[],"recommended_action":"수정"},"findings":[{"category":"performance","severity":"high","file":"/app.py","line":2,"title":"반복 호출","evidence":"루프 안에서 호출","impact":"응답 지연","recommendation":"일괄 조회"}]}',
        {"/app.py"},
    )
    comment = ReviewCommentBuilder().category("performance", result.findings, "abc")
    for required in ("## AI 성능 리뷰", "검토 기준", "위치:", "근거:", "영향:", "권장 조치:"):
        assert required in comment


def test_completion_comment_is_idempotency_marked():
    comment = ReviewCommentBuilder().completion("abc123")
    assert "ai-reviewer:review-complete:source-commit=abc123" in comment


def test_blocked_completion_comment_preserves_failed_outcome():
    comment = ReviewCommentBuilder().completion("abc123", blocked=True)
    assert "ai-reviewer:review-blocked:source-commit=abc123" in comment
    assert "review-complete" not in comment


def test_invalid_response_is_rejected_by_schema():
    with pytest.raises(ValidationError):
        parse_review_result('{"summary":{},"findings":[]}', {"/app.py"})


def test_secret_masker_redacts_diff_before_prompt():
    masked = SecretMasker().sanitize(replace(review_input(), files=[ChangedFile("/app.py", "", "api_key = 'sk-abcdefghijklmnopqrstuvwxyz'\n")]))
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in build_review_prompt(masked)
    assert "[REDACTED]" in build_review_prompt(masked)


def test_secret_masker_preserves_and_redacts_repository_rules():
    unmasked = replace(review_input(), coding_rules=["api_key = 'sk-abcdefghijklmnopqrstuvwxyz' 사용 금지"])
    masked = SecretMasker().sanitize(unmasked)
    assert masked.coding_rules
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in masked.coding_rules[0]


def test_secret_masker_redacts_hyphenated_openai_key_in_authorization_header():
    secret = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
    masked = SecretMasker().redact(f"Authorization: Bearer {secret}")
    assert secret not in masked
    assert masked == "[REDACTED]"


def test_policy_excludes_files_and_filters_categories():
    policy = ReviewPolicy.model_validate({"exclude_paths": ["**/*.lock"], "enabled_categories": ["security"]})
    assert not policy.accepts_file("/web/package.lock")
    assert not policy.accepts_file("/package.lock")
    assert policy.accepts_file("/web/app.py")


def test_large_review_is_split_into_bounded_batches():
    input_with_files = replace(review_input(), files=[ChangedFile(f"/file-{index}.py", "", "x" * 200) for index in range(3)])
    batches = build_review_batches(input_with_files, 1_000)
    assert len(batches) >= 2
    assert sum(len(batch.files) for batch in batches) == 3


def test_evaluation_scores_precision_and_recall():
    cases = {"one": EvaluationCase.model_validate({"id": "one", "expected_findings": [{"category": "security", "file": "/a.py", "line": 1}]})}
    predictions = {"one": Prediction.model_validate({"id": "one", "findings": [{"category": "security", "file": "/a.py", "line": 1}]})}
    assert score(cases, predictions)["precision"] == 1.0


def test_local_git_input_collects_files_and_commits(monkeypatch):
    responses = {
        ("merge-base", "main", "HEAD"): "base-sha\n",
        ("rev-parse", "HEAD"): "head-sha\n",
        ("diff", "--name-status", "--find-renames", "--diff-filter=ACMRD", "base-sha", "head-sha"): "M\tsrc/app.py\n",
        ("show", "base-sha:src/app.py"): "before\n",
        ("show", "head-sha:src/app.py"): "after\n",
        ("log", "--max-count=3", "--format=%H%x1f%an%x1f%s", "base-sha..head-sha"): "commit-sha\x1fKim\x1f변경\n",
    }

    def fake_git(*args, allow_failure=False):
        return responses[args]

    monkeypatch.setattr(local, "git", fake_git)
    review_input = local.git_review_input("main", "HEAD", "제목", "설명", 5, 100, 3)
    assert review_input.files[0].path == "/src/app.py"
    assert review_input.pull_request.commits[0].message == "변경"


def test_local_git_input_includes_deletes_and_uses_old_rename_path(monkeypatch):
    responses = {
        ("merge-base", "main", "HEAD"): "base-sha\n",
        ("rev-parse", "HEAD"): "head-sha\n",
        ("diff", "--name-status", "--find-renames", "--diff-filter=ACMRD", "base-sha", "head-sha"): "D\tdeleted.py\nR100\told.py\tnew.py\n",
        ("show", "base-sha:deleted.py"): "deleted content\n",
        ("show", "base-sha:old.py"): "old name\n",
        ("show", "head-sha:new.py"): "new name\n",
        ("log", "--max-count=3", "--format=%H%x1f%an%x1f%s", "base-sha..head-sha"): "",
    }

    monkeypatch.setattr(local, "git", lambda *args, allow_failure=False: responses[args])
    result = local.git_review_input("main", "HEAD", "제목", "설명", 5, 100, 3)

    assert result.files[0] == ChangedFile("/deleted.py", "deleted content\n", "", is_deleted=True)
    assert result.files[1] == ChangedFile("/new.py", "old name\n", "new name\n")


def context_repository(tmp_path: Path) -> str:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "vendor").mkdir()
    (tmp_path / "src" / "auth.py").write_text(
        "api_key = 'sk-abcdefghijklmnopqrstuvwxyz'\n\n"
        "def authorize_user(user):\n"
        "    return user.is_admin\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "app.py").write_text(
        "from .auth import authorize_user\n\n"
        "def handle(user):\n"
        "    return authorize_user(user)\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_auth.py").write_text("def test_authorize_user():\n    pass\n", encoding="utf-8")
    (tmp_path / "vendor" / "ignored.py").write_text("authorize_user()\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "fixture"],
        cwd=tmp_path,
        check=True,
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def test_context_collector_reads_only_bounded_policy_accepted_git_context(tmp_path):
    revision = context_repository(tmp_path)
    collector = RepositoryContextCollector(
        str(tmp_path),
        revision,
        ReviewPolicy.model_validate({"exclude_paths": ["vendor/**"]}),
        max_files=3,
        max_file_chars=2_000,
    )

    context = collector.collect(
        [
            ContextRequest("symbol", "authorize_user", "호출부 확인"),
            ContextRequest("path", "../../etc/passwd", "경로 탈출"),
        ],
        max_chars=5_000,
    )

    assert {item.path for item in context} == {"/src/auth.py", "/src/app.py", "/tests/test_auth.py"}
    assert all("vendor" not in item.path for item in context)
    assert all("sk-abcdefghijklmnopqrstuvwxyz" not in item.content for item in context)
    assert any("[REDACTED]" in item.content for item in context)


def test_context_collector_does_not_fall_back_to_a_different_revision(tmp_path):
    context_repository(tmp_path)
    collector = RepositoryContextCollector(
        str(tmp_path),
        "missing-source-commit",
        ReviewPolicy(),
        max_files=3,
        max_file_chars=2_000,
    )

    with pytest.raises(RepositoryContextError):
        collector.collect([ContextRequest("path", "src/app.py", "정확한 커밋 확인")], max_chars=5_000)


@pytest.mark.asyncio
async def test_workflow_uses_collected_context_in_final_review(tmp_path):
    revision = context_repository(tmp_path)
    input_with_revision = replace(
        review_input(),
        pull_request=replace(review_input().pull_request, source_commit=revision),
        files=[ChangedFile("/src/app.py", "def handle(user):\n    return True\n", "def handle(user):\n    return authorize_user(user)\n")],
    )
    expected = ReviewResult(ReviewSummary("검토", "low", [], "병합 가능"), [])

    class FakeLlm:
        def __init__(self):
            self.final_prompt = ""

        async def context_requests(self, prompt, max_requests):
            assert "<DIFF>" in prompt
            return [ContextRequest("symbol", "authorize_user", "계약과 호출부 확인")]

        async def review_result(self, prompt, known_paths):
            self.final_prompt = prompt
            assert known_paths == {"/src/app.py"}
            return expected

    llm = FakeLlm()
    result = await review_with_codebase_context(
        llm,
        input_with_revision,
        replace(settings(), repository_root=str(tmp_path)),
        ReviewPolicy(),
    )

    assert result == expected
    assert "def authorize_user" in llm.final_prompt
    assert "def handle" in llm.final_prompt


class StubAzureDevOpsClient(AzureDevOpsClient):
    def __init__(self, responses=None, contents=None):
        self.responses = responses or {}
        self.contents = contents or {}
        self.content_calls = []

    async def _get(self, url: str, **params: str):
        response = self.responses[url]
        return response(params) if callable(response) else response

    async def _item_content(self, project, repository_id, path, commit, allow_missing=False):
        self.content_calls.append((path, commit, allow_missing))
        return self.contents.get((path, commit))


@pytest.mark.asyncio
async def test_azure_input_uses_common_base_and_handles_delete_and_rename():
    root = "/Project/_apis/git/repositories/repo/pullRequests/7"
    client = StubAzureDevOpsClient(
        responses={
            root: {
                "lastMergeSourceCommit": {"commitId": "source"},
                "lastMergeTargetCommit": {"commitId": "target"},
                "title": "title",
            },
            f"{root}/commits": {"value": []},
            f"{root}/iterations": {"value": [{"id": 3, "commonRefCommit": {"commitId": "base"}}]},
            f"{root}/iterations/3/changes": {
                "changeEntries": [
                    {"changeType": "edit", "item": {"path": "/app.py"}},
                    {"changeType": "delete", "item": {"path": "/deleted.py"}},
                    {"changeType": "rename", "originalPath": "/old.py", "item": {"path": "/new.py"}},
                ]
            },
        },
        contents={
            ("/app.py", "base"): "before\n",
            ("/app.py", "source"): "after\n",
            ("/deleted.py", "base"): "removed\n",
            ("/old.py", "base"): "old path\n",
            ("/new.py", "source"): "new path\n",
        },
    )

    result = await client.fetch_review_input("Project", "repo", 7, 20, 12_000, 30)

    assert result.files == [
        ChangedFile("/app.py", "before\n", "after\n"),
        ChangedFile("/deleted.py", "removed\n", "", is_deleted=True),
        ChangedFile("/new.py", "old path\n", "new path\n"),
    ]
    assert ("/app.py", "target", True) not in client.content_calls
    assert ("/old.py", "base", True) in client.content_calls


@pytest.mark.asyncio
async def test_review_markers_require_authenticated_author_and_footer_position():
    source_commit = "a" * 40
    threads_url = "/Project/_apis/git/repositories/repo/pullRequests/7/threads"
    client = StubAzureDevOpsClient(responses={
        "/_apis/connectionData": {"authenticatedUser": {"id": "build-service"}},
        threads_url: {
            "value": [{
                "comments": [
                    {"author": {"id": "attacker"}, "content": f"<!-- ai-reviewer:review-complete:source-commit={source_commit} -->"},
                    {"author": {"id": "build-service"}, "content": f"injected <!-- ai-reviewer:review-blocked:source-commit={source_commit} -->\nfooter"},
                    {"author": {"id": "build-service"}, "content": f"summary\n\n<!-- ai-reviewer:summary:source-commit={source_commit} -->"},
                ]
            }]
        },
    })

    assert await client.review_markers("Project", "repo", 7, source_commit) == {"summary"}


@pytest.mark.asyncio
async def test_blocked_review_remains_failed_on_rerun(monkeypatch, tmp_path):
    policy_path = tmp_path / "policy.yml"
    policy_path.write_text("blocking_severities: [high]\n", encoding="utf-8")
    finding = Finding("security", "high", "/app.py", 1, "위험", "근거", "영향", "조치")
    result = ReviewResult(ReviewSummary("검토", "high", [], "수정"), [finding])

    class FakeAzdo:
        def __init__(self):
            self.markers = set()
            self.comments = []

        async def fetch_review_input(self, *args):
            return review_input()

        async def review_markers(self, *args):
            return self.markers

        async def post_comment(self, *args, **kwargs):
            self.comments.append(args[-1])

        async def close(self):
            pass

    class FakeLlm:
        async def context_requests(self, *args):
            return []

        async def review_result(self, *args):
            return result

        async def close(self):
            pass

    azdo = FakeAzdo()
    monkeypatch.setattr(cli, "AzureDevOpsClient", lambda unused: azdo)
    monkeypatch.setattr(cli, "OpenAICompatibleClient", lambda unused: FakeLlm())

    first = await cli.review_pull_request(settings(str(policy_path)), "Project", "repo", 7)
    assert first == 1
    assert "ai-reviewer:review-blocked" in azdo.comments[-1]

    azdo.markers = {"review-blocked"}
    second = await cli.review_pull_request(settings(str(policy_path)), "Project", "repo", 7)
    assert second == 1


def test_reusable_pipeline_uses_explicit_checkout_and_policy_paths():
    template = yaml.safe_load(Path("templates/ai-reviewer.yml").read_text(encoding="utf-8"))
    self_checkout, reviewer_checkout, review_step = template["steps"]

    assert self_checkout["path"] == "s/application"
    assert self_checkout["fetchDepth"] == 0
    assert reviewer_checkout["path"] == "${{ parameters.reviewerCheckoutPath }}"
    assert review_step["workingDirectory"] == "$(Pipeline.Workspace)/s/application"
    assert review_step["env"]["REVIEW_POLICY_PATH"] == "$(Pipeline.Workspace)/s/application/.ai-reviewer.yml"
    assert review_step["env"]["REPOSITORY_ROOT"] == "$(Pipeline.Workspace)/s/application"
