# Azure DevOps Server 2022 AI Reviewer

Azure DevOps Server의 **PR Build Validation** 파이프라인에서 실행되어, 변경 내용을 OpenAI 호환 Chat Completions API로 검토하고 PR 스레드에 결과를 게시하는 Python 도구입니다.

## 동작 흐름

```text
Azure DevOps Branch Policy (Build Validation)
  -> Azure Pipelines agent
  -> ai-reviewer CLI
  -> Azure DevOps REST API: PR 변경 파일 및 작성자 프로필 조회
  -> createdBy.uniqueName의 계정 부분 추출 (ASIA\250213 -> 250213)
  -> 설정된 사내 AI endpoint: 필요한 코드 맥락 계획
  -> 체크아웃된 Git 소스 커밋: 경로·심볼 맥락 수집
  -> 설정된 사내 AI endpoint: 최종 리뷰
  -> Azure DevOps REST API: PR comment thread 게시
```

모델은 먼저 PR 제목·설명, 소스/대상 브랜치와 커밋, PR 커밋 메시지, 변경 diff를 읽고 최종 판단에 필요한 경로·심볼을 요청합니다. Reviewer는 체크아웃된 저장소의 정확한 source commit에서 정의, 호출부, 인터페이스, 설정, 테스트 등의 제한된 코드 맥락을 수집한 뒤 최종 리뷰를 요청합니다. PR 의도와 추가 코드는 검증 맥락으로만 사용하고, finding은 반드시 diff에 원인이 있어야 합니다. 모델에는 셸 실행 권한이 없으며 Git에 추적된 텍스트 파일의 읽기·검색만 허용합니다.

댓글은 **사용자 친화적 한국어 요약**을 먼저 게시하고, 일반 이슈·보안·아키텍처·성능 finding을 각각 가능한 경우 해당 코드 줄의 인라인 댓글로 게시합니다. 마지막 결과 마커는 source/target commit, 정책, 모델, 프롬프트 버전으로 만든 review ID를 기록해 동일 조건의 중복 검토만 건너뜁니다. target이나 정책이 바뀌면 source가 같아도 다시 검토하며, 차단된 동일 리뷰는 재실행해도 실패 상태를 유지합니다. 마커는 현재 Azure DevOps 인증 주체가 작성하고 댓글 마지막에 있는 경우에만 신뢰합니다. 기본적으로 최대 20개 변경 파일, 파일당 12,000자와 최대 30개 커밋 메시지를 diff 입력으로 사용합니다.

각 댓글은 고정 Markdown 템플릿으로 렌더링됩니다. 요약에는 PR 정보·변경 요약·위험도·권장 조치가, 카테고리별 finding에는 위치·근거·영향·권장 조치가 항상 포함됩니다. finding에 유효한 신규 파일 라인이 있으면 Azure DevOps의 **인라인 PR 댓글**로 해당 줄에 게시됩니다. 템플릿 선택은 `ReviewCommentTemplateFactory`, 게시용 댓글 조립은 `ReviewCommentBuilder`가 맡습니다.

`.ai-reviewer.yml`에서 리뷰 제외 경로, 컨텍스트 허용 경로, 활성 카테고리, 사내 코딩 규칙, 심각도별 파이프라인 차단 기준을 관리합니다. 운영 PR에서는 PR source가 정책을 약화해 gate를 우회하지 못하도록 **target commit의 정책 파일을 Azure DevOps API로 읽습니다**. 정책 경로는 PR checkout의 symlink를 따라가지 않고 repository-relative 문자열로만 계산합니다. 추가 맥락은 기본적으로 소스 코드와 대표적인 빌드 파일만 허용하며, JSON/YAML 등의 설정을 읽어야 하면 보호된 target 정책의 `context_include_paths`에 명시적으로 추가합니다. PR 본문·커밋·diff, 추가 코드 맥락, 모델 결과는 외부 전송이나 댓글 게시 전에 API 키·클라우드 자격 증명·토큰·DB URL·개인 키 패턴을 마스킹합니다. `.env`, credential/secret, key/cert, Terraform state 등의 민감 파일은 컨텍스트 조회에서 하드 제외합니다. 대형 PR은 `MAX_PROMPT_CHARS` 이내의 여러 묶음으로 나누며 모든 모델 호출 직전에 크기를 다시 강제합니다. HTTP 오류와 형식에 맞지 않는 모델 응답은 지수 백오프로 재시도하고, 컨텍스트 계획이나 로컬 Git 조회가 실패하면 로그에 경고를 남긴 뒤 diff-only 리뷰로 축소합니다.

## 품질 평가

프롬프트·모델·정책을 바꾸기 전후에는 레이블된 과거 PR 평가 세트로 정밀도와 재현율을 비교합니다. `evaluations/cases.jsonl`에 기대 finding을, 별도 예측 JSONL 파일에 모델 결과를 넣은 뒤 실행합니다.

```bash
ai-reviewer-evaluate --predictions evaluation-output.jsonl
```

평가 기준은 `category`, `file`, `line`의 일치입니다. 운영 PR과 비밀정보를 평가 파일에 그대로 넣지 말고, 반드시 마스킹·익명화한 사례를 사용하세요.

## 빠른 시작

Python 3.11 이상과 Git만 준비한 뒤 아래 명령을 실행합니다.

```bash
make setup
make test
make local-fixture BASE=HEAD~1
```

`make setup`은 `.venv` 생성, 패키지 설치, `.env.example`을 복사한 `.env` 생성을 한 번에 처리합니다. 기존 `.env`가 있으면 덮어쓰지 않습니다. `make local-fixture`는 AI 서버를 호출하지 않고 `local-review.md`를 생성하므로 설치 상태를 바로 확인할 수 있습니다.

기본 설정은 이미 다음과 같이 들어 있습니다.

```dotenv
OPENAI_BASE_URL=https://test.com/Test/gpt55
OPENAI_MODEL=gpt55
AI_REQUEST_USER='ASIA\250213'
```

실제 로컬 AI 리뷰는 비교 기준만 지정하면 됩니다.

```bash
make local-review BASE=main
```

다른 head나 출력 파일을 쓰려면 `HEAD_REF=feature/my-branch`, `OUTPUT=review.md`를 함께 전달합니다. 사용 가능한 명령은 `make help`로 확인할 수 있습니다.

직접 실행 시 PR 식별자를 전달합니다.

```bash
ai-reviewer --project MyProject --repository-id <repository-guid> --pull-request-id 123
```

컨테이너 실행은 `docker build -t azdo-ai-reviewer .` 후 동일한 인자와 필요한 환경 변수를 전달합니다. 코드베이스 맥락까지 검토하려면 대상 저장소의 `.git` 디렉터리를 포함해 컨테이너에 읽기 전용으로 마운트하고 `REPOSITORY_ROOT`를 해당 경로로 설정합니다.

## Azure DevOps 없이 로컬 검토

로컬 Git 비교를 사용하면 Azure DevOps 조회와 PR 댓글 게시 없이, 동일한 정책·마스킹·프롬프트·결과 포맷으로 리뷰를 검증할 수 있습니다.

```bash
make local-fixture BASE=main HEAD_REF=HEAD OUTPUT=local-review.md
```

실제 모델을 호출하려면 `OPENAI_BASE_URL`, `OPENAI_MODEL`과 아래의 로컬 사용자 값이 필요합니다. Azure DevOps URL·PAT와 OpenAI API key는 필요하지 않습니다. 모델 호출 없이 포맷·정책·마스킹을 테스트하려면 [예제 응답](evaluations/local-response.example.json)처럼 검증된 모델 응답 JSON을 `--response-file fixture-response.json`으로 지정합니다. `--format json`은 자동화된 비교와 평가에 적합합니다.

실제 모델을 호출하는 로컬 실행에는 운영과 동일한 AI `user` 값을 재현하도록 `--user` 또는 `AI_REQUEST_USER`도 지정합니다. 전체 Azure 프로필과 숫자 계정 모두 받을 수 있으며, 요청 본문에는 숫자 계정만 들어갑니다.

```bash
make local-review BASE=main HEAD_REF=HEAD OUTPUT=local-review.md
```

## 권장 구성: PR Build Validation

1. 리포지토리에 포함된 `azure-pipelines.yml`로 YAML 파이프라인을 만듭니다. 에이전트는 Azure DevOps Server와 OpenAI 호환 API에 네트워크 연결 가능한 self-hosted agent를 권장합니다.
2. `azure-pipelines.yml`과 공통 호출 예제에는 `OPENAI_BASE_URL=https://test.com/Test/gpt55`, `OPENAI_MODEL=gpt55`가 기본 설정되어 있습니다. 다른 값을 쓸 때만 YAML 변수나 파이프라인 UI에서 덮어씁니다. API key는 사용하지 않습니다.
3. 대상 브랜치(예: `main`)의 **Repos → Branches → Branch policies → Build validation**에 이 파이프라인을 추가합니다. 도입 초기에는 Optional로 운영해 모델/API 장애가 병합을 막지 않게 하고, 결과 품질과 장애 대응 기준이 잡힌 뒤 Required로 바꾸는 것을 권장합니다. Azure Repos Git의 PR 실행은 YAML `pr:`가 아니라 이 정책이 담당합니다. 업무 레포의 호출 YAML이 PR에서 중앙 reviewer resource를 다른 저장소로 바꾸지 못하도록 Azure DevOps의 required template 또는 동등한 보호 정책도 적용하세요.
4. 빌드 job에서 **Allow scripts to access the OAuth token**을 켭니다. `System.AccessToken`은 YAML에서 명시적으로 환경 변수에 매핑되어야 하며, 현재 YAML이 이를 처리합니다.
5. 빌드 서비스 계정에 대상 리포지토리의 Code 읽기와 Pull Request Threads 생성 권한을 부여합니다. 권한 정책상 OAuth 토큰 사용이 어렵다면 `AZDO_PAT` 비밀 변수를 사용해도 됩니다.

## 여러 레포에 배포

Reviewer 코드를 각 레포에 복사하지 않습니다. 중앙 도구 레포의 [공통 템플릿](templates/ai-reviewer.yml)을 버전 태그로 고정해 참조합니다. 업무 레포에는 [호출 예제](examples/azure-pipelines.ai-reviewer.yml)처럼 짧은 YAML만 추가한 뒤, 대상 브랜치에 Build Validation 정책을 연결합니다. 공통 템플릿은 checkout·설치 경로를 고정하고 설치 단계에는 비밀 변수를 주입하지 않습니다. 업무 레포를 `s/application`, reviewer를 `s/ai_reviewer`에 checkout하며, 업무 레포의 target commit에 있는 `.ai-reviewer.yml`을 정책으로 사용합니다. 코드 맥락을 source commit 기준으로 읽을 수 있도록 업무 레포는 전체 Git 이력을 checkout합니다.

Azure DevOps Server 2022의 self-hosted agent에는 Python 3.11 이상, pip, Git을 사전 설치해야 합니다. `UsePythonVersion@0`는 self-hosted agent에서 Python을 내려받지 않으므로 공통 템플릿은 설치된 `python`을 사용합니다. AI endpoint에 별도 Variable Group이나 API key는 필요하지 않습니다. 각 업무 레포의 Build Service 계정에는 중앙 도구 레포 읽기 권한과 대상 레포 PR 스레드 생성 권한이 필요합니다.

## 환경 변수

`.env.example`을 참고하세요.

- `AZDO_COLLECTION_URL`: 예: `https://server/tfs/DefaultCollection` (프로젝트명 제외). 파이프라인에서는 `System.CollectionUri`를 자동 사용합니다.
- `AZDO_PAT`: Azure DevOps Server PAT. 파이프라인에서는 `System.AccessToken`을 자동 사용합니다.
- `OPENAI_BASE_URL`: 기본값이자 실제 POST 주소 `https://test.com/Test/gpt55`. 별도 경로를 붙이지 않습니다.
- `OPENAI_MODEL`: 요청의 `model` 값. 기본값 `gpt55`
- `AI_REQUEST_USER`: 로컬 실제 모델 호출용 사용자 프로필 또는 숫자 계정. 운영 Azure PR에서는 PR의 `createdBy.uniqueName`에서 자동 추출합니다.
- `MAX_CHANGED_FILES`, `MAX_FILE_CHARS`, `MAX_COMMITS`, `MAX_PROMPT_CHARS`: 모델 전송량 제한
- `REPOSITORY_ROOT`: 코드 맥락을 조회할 체크아웃 디렉터리. 파이프라인 템플릿이 업무 레포 경로로 자동 설정합니다.
- `MAX_CONTEXT_ROUNDS`: 컨텍스트 요청 반복 횟수. 기본값 `1`, `0`이면 기존 diff-only 방식이며 안전을 위해 최대 `3`회로 제한됩니다.
- `MAX_CONTEXT_REQUESTS`, `MAX_CONTEXT_FILES`: 각 변경 묶음의 라운드별 모델 요청 수와 추가 파일 수 제한
- `MAX_CONTEXT_CHARS`, `MAX_CONTEXT_FILE_CHARS`: 각 변경 묶음의 전체 및 파일별 추가 코드 맥락 크기 제한
- `CONTEXT_GIT_TIMEOUT_SECONDS`: 각 Git 컨텍스트 명령의 제한 시간. 기본 `10`초, 최대 `30`초
- `MAX_CONTEXT_TOTAL_SECONDS`: PR 전체 컨텍스트 계획·수집 시간 예산. 기본 `60`초, 최대 `120`초
- `MAX_RETRIES`: API/응답 검증 재시도 횟수
- `REVIEW_POLICY_PATH`: 기본값 `.ai-reviewer.yml`

컨텍스트 계획과 최종 결과 모두 JSON을 프롬프트로 요구하므로, function calling이나 `response_format`을 지원하지 않는 OpenAI 호환 서버에서도 동작합니다. 이 제한형 루프는 별도 LangChain 런타임 없이 기존 HTTP 클라이언트와 Pydantic 검증으로 실행됩니다.

## 검증

```bash
make test
```

## 운영 유의사항

- `System.AccessToken`을 쓰면 PAT를 별도 배포하지 않아도 되므로 기본 선택으로 권장합니다. 비밀 변수는 로그에 출력하지 마세요.
- 로컬 모드는 Azure DevOps API를 호출하거나 댓글을 만들지 않습니다. 운영 PR 검증 전 프롬프트와 모델 품질을 확인하는 용도로 사용하세요.
- 운영 모드는 PR 작성자의 `createdBy.uniqueName` 또는 `directoryAlias`가 `ASIA\250213`/`250213` 같은 숫자 계정 형식이 아니면 AI 호출 전에 명확히 실패합니다. 모든 컨텍스트 계획 및 최종 리뷰 요청의 최상위 `user`에는 `250213`만 전송합니다.
- 사내 AI 호출은 `OpenAI(http_client=httpx.Client(verify=False), base_url=OPENAI_BASE_URL, api_key="")`로 생성합니다. `client.chat.completions.create(...)` 호출은 유지하되 실제 POST URL은 `OPENAI_BASE_URL`과 정확히 같도록 고정합니다. SSL 인증서 검증 비활성화는 이 사내 AI 클라이언트에만 적용됩니다.
