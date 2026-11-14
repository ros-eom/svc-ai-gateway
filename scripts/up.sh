#!/usr/bin/env bash
# 인프라(compose) → Whisper → 게이트웨이 순으로 기동하고 각 헬스 엔드포인트가 200이 될 때까지 기다린다.
# 프로세스는 백그라운드로 돌고 로그·pid는 .run/에 남는다. 이미 떠 있는 서비스는 건너뛴다.
. "$(dirname "$0")/lib.sh"
load_env
mkdir -p "$RUN_DIR"
[ -f "$ROOT/services/gateway/config.yaml" ] || die "services/gateway/config.yaml이 없습니다" "make setup 을 먼저 실행하세요"
[ -x "$ROOT/services/gateway/.venv/bin/litellm" ] || die "게이트웨이 venv가 없습니다" "make deps 를 먼저 실행하세요"

step "인프라 기동 (Redis :$REDIS_PORT, Postgres :$POSTGRES_PORT)"
docker info >/dev/null 2>&1 || die "Docker 데몬이 실행 중이 아닙니다" "Docker Desktop / OrbStack을 켜거나 'colima start'"
compose up -d --wait >"$RUN_DIR/compose.log" 2>&1 || { tail -20 "$RUN_DIR/compose.log" >&2; die "docker compose 기동 실패" "포트 충돌이면 .env의 POSTGRES_PORT/REDIS_PORT를 바꾸고 make setup 후 다시 실행하세요"; }
ok "Redis, Postgres healthy"

running() { [ -f "$RUN_DIR/$1.pid" ] && kill -0 "$(cat "$RUN_DIR/$1.pid")" 2>/dev/null; }

# start <name> <port> <health_url> <timeout> <command...>
start() {
  local name=$1 port=$2 health=$3 timeout=$4; shift 4
  if running "$name" && curl -sf -o /dev/null "$health"; then ok "$name 이미 실행 중 (:$port)"; return; fi
  local owner; owner=$(port_owner "$port")
  [ -z "$owner" ] || die "포트 $port 이(가) 사용 중입니다: $owner" ".env에서 해당 포트를 바꾸고 make setup 후 다시 실행하거나, 점유 프로세스를 종료하세요"
  nohup "$@" >"$RUN_DIR/$name.log" 2>&1 &
  echo $! >"$RUN_DIR/$name.pid"
  echo "  … $name 기동 대기 (최대 ${timeout}s, 로그: .run/$name.log)"
  if ! wait_http "$health" "$timeout"; then
    echo "----- .run/$name.log (마지막 30줄) -----" >&2; tail -30 "$RUN_DIR/$name.log" >&2
    die "$name 이(가) ${timeout}s 안에 healthy가 되지 않았습니다" "위 로그를 확인하세요. 재시도: make down && make up"
  fi
  ok "$name healthy (:$port)"
}

if whisper_enabled; then
  step "Whisper 서버 (${WHISPER_MODEL})"
  start whisper "$WHISPER_PORT" "http://127.0.0.1:$WHISPER_PORT/health" 600 \
    bash -c "cd '$ROOT/services/whisper' && exec .venv/bin/python app.py"
fi

step "게이트웨이 (LiteLLM)"
GW="$ROOT/services/gateway"
start gateway "$GATEWAY_PORT" "http://127.0.0.1:$GATEWAY_PORT/health/liveliness" 240 \
  bash -c "cd '$GW' && PATH='$GW/.venv/bin:$PATH' exec .venv/bin/litellm --config config.yaml --host '${GATEWAY_HOST:-127.0.0.1}' --port '$GATEWAY_PORT'"

# 처음 기동 시 기본 클라이언트용 가상 키 발급 (.run/<CLIENT_KEY_NAME>.key, 권한 600)
CLIENT="${CLIENT_KEY_NAME:-default-client}"
case "$CLIENT" in
  ""|*[!a-z0-9-]*) die "CLIENT_KEY_NAME은 영소문자·숫자·하이픈만 쓸 수 있습니다: ${CLIENT}" ".env의 CLIENT_KEY_NAME을 고치세요" ;;
esac
KEYFILE="$RUN_DIR/${CLIENT}.key"
# 클라이언트 키 정책: 엔드포인트는 프로토콜만, 라우팅은 별칭만 (provider 패스스루·관리·부가 기능 경로와 직접 모델명 차단)
ALLOWED_ROUTES='["/v1/chat/completions","/chat/completions","/v1/messages","/v1/audio/transcriptions","/audio/transcriptions","/v1/embeddings","/embeddings","/v1/models","/models","/v1/model/info","/model/info"]'
ALIASES=$("$GW/.venv/bin/python" -c 'import json,sys,yaml;c=yaml.safe_load(open(sys.argv[1]));print(json.dumps([m["model_name"] for m in c["model_list"] if m.get("model_info",{}).get("alias_of")]))' "$GW/config.yaml")
if [ ! -s "$KEYFILE" ]; then
  step "${CLIENT}용 가상 키 발급"
  resp=$(curl -sf "http://127.0.0.1:$GATEWAY_PORT/key/generate" -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H 'Content-Type: application/json' \
    -d "{\"key_alias\":\"${CLIENT}-$(date +%Y%m%d%H%M%S)\",\"rpm_limit\":${DEFAULT_RPM:-60},\"tpm_limit\":${DEFAULT_TPM:-100000},\"allowed_routes\":${ALLOWED_ROUTES},\"models\":${ALIASES},\"metadata\":{\"service\":\"${CLIENT}\"}}") \
    || die "가상 키 발급 실패" "make logs 로 게이트웨이 로그를 확인하세요"
  key=$(printf '%s' "$resp" | "$GW/.venv/bin/python" -c 'import json,sys;print(json.load(sys.stdin)["key"])')
  (umask 077; printf '%s\n' "$key" >"$KEYFILE")
  ok "발급 완료 (rpm ${DEFAULT_RPM:-60}, tpm ${DEFAULT_TPM:-100000})"
  echo "    ${B}$key${N}"
  echo "    클라이언트 서비스 설정에 넣으세요. 다시 보려면: cat .run/${CLIENT}.key"
else
  # 기동할 때마다 기존 키에 현재 정책을 다시 적용한다 (별칭이 바뀌어도 허용 모델이 따라간다)
  if curl -sf "http://127.0.0.1:$GATEWAY_PORT/key/update" -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H 'Content-Type: application/json' \
    -d "{\"key\":\"$(cat "$KEYFILE")\",\"allowed_routes\":${ALLOWED_ROUTES},\"models\":${ALIASES}}" >/dev/null; then
    ok "${CLIENT} 키 정책 적용 (허용 별칭: ${ALIASES})"
  else
    warn "${CLIENT} 키 정책 적용 실패. make logs 로 확인하세요"
  fi
fi

echo
ok "${B}게이트웨이: http://127.0.0.1:$GATEWAY_PORT${N}  (OpenAI /v1/*, Anthropic /v1/messages, 헬스 /health/liveliness)"
if whisper_enabled; then ok "Whisper: http://127.0.0.1:$WHISPER_PORT (내부 전용, 게이트웨이 별칭 stt로 호출)"; fi
