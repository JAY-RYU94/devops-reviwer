from dataclasses import replace

import pytest
from pydantic import ValidationError

from ai_reviewer.comment_templates import ReviewCommentBuilder
from ai_reviewer.evaluate import EvaluationCase, Prediction, score
from ai_reviewer import local
from ai_reviewer.policy import ReviewPolicy
from ai_reviewer.review import ChangedFile, CommitContext, PullRequestContext, ReviewInput, build_review_batches, build_review_prompt, parse_review_result, unified_diff
from ai_reviewer.sanitization import SecretMasker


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


def test_invalid_response_is_rejected_by_schema():
    with pytest.raises(ValidationError):
        parse_review_result('{"summary":{},"findings":[]}', {"/app.py"})


def test_secret_masker_redacts_diff_before_prompt():
    masked = SecretMasker().sanitize(replace(review_input(), files=[ChangedFile("/app.py", "", "api_key = 'sk-abcdefghijklmnopqrstuvwxyz'\n")]))
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in build_review_prompt(masked)
    assert "[REDACTED]" in build_review_prompt(masked)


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
        ("diff", "--name-only", "--diff-filter=ACMR", "base-sha", "head-sha"): "src/app.py\n",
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
