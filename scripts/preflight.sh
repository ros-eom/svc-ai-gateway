#!/usr/bin/env bash
# 사전 요건 점검. 빠진 것마다 설치 방법을 안내하고, 필수 요건이 없으면 0이 아닌 코드로 끝난다.
. "$(dirname "$0")/lib.sh"
step "사전 요건 점검"
fail=0
need() { warn "$1"; echo "      설치: $2"; fail=1; }

# OS / 아키텍처
if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ]; then ok "macOS Apple Silicon ($(sysctl -n machdep.cpu.brand_string 2>/dev/null))"
else warn "Apple Silicon macOS가 아닙니다. Whisper(mlx)는 끄고 게이트웨이만 설정합니다 (WHISPER_ENABLED=0)"; fi

# uv (Python 3.12도 uv가 내려받는다)
if command -v uv >/dev/null; then ok "uv $(uv --version | awk '{print $2}')"
else need "uv가 없습니다" "curl -LsSf https://astral.sh/uv/install.sh | sh   (또는 brew install uv)"; fi

# Docker
if ! command -v docker >/dev/null; then need "docker CLI가 없습니다" "Docker Desktop, OrbStack 또는 colima를 설치하세요"
elif ! docker info >/dev/null 2>&1; then need "Docker 데몬이 실행 중이 아닙니다" "Docker Desktop / OrbStack을 켜거나 'colima start'"
elif docker compose version >/dev/null 2>&1; then ok "docker compose $(docker compose version --short)"
elif command -v docker-compose >/dev/null; then ok "docker-compose $(docker-compose version --short)"
else need "docker compose가 없습니다" "brew install docker-compose"; fi

# 기타
command -v curl >/dev/null && ok "curl" || need "curl이 없습니다" "brew install curl"
command -v lsof >/dev/null || warn "lsof가 없어 포트 점유 프로세스를 표시할 수 없습니다"
if command -v ffmpeg >/dev/null; then ok "ffmpeg (시스템)"; else ok "ffmpeg 없음 → Whisper는 번들 ffmpeg(imageio-ffmpeg)를 씁니다"; fi

# 디스크 (Whisper 모델 약 3GB + 의존성)
free_gb=$(df -g "$HOME" | awk 'NR==2{print $4}')
[ "${free_gb:-0}" -ge 10 ] && ok "디스크 여유 ${free_gb}GB" || warn "디스크 여유 ${free_gb}GB. Whisper 모델과 의존성에 약 10GB가 필요합니다"

# 포트: 기존 .env가 있으면 그 값을, 없으면 기본값을 본다. 이 저장소 서비스가 이미 떠 있으면 정상.
if [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi
for pair in "GATEWAY_PORT:${GATEWAY_PORT:-4000}" "WHISPER_PORT:${WHISPER_PORT:-9811}" "POSTGRES_PORT:${POSTGRES_PORT:-5432}" "REDIS_PORT:${REDIS_PORT:-6379}"; do
  name=${pair%%:*}; port=${pair#*:}; owner=$(port_owner "$port")
  if [ -z "$owner" ]; then ok "포트 $port ($name) 비어 있음"
  elif [ -f "$ROOT/.env" ]; then warn "포트 $port ($name) 사용 중: $owner — 이 저장소 서비스가 아니면 .env의 ${name}을 바꾸세요"
  else warn "포트 $port ($name) 사용 중: $owner — 설정 단계에서 빈 포트를 자동으로 고릅니다"; fi
done

# Ollama (범위 밖, 선택)
if curl -sf -m 2 "${OLLAMA_API_BASE:-http://127.0.0.1:11434}/api/tags" >/dev/null; then ok "Ollama 응답 (private 별칭 사용 가능)"
else warn "Ollama 응답 없음 → private 별칭은 비활성 (Ollama는 이 저장소가 관리하지 않음)"; fi

[ "$fail" = 0 ] || die "필수 요건이 빠졌습니다" "위 안내대로 설치한 뒤 make install 을 다시 실행하세요"
ok "사전 요건 충족"
