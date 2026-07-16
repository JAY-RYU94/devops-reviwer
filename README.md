# Azure DevOps Server 2022 AI Reviewer

Azure DevOps Server의 **PR Build Validation** 파이프라인에서 실행되어, 변경 내용을 OpenAI 호환 Chat Completions API로 검토하고 PR 스레드에 결과를 게시하는 Python 도구입니다.

## 동작 흐름

```text
Azure DevOps Branch Policy (Build Validation)
  -> Azure Pipelines agent
  -> ai-reviewer CLI
  -> Azure DevOps REST API: PR 변경 파일 조회
  -> OpenAI-compatible /chat/completions
  -> Azure DevOps REST API: PR comment thread 게시
```

모델은 PR 제목·설명, 소스/대상 브랜치와 커밋, PR 커밋 메시지, 변경 diff를 함께 읽습니다. PR 의도는 맥락으로만 사용하고, finding은 반드시 diff에 있는 근거를 요구합니다.

댓글은 다음 순서로 게시됩니다: **사용자 친화적 한국어 요약** → 일반 이슈 → 보안 → 아키텍처 → 성능. 해당 카테고리에 문제가 없으면 그 카테고리 댓글은 생략합니다. 마지막 완료 마커로 같은 source commit의 중복 검토를 방지합니다. 기본적으로 최대 20개 파일, 파일당 12,000자와 최대 30개 커밋 메시지를 모델에 전송합니다.

각 댓글은 고정 Markdown 템플릿으로 렌더링됩니다. 요약에는 PR 정보·변경 요약·위험도·권장 조치가, 카테고리별 finding에는 위치·근거·영향·권장 조치가 항상 포함됩니다. finding에 유효한 신규 파일 라인이 있으면 Azure DevOps의 **인라인 PR 댓글**로 해당 줄에 게시됩니다. 템플릿 선택은 `ReviewCommentTemplateFactory`, 게시용 댓글 조립은 `ReviewCommentBuilder`가 맡습니다.

`.ai-reviewer.yml`에서 리뷰 제외 경로, 활성 카테고리, 사내 코딩 규칙, 심각도별 파이프라인 차단 기준을 관리합니다. PR 본문·커밋·diff는 모델 전송 전에 일반적인 API 키·토큰·연결 문자열·개인 키 패턴을 마스킹합니다. 대형 PR은 `MAX_PROMPT_CHARS` 이내의 여러 묶음으로 나눠 검토하며, HTTP 오류와 형식에 맞지 않는 모델 응답은 지수 백오프로 재시도합니다.

## 품질 평가

프롬프트·모델·정책을 바꾸기 전후에는 레이블된 과거 PR 평가 세트로 정밀도와 재현율을 비교합니다. `evaluations/cases.jsonl`에 기대 finding을, 별도 예측 JSONL 파일에 모델 결과를 넣은 뒤 실행합니다.

```bash
ai-reviewer-evaluate --predictions evaluation-output.jsonl
```

평가 기준은 `category`, `file`, `line`의 일치입니다. 운영 PR과 비밀정보를 평가 파일에 그대로 넣지 말고, 반드시 마스킹·익명화한 사례를 사용하세요.

## 빠른 시작

Python 3.11 이상이 필요합니다.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
set -a; source .env; set +a
pytest
```

직접 실행 시 PR 식별자를 전달합니다.

```bash
ai-reviewer --project MyProject --repository-id <repository-guid> --pull-request-id 123
```

컨테이너 실행은 `docker build -t azdo-ai-reviewer .` 후 동일한 인자와 필요한 환경 변수를 전달합니다.

## Azure DevOps 없이 로컬 검토

로컬 Git 비교를 사용하면 Azure DevOps 조회와 PR 댓글 게시 없이, 동일한 정책·마스킹·프롬프트·결과 포맷으로 리뷰를 검증할 수 있습니다.

```bash
ai-reviewer-local \
  --base main \
  --head HEAD \
  --title "로그인 오류 처리 개선" \
  --description "오류 응답을 추가하는 변경" \
  --output local-review.md
```

실제 모델을 호출하려면 `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`만 필요합니다. Azure DevOps URL·PAT는 필요하지 않습니다. 모델 호출 없이 포맷·정책·마스킹을 테스트하려면 [예제 응답](evaluations/local-response.example.json)처럼 검증된 모델 응답 JSON을 `--response-file fixture-response.json`으로 지정합니다. `--format json`은 자동화된 비교와 평가에 적합합니다.

## 권장 구성: PR Build Validation

1. 리포지토리에 포함된 `azure-pipelines.yml`로 YAML 파이프라인을 만듭니다. 에이전트는 Azure DevOps Server와 OpenAI 호환 API에 네트워크 연결 가능한 self-hosted agent를 권장합니다.
2. 파이프라인 변수 `OPENAI_BASE_URL`, `OPENAI_MODEL`을 설정하고, `OPENAI_API_KEY`는 비밀 변수로 만듭니다.
3. 대상 브랜치(예: `main`)의 **Repos → Branches → Branch policies → Build validation**에 이 파이프라인을 추가합니다. 도입 초기에는 Optional로 운영해 모델/API 장애가 병합을 막지 않게 하고, 결과 품질과 장애 대응 기준이 잡힌 뒤 Required로 바꾸는 것을 권장합니다. Azure Repos Git의 PR 실행은 YAML `pr:`가 아니라 이 정책이 담당합니다.
4. 빌드 job에서 **Allow scripts to access the OAuth token**을 켭니다. `System.AccessToken`은 YAML에서 명시적으로 환경 변수에 매핑되어야 하며, 현재 YAML이 이를 처리합니다.
5. 빌드 서비스 계정에 대상 리포지토리의 Code 읽기와 Pull Request Threads 생성 권한을 부여합니다. 권한 정책상 OAuth 토큰 사용이 어렵다면 `AZDO_PAT` 비밀 변수를 사용해도 됩니다.

## 여러 레포에 배포

Reviewer 코드를 각 레포에 복사하지 않습니다. 중앙 도구 레포의 [공통 템플릿](templates/ai-reviewer.yml)을 버전 태그로 고정해 참조합니다. 업무 레포에는 [호출 예제](examples/azure-pipelines.ai-reviewer.yml)처럼 짧은 YAML만 추가한 뒤, 대상 브랜치에 Build Validation 정책을 연결합니다.

Azure DevOps Server 2022의 self-hosted agent에는 Python 3.11 이상과 pip를 사전 설치해야 합니다. `UsePythonVersion@0`는 self-hosted agent에서 Python을 내려받지 않으므로 공통 템플릿은 설치된 `python`을 사용합니다. `ai-reviewer-secrets` Variable Group에는 최소한 `OPENAI_BASE_URL`, `OPENAI_API_KEY`(비밀), `OPENAI_MODEL`을 등록합니다. SonarQube API 연동을 추가할 때만 별도 비밀 변수를 추가하세요. 각 업무 레포의 Build Service 계정에는 중앙 도구 레포 읽기 권한과 대상 레포 PR 스레드 생성 권한이 필요합니다.

## 환경 변수

`.env.example`을 참고하세요.

- `AZDO_COLLECTION_URL`: 예: `https://server/tfs/DefaultCollection` (프로젝트명 제외). 파이프라인에서는 `System.CollectionUri`를 자동 사용합니다.
- `AZDO_PAT`: Azure DevOps Server PAT. 파이프라인에서는 `System.AccessToken`을 자동 사용합니다.
- `OPENAI_BASE_URL`: OpenAI 호환 API의 `/v1`까지의 URL
- `OPENAI_API_KEY`, `OPENAI_MODEL`: 모델 제공자 인증과 모델명
- `MAX_CHANGED_FILES`, `MAX_FILE_CHARS`, `MAX_COMMITS`, `MAX_PROMPT_CHARS`: 모델 전송량 제한
- `MAX_RETRIES`: API/응답 검증 재시도 횟수
- `REVIEW_POLICY_PATH`: 기본값 `.ai-reviewer.yml`

JSON 응답은 프롬프트로 요구하므로, `response_format`을 지원하지 않는 OpenAI 호환 서버에서도 동작합니다.

## 검증

```bash
pytest
```

## 운영 유의사항

- `System.AccessToken`을 쓰면 PAT를 별도 배포하지 않아도 되므로 기본 선택으로 권장합니다. 비밀 변수는 로그에 출력하지 마세요.
- 로컬 모드는 Azure DevOps API를 호출하거나 댓글을 만들지 않습니다. 운영 PR 검증 전 프롬프트와 모델 품질을 확인하는 용도로 사용하세요.
