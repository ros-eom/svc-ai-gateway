# shellcheck shell=bash
# shellcheck disable=SC2034  # 변수는 source 하는 스크립트에서 쓴다
# 공통 함수. 다른 스크립트에서 source 한다.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_DIR="$ROOT/.run"
if [ -t 1 ]; then R=$'\033[31m'; G=$'\033[32m'; Y=$'\033[33m'; B=$'\033[1m'; N=$'\033[0m'; else R=''; G=''; Y=''; B=''; N=''; fi

step() { echo "${B}▶ $*${N}"; }
ok()   { echo "  ${G}✓${N} $*"; }
warn() { echo "  ${Y}!${N} $*"; }
# die <무엇이 실패했나> <해결 방법>
die()  { echo "${R}✗ $1${N}" >&2; [ -n "${2:-}" ] && echo "  해결: $2" >&2; exit 1; }

load_env() {
  [ -f "$ROOT/.env" ] || die ".env가 없습니다" "make setup 을 먼저 실행하세요"
  set -a; # shellcheck disable=SC1091
  . "$ROOT/.env"; set +a
}

compose() {
  if docker compose version >/dev/null 2>&1; then docker compose -f "$ROOT/docker-compose.yml" --env-file "$ROOT/.env" "$@"
  elif command -v docker-compose >/dev/null 2>&1; then docker-compose -f "$ROOT/docker-compose.yml" --env-file "$ROOT/.env" "$@"
  else die "docker compose를 찾을 수 없습니다" "Docker Desktop을 설치하거나 'brew install docker-compose' 후 다시 실행하세요"; fi
}

whisper_enabled() { [ "${WHISPER_ENABLED:-1}" = "1" ]; }

# port_owner <port> : 점유 프로세스 설명 (없으면 빈 문자열)
port_owner() {
  local o
  o=$( { lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null || true; } | awk 'NR>1{print $1" (pid "$2")"; exit}')
  # Docker(colima/OrbStack)가 포워딩하는 포트면 컨테이너 이름도 보여 준다
  if [ -n "$o" ] && command -v docker >/dev/null; then
    local c; c=$(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | awk -v p=":$1->" 'index($0,p){print $1; exit}' || true)
    [ -n "$c" ] && o="$o, 컨테이너 $c"
  fi
  printf '%s' "$o"
}

# wait_http <url> <timeout_s> : 200이 될 때까지 대기
wait_http() {
  local url=$1 timeout=$2 t=0
  until curl -sf -o /dev/null "$url"; do
    sleep 2; t=$((t+2))
    if [ "$t" -ge "$timeout" ]; then return 1; fi
  done
  return 0
}
