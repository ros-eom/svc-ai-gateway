# svc-ai-gateway

LiteLLM 게이트웨이와 mlx-whisper STT 서버를 한 저장소에서 운영하는 로컬 AI 게이트웨이. 사람용 설명은 README.md, 결정 근거는 docs/adr/(로컬 전용, gitignore로 커밋하지 않음).

## Commands
- 설치·검증 한 번에: `make install` (CI·재실행: `make install NONINTERACTIVE=1`)
- 기동/중지/상태/로그: `make up` / `make down` / `make status` / `make logs`
- 검증: `make verify` (rate limit·폴백까지: `make verify-full`). 결과는 `.verify/report.json`
- 설정 다시 만들기: `make setup` 후 `make restart`
- 정적 검사: `make lint` (shellcheck + Python 구문 + 공개 파일 개인 정보 검사). 커밋 전에 통과시킨다

## Conventions
- `services/gateway/config.yaml`은 생성물이다. 직접 고치지 말고 `config.template.yaml`을 고친 뒤 `make setup`으로 렌더링한다.
- 비밀값은 템플릿과 생성 config에 넣지 않는다. 모두 `os.environ/<NAME>`으로 참조하고 값은 `.env`(권한 600)에만 둔다.
- 공개 저장소다. 커밋 대상 파일에는 개인 프로젝트·서비스 이름, 로컬 경로, 이메일을 쓰지 않는다. 클라이언트 이름은 `.env`의 `CLIENT_KEY_NAME`에만 두고 코드·문서에는 `default-client` 같은 중립 표기를 쓴다. `make lint`가 공통 패턴과 로컬 전용 `.privacy-denylist`(gitignore)로 검사한다.
- 아래 두 셸 함정은 shellcheck가 못 잡는다. 셸 스크립트에서 변수 바로 뒤에 한글이 오면 `${var}`로 감싼다. make의 로케일에서 bash가 `$name을`을 변수 이름으로 읽어 `unbound variable`로 죽는다.
- `set -euo pipefail` 스크립트에서 `cond && cmd`를 함수나 루프의 마지막 문장으로 두지 않는다. 조건이 거짓이면 종료 코드 1이 새어 나간다. `if`를 쓴다.
- 문서와 사용자 대상 출력은 한국어로 쓴다.

## Architecture Decisions
- 엔드포인트는 프로토콜만 정하고 라우팅은 `model` 별칭이 정한다. 클라이언트 가상 키에는 항상 `allowed_routes`(공개 엔드포인트만)와 `models`(별칭만)를 붙인다. `scripts/up.sh`의 `ALLOWED_ROUTES`가 원본이고 verify 14번이 검사한다. 공개 경로를 늘리면 둘 다 고친다.
- Whisper는 Docker가 아니라 호스트 네이티브로 돈다(Mac Docker에는 Metal이 없다). 바인딩은 `127.0.0.1`로 고정하고 외부 진입점은 게이트웨이 하나다.
- `private` 별칭(보장 내용은 README): 대상에 클라우드 모델을 넣지 않는다. 대상 배포에는 `model_info.private: true`를 붙이고, 이 배포 호출에 `no-log`를 거는 `callbacks/audio.py`의 가드를 지우지 않는다. provider 이름 `local`(Ollama)과 별칭 이름 `private`은 다르다.
- LangChain·Langfuse는 범위 밖이다. 게이트웨이는 모델 호출 중계만 맡고, 외부 로그 콜백은 `private` 보장과 충돌한다.
- 오디오는 응답 캐시에서 빠져야 한다. `cache_params.supported_call_types`에 텍스트 호출 유형만 나열하며, 여기에 `atranscription`을 넣으면 같은 녹음이 캐시에서 반환된다.
- 오디오 길이(초)는 LiteLLM SpendLogs에 남지 않는다. `callbacks/audio.py`가 `gateway_audio_usage`에 기록하고 `request_id`로 SpendLogs와 조인한다.
- Whisper 모델 선택 기준은 한국어 정확도 우선이다. large-v3가 화자 겹침에서 turbo보다 정확해 기본값이다. 모델이나 디코딩 옵션을 바꾸면 같은 기준으로 다시 잰다.
- 이 저장소는 다른 저장소나 로컬에 미리 설치된 서비스(다른 Postgres 등)에 의존하지 않는다. Ollama는 선택 사항이라 없으면 `private` 별칭만 빠진다. 포트가 겹치면 남의 프로세스를 끄지 말고 `.env`의 포트를 바꾼다.

## Environment
- 실제 포트는 README의 기본값이 아니라 `.env`의 `GATEWAY_PORT` / `WHISPER_PORT` / `POSTGRES_PORT` / `REDIS_PORT`다. 기본 포트가 점유돼 있으면 `make setup`이 다른 포트를 고른다.
- `LITELLM_SALT_KEY`는 한 번 정해지면 바꾸지 않는다. 바꾸면 DB에 저장된 가상 키를 복호화할 수 없다.
- `POSTGRES_PASSWORD`를 바꾸면 기존 Docker 볼륨과 맞지 않는다. 바꿔야 하면 `make clean` 후 재설치한다.
- 스크립트용 Python은 서비스별 venv(`services/*/.venv`)를 쓴다. `configure.py`만 venv 없이 `uv run --with pyyaml`로 돈다.

## Repo Etiquette
- 커밋: Conventional Commits 접두(`feat:`, `fix:`, `docs:`) + 한국어 본문.
- 결정을 바꾸면 기존 ADR을 고치지 말고 새 ADR을 추가하고 이전 것의 상태를 "대체됨"으로 바꾼다. ADR은 로컬 `docs/adr/`에만 있으므로 규칙 자체는 이 파일 본문만으로 성립하게 쓴다.
