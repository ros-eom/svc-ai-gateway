# svc-ai-gateway

LLM 호출과 한국어 음성 인식(STT)을 하나의 OpenAI 호환 엔드포인트로 묶은 로컬 AI 게이트웨이. 음성 인식은 Apple Silicon에서 Whisper large-v3로 직접 돌려 녹음이 외부로 나가지 않는다.

```
클라이언트 ── Bearer 가상 키 ──▶ 게이트웨이 :4000 (LiteLLM)
                                  ├─ smart/fast ───────────▶ Anthropic · OpenAI · Gemini
                                  ├─ provider/model 직접 ───▶ 위 + NVIDIA (별칭 없음)
                                  ├─ private ─────────────▶ Ollama :11434 (선택, 범위 밖)
                                  └─ stt ─────────────────▶ Whisper :9811 (mlx, 127.0.0.1 전용)
                                  Redis(캐시·rate limit) · Postgres(키·사용량)
```

- **게이트웨이** (`services/gateway`, 기본 :4000): [LiteLLM proxy](https://docs.litellm.ai/docs/simple_proxy). 모델 별칭, 폴백, 재시도, Redis 캐시, 가상 키별 rate limit, Postgres 사용량 기록.
- **Whisper 서버** (`services/whisper`, 기본 :9811, 127.0.0.1 전용): mlx-whisper(Apple Silicon Metal)로 OpenAI 호환 `POST /v1/audio/transcriptions`를 제공하는 내부 백엔드. 클라이언트는 게이트웨이의 `stt` 별칭으로만 호출한다.
- **인프라** (`docker-compose.yml`): Redis, Postgres. 127.0.0.1에만 연다.

외부 진입점은 게이트웨이 하나다. 이 저장소는 다른 저장소나 로컬에 미리 설치된 서비스에 의존하지 않는다. Ollama는 선택 사항이며 이 저장소가 관리하지 않는다.

**범위**: 한 대의 Mac에서 다른 로컬 서비스가 쓰는 개발·내부용 게이트웨이다. 모든 포트는 127.0.0.1에만 열리며, 인터넷 노출이나 다중 서버 운영은 전제하지 않는다.

## 빠른 시작

요건: Apple Silicon macOS(Whisper용. 다른 환경에서는 게이트웨이만 동작), Docker(Docker Desktop, OrbStack 또는 colima), [uv](https://docs.astral.sh/uv/). 디스크 여유 약 10GB.

```bash
git clone https://github.com/ros-eom/svc-ai-gateway.git && cd svc-ai-gateway
make install
```

끝나면 이런 결과가 나온다(API 키 없이 설치한 경우):

```
  ✓ 게이트웨이: http://127.0.0.1:4000  (OpenAI /v1/*, Anthropic /v1/messages, 헬스 /health/liveliness)
▶ verify
   3  헬스             PASS     0.0s  gateway 200, whisper 200 (large-v3)
   8  STT            PASS     2.2s  CER 0.000, duration 7.7s, 2.2s
   9  STT 캐시 제외      PASS     3.0s  같은 요청 2회 모두 Whisper까지 전달 (캐시 없음)
  → PASS 10 / FAIL 0 / SKIP 4
```

`make install`은 다음을 순서대로 실행하고, 실패하면 단계와 원인, 해결 방법을 출력한 뒤 0이 아닌 코드로 끝난다.

| 단계 | 명령 | 하는 일 |
|---|---|---|
| 1 | `make preflight` | OS, uv, Docker, 포트, 디스크, Ollama 점검 |
| 2 | `make setup` | provider 선택과 API 키 입력(화면에 표시 안 됨, 모델 목록 조회로 검증), 비밀값 자동 생성, `.env`(권한 600)와 `services/gateway/config.yaml` 생성 |
| 3 | `make deps` | 서비스별 venv(Python 3.12), 의존성, prisma 클라이언트, Whisper 모델 다운로드 |
| 4 | `make up` | Redis·Postgres → Whisper → 게이트웨이 기동, 헬스 대기, 기본 클라이언트용 가상 키 1회 발급(`.run/<CLIENT_KEY_NAME>.key`, 기본 이름 `default-client`)과 키 정책 적용 |
| 5 | `make verify` | 초기 테스트 12항목, 결과는 `.verify/report.json` |

- API 키가 하나도 없어도 설치와 검증은 끝까지 진행된다. 이 경우 STT만 동작하고 채팅 항목은 SKIP이다. 나중에 키를 넣으려면 `make setup && make restart`.
- 비대화형(CI, 재설치): `make install NONINTERACTIVE=1`. 값은 환경변수와 기존 `.env`에서 읽는다. 예: `ENABLED_PROVIDERS=anthropic ANTHROPIC_API_KEY=sk-ant-... make install NONINTERACTIVE=1`
- 다시 실행해도 안전하다. 기존 `.env` 값과 자동 생성 비밀값은 유지된다.
- 기본 포트가 다른 프로세스에 점유돼 있으면 처음 설정할 때 빈 포트(예: 14000)를 자동으로 고르고 알려 준다.

## 첫 호출

설치 중 verify가 이 Mac의 `say`로 만든 한국어 샘플(`tests/fixtures/ko_sample.wav`)로 바로 확인한다. 포트와 키는 `.env`에서 읽는다(기본 포트가 사용 중이었다면 자동으로 다른 포트가 잡혀 있다).

```bash
set -a; . ./.env; set +a
KEY=$(cat .run/${CLIENT_KEY_NAME:-default-client}.key)   # 설치 때 발급된 기본 클라이언트용 가상 키
curl -s localhost:$GATEWAY_PORT/v1/audio/transcriptions -H "Authorization: Bearer $KEY" \
  -F model=stt -F language=ko -F file=@tests/fixtures/ko_sample.wav
# {"text":"회의록 자동화 시스템의 음성 인식 기능을 점검합니다. ...","duration":7.7,...}
```

서비스는 마스터 키 대신 이렇게 서비스별 가상 키를 쓴다. 새 서비스용 키 발급은 아래 "사용법"에 있다.

## 명령

```
make up | down | restart     기동 / 중지(데이터 유지) / 재기동
make status                  헬스 상태
make logs                    게이트웨이·Whisper 로그 (.run/*.log)
make verify | verify-full    초기 테스트 (full: rate limit, 폴백 추가)
make lint                    정적 검사 (shellcheck, Python 구문, 공개 파일 개인 정보)
make dev                     포그라운드 실행 (honcho + Procfile)
make clean                   venv, 생성물, Docker 볼륨 삭제 (.env 유지)
```

## 사용법

인증은 LiteLLM 가상 키다. 가상 키는 게이트웨이가 발급하는 서비스별 API 키로, 키마다 rpm·tpm 한도와 사용량이 따로 기록된다. 마스터 키(`.env`의 `LITELLM_MASTER_KEY`)는 키 발급 같은 관리용이며 모든 경로를 호출할 수 있으니 서비스에 주지 않는다. 아래 예시는 `set -a; . ./.env; set +a`로 `.env`를 읽은 셸을 전제한다.

### 공개 엔드포인트

엔드포인트는 요청 형식(프로토콜)만 정하고, 어느 provider로 갈지는 `model`의 별칭이 정한다. 클라이언트 가상 키는 아래 경로와 별칭만 쓸 수 있다.

| 엔드포인트 | 형식 | 용도 |
|---|---|---|
| `POST /v1/chat/completions` | OpenAI | 채팅 |
| `POST /v1/messages` (`/count_tokens` 포함) | Anthropic | 채팅 (Anthropic SDK, Claude Code) |
| `POST /v1/audio/transcriptions` | OpenAI | 음성 인식 (`model=stt`) |
| `POST /v1/embeddings` | OpenAI | 임베딩 (`model=embed`) |
| `GET /v1/models` | OpenAI | 쓸 수 있는 별칭 목록 |
| `GET /v1/model/info` | LiteLLM | 키가 쓸 수 있는 별칭의 대상 모델과 `private` 여부. 클라이언트가 로컬 전용 보장을 호출 전에 확인할 때 쓴다 |
| `GET /health/liveliness` | - | 헬스 (인증 없음) |

- provider 패스스루(`/anthropic/*`, `/gemini/*` 등), `/v1/responses`, files·batches 같은 부가 기능, 관리 경로, `anthropic/...` 같은 직접 모델명은 클라이언트 키로 호출할 수 없다(401/403). 별칭 정책과 `private` 보장을 우회하지 못하게 하기 위해서다.
- 이 제한은 LiteLLM의 키별 `allowed_routes`·`models`로 건다. `make up`이 기본 클라이언트 키에 매번 다시 적용하고, `make verify` 14번이 확인한다.

```bash
# 가상 키 발급 (새 서비스용. 같은 제한을 붙인다)
curl -s localhost:$GATEWAY_PORT/key/generate -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' -d '{"key_alias":"my-service","rpm_limit":60,"tpm_limit":100000,
  "allowed_routes":["/v1/chat/completions","/chat/completions","/v1/messages","/v1/audio/transcriptions","/audio/transcriptions","/v1/embeddings","/embeddings","/v1/models","/models","/v1/model/info","/model/info"],
  "models":["smart","fast","private","embed","stt"]}'

# 채팅 (OpenAI 형식)
curl -s localhost:$GATEWAY_PORT/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"model":"smart","messages":[{"role":"user","content":"안녕"}]}'

# 채팅 (Anthropic 형식): Authorization 대신 x-api-key 헤더도 허용
curl -s localhost:$GATEWAY_PORT/v1/messages -H "x-api-key: $KEY" -H 'anthropic-version: 2023-06-01' \
  -H 'Content-Type: application/json' -d '{"model":"fast","max_tokens":256,"messages":[{"role":"user","content":"안녕"}]}'

# 음성 인식
curl -s localhost:$GATEWAY_PORT/v1/audio/transcriptions -H "Authorization: Bearer $KEY" \
  -F model=stt -F file=@meeting.m4a -F language=ko -F response_format=verbose_json
```

### 모델 별칭

| 별칭 | 용도 | 폴백 |
|---|---|---|
| `smart` | 일반 작업 기본값 | 다른 provider로 |
| `fast` | 짧고 싼 호출 | 다른 provider로 |
| `private` | 민감 데이터. 요청·응답이 제3자 클라우드로 나가지 않는다 (현재 Ollama) | 없음. 대상이 꺼져 있으면 실패한다(fail closed: 외부로 우회하지 않음) |
| `embed` | 민감 데이터의 임베딩. `private`과 같은 보장 (현재 Ollama bge-m3, 1024차원) | 없음. 대상이 꺼져 있으면 실패한다 |
| `stt` | 음성 인식 (이 저장소의 Whisper 서버) | 없음 |

- 별칭별 실제 모델과 폴백 순서는 `services/gateway/config.template.yaml`의 `x-aliases`가 원본이다. 지금 켜진 구성은 `make setup` 출력이나 `GET /v1/models`로 확인한다. 생성물 `config.yaml`은 직접 고치지 않는다.
- 비활성 provider의 대상은 빠진다. 1차가 빠지면 남은 첫 대상이 1차가 되고, 하나도 안 남으면 별칭이 없어진다(`make setup`이 알려 준다).
- `provider/model` 이름으로 직접 지정할 수도 있다(예: `openai/gpt-6.1-sol`). NVIDIA는 별칭이 없어 이 방법으로만 호출한다(`nvidia/meta/llama-3.1-70b-instruct`).

### STT 동작

- 오디오는 응답 캐시에서 제외되고, 배포 단위 rpm(`STT_RPM`)과 키별 rpm만 적용된다.
- 업로드 상한은 `STT_MAX_UPLOAD_MB`(기본 25MB)이며 넘으면 413이다. 게이트웨이와 Whisper 서버가 같은 상한을 쓴다.
- 오디오 길이(초)는 Postgres `gateway_audio_usage` 테이블에 기록된다. `request_id`로 LiteLLM의 요청별 사용량 테이블 `"LiteLLM_SpendLogs"`와 조인한다.
- LiteLLM은 `response_format`과 무관하게 항상 JSON(`text`, `duration`, `segments` 포함)을 돌려준다.
- 요청에 `language`가 없으면 Whisper 서버는 `ko`로 인식한다(`WHISPER_DEFAULT_LANGUAGE`).
- 게이트웨이 요청 타임아웃은 120초다. large-v3는 M1 Pro에서 녹음 1시간당 약 7분 걸리므로 요청 1건은 약 15분 이하로 나눠 보낸다(예: 10분 단위).
- Whisper 조정 변수: `WHISPER_MODEL`, `WHISPER_DEFAULT_LANGUAGE`, `WHISPER_CONDITION_ON_PREVIOUS_TEXT`(기본 0, 켜면 반복·환각 위험), `WHISPER_MAX_QUEUE`(기본 4, 넘으면 503). `.env`에 넣고 `make restart`.

## 포트

| 서비스 | 기본 | 변수 | 바인딩 |
|---|---|---|---|
| 게이트웨이 | 4000 | `GATEWAY_PORT` | 127.0.0.1 (`GATEWAY_HOST`로 변경) |
| Whisper | 9811 | `WHISPER_PORT` | 127.0.0.1 고정 |
| Postgres | 5432 | `POSTGRES_PORT` | 127.0.0.1 |
| Redis | 6379 | `REDIS_PORT` | 127.0.0.1 |

헬스체크: 게이트웨이 `GET /health/liveliness`(인증 없음), Whisper `GET /health`(모델 로드 후 200).

## 구조

```
services/gateway/   config.template.yaml, callbacks/audio.py(업로드 상한·오디오 길이 기록), requirements.txt
services/whisper/   app.py(FastAPI + mlx-whisper), requirements.txt
scripts/            preflight.sh, configure.py, deps.sh, up.sh, down.sh, verify.py, lib.sh
tests/fixtures/     verify용 기대 문장 (음성은 verify가 처음 실행될 때 이 Mac에서 생성)
```

생성물(gitignore): `.env`, `services/gateway/config.yaml`, `services/*/.venv`, `.run/`(로그, pid, 발급 키), `.verify/`.

## 선택: private 별칭 (Ollama)

`private` 별칭은 요청·응답이 제3자 클라우드로 나가지 않는다는 보장이다. 지금 대상은 이 Mac의 Ollama뿐이다.

- 클라우드 폴백이 없다. 대상이 꺼져 있으면 호출이 실패한다(fail closed).
- 이 별칭(또는 `ollama/qwen3-14b` 직접 지정) 호출은 게이트웨이가 `no-log`를 강제해, 외부 로그 콜백이 추가되더라도 내용이 전송되지 않는다. 사용량 기록은 이 Mac의 Postgres에만 남는다.
- 응답 캐시도 쓰지 않는다. 게이트웨이가 `cache: {no-cache, no-store}`를 강제해 응답 내용이 Redis에 저장되지 않는다.
- 컨텍스트는 `num_ctx: 16384`로 늘려 두었다(Ollama 기본값으로는 긴 입력 앞부분이 잘린다). 메모리가 부족하면 `config.template.yaml`에서 줄인다.
- Ollama는 이 저장소가 설치하거나 기동하지 않는다. `.env`의 provider 이름은 `local`(Ollama)이고 별칭 이름은 `private`이다.
- 임베딩 별칭 `embed`도 같은 보장을 따른다(대상 `ollama/bge-m3`, `model_info.private: true`). 쓰려면 `ollama pull bge-m3`(약 1.2GB, MIT) 후 `make setup && make restart`. 대상 모델을 바꾸면 이 별칭으로 만든 벡터는 모두 다시 임베딩해야 한다.

- `make setup`에서 `local`(Ollama provider)을 골랐는데 Ollama(`OLLAMA_API_BASE`, 기본 `http://127.0.0.1:11434`)가 응답하지 않으면 경고를 출력하고 `private` 별칭을 config에서 뺀다. 이때 `private`으로 호출하면 모델이 없다는 오류가 난다.
- 켜는 방법: Ollama를 호스트에 네이티브로 설치한다(Mac Docker에서는 Metal을 못 써서 느리다).

```bash
brew install ollama          # 또는 https://ollama.com 에서 앱 설치
ollama serve                 # 앱으로 설치했다면 앱 실행으로 대신한다
ollama pull qwen3:14b        # 템플릿의 private 대상 모델 (약 9.3GB, Apache 2.0)
make setup && make restart   # provider에 local을 넣으면 Ollama 응답을 확인하고 private 별칭을 켠다
```

## 문제 해결

| 증상 | 해결 |
|---|---|
| `Docker 데몬이 실행 중이 아닙니다` | Docker Desktop / OrbStack을 켜거나 `colima start` |
| `docker compose를 찾을 수 없습니다` | `brew install docker-compose`. 독립 실행형 `docker-compose`도 지원한다 |
| `포트 N 이(가) 사용 중입니다` | `.env`에서 해당 포트를 바꾸고 `make setup && make up` |
| `Ollama(...) 응답 없음 ... 'private' 별칭을 끕니다` | Ollama가 설치·실행되지 않았다. 의도된 동작이며 다른 별칭과 STT는 정상이다. 쓰려면 위 "선택: private 별칭" 절차 후 `make setup && make restart` |
| provider 키 확인 실패 | 키를 확인하고 `make setup`. 해당 provider를 빼도 된다 |
| Whisper가 healthy가 되지 않음 | `.run/whisper.log` 확인. 첫 기동은 모델 로드·워밍업으로 20초 안팎 걸린다 |
| 게이트웨이가 healthy가 되지 않음 | `.run/gateway.log` 확인. DB 접속 실패면 `make down && make up` |
| verify의 STT CER 초과 | `.verify/report.json`의 인식 결과 확인. `WHISPER_MODEL` 변경 후 `make deps && make restart` |
| 비밀번호를 바꾼 뒤 Postgres 인증 실패 | 기존 볼륨이 이전 비밀번호를 쓴다. `make clean` 후 `make install` |

## 라이선스

[MIT](LICENSE)
