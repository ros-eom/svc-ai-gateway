#!/usr/bin/env bash
# 게이트웨이·Whisper 프로세스를 끝내고 인프라 컨테이너를 멈춘다. 데이터 볼륨은 지우지 않는다(make clean이 지운다).
. "$(dirname "$0")/lib.sh"
step "서비스 종료"
for name in gateway whisper; do
  pidf="$RUN_DIR/$name.pid"
  if [ -f "$pidf" ] && pid=$(cat "$pidf") && kill -0 "$pid" 2>/dev/null; then
    kill "$pid"; for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid"
    ok "$name 종료 (pid $pid)"
  fi
  rm -f "$pidf"
done
if [ -f "$ROOT/.env" ]; then compose stop >/dev/null 2>&1 && ok "Redis, Postgres 정지"; fi
