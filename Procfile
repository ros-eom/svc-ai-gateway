# 포그라운드 개발 실행용 (make dev). 일반 기동은 make up(scripts/up.sh)이 백그라운드로 한다.
whisper: cd services/whisper && exec .venv/bin/python app.py
gateway: cd services/gateway && PATH=$PWD/.venv/bin:$PATH exec .venv/bin/litellm --config config.yaml --host ${GATEWAY_HOST:-127.0.0.1} --port $GATEWAY_PORT
