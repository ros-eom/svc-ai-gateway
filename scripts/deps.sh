#!/usr/bin/env bash
# 서비스별 venv 생성과 의존성 설치, prisma 클라이언트 생성, Whisper 모델 미리 받기.
. "$(dirname "$0")/lib.sh"
load_env
PY=3.12

step "게이트웨이 의존성 (services/gateway/.venv)"
GW="$ROOT/services/gateway"
[ -x "$GW/.venv/bin/python" ] || uv venv -q --python "$PY" "$GW/.venv"
uv pip install -q --python "$GW/.venv/bin/python" -r "$GW/requirements.txt" || die "게이트웨이 의존성 설치 실패" "네트워크를 확인하고 make deps 를 다시 실행하세요"
SCHEMA="$("$GW/.venv/bin/python" -c 'import litellm,os;print(os.path.join(os.path.dirname(litellm.__file__),"proxy","schema.prisma"))')"
(PATH="$GW/.venv/bin:$PATH" "$GW/.venv/bin/prisma" generate --schema "$SCHEMA" >/dev/null) || die "prisma generate 실패" "make deps 를 다시 실행하세요"
ok "litellm $("$GW/.venv/bin/python" -c 'import importlib.metadata as m;print(m.version("litellm"))'), prisma 클라이언트 생성"

if whisper_enabled; then
  step "Whisper 의존성 (services/whisper/.venv)"
  WH="$ROOT/services/whisper"
  [ -x "$WH/.venv/bin/python" ] || uv venv -q --python "$PY" "$WH/.venv"
  uv pip install -q --python "$WH/.venv/bin/python" -r "$WH/requirements.txt" || die "Whisper 의존성 설치 실패" "네트워크를 확인하고 make deps 를 다시 실행하세요"
  ok "mlx-whisper $("$WH/.venv/bin/python" -c 'import importlib.metadata as m;print(m.version("mlx-whisper"))')"
  step "Whisper 모델 내려받기 (${WHISPER_MODEL:-large-v3}, 처음에만 수 분)"
  out=$(cd "$WH" && HF_HUB_DISABLE_PROGRESS_BARS=1 .venv/bin/python -c 'import logging; logging.disable(logging.INFO); import app; from huggingface_hub import snapshot_download; snapshot_download(app.MODEL_REPO)' 2>&1) \
    || { echo "$out" | tail -20 >&2; die "모델 다운로드 실패" "네트워크를 확인하세요. WHISPER_MODEL 값이 올바른지(.env) 확인하세요"; }
  ok "모델 준비됨 (~/.cache/huggingface)"
fi
