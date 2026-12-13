# svc-ai-gateway: LiteLLM 게이트웨이 + Whisper 서버
#   make install   사전 점검 → 설정 → 의존성 → 기동 → 검증 (처음 한 번)
#   make install NONINTERACTIVE=1   환경변수·기존 .env만 사용
SHELL := /bin/bash
.DEFAULT_GOAL := help
export NONINTERACTIVE
CONFIGURE := uv run --quiet --no-project --python 3.12 --with pyyaml==6.0.3 scripts/configure.py
VERIFY_PY := services/gateway/.venv/bin/python

.PHONY: help install preflight setup deps up down restart verify verify-full lint logs status dev clean

help: ## 명령 목록
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

install: ## 처음 설치: preflight → setup → deps → up → verify
	@scripts/preflight.sh
	@$(CONFIGURE)
	@scripts/deps.sh
	@scripts/up.sh
	@$(MAKE) --no-print-directory verify
	@echo; echo "설치 완료. 중지: make down / 다시 기동: make up / 검증: make verify"

preflight: ## 사전 요건 점검
	@scripts/preflight.sh

setup: ## 대화형 설정 (.env, services/gateway/config.yaml 생성)
	@$(CONFIGURE)

deps: ## 서비스별 venv와 의존성, Whisper 모델
	@scripts/deps.sh

up: ## 인프라 + Whisper + 게이트웨이 기동 (헬스 대기)
	@scripts/up.sh

down: ## 모두 중지 (데이터 유지)
	@scripts/down.sh

restart: down up ## 재기동

verify: ## 초기 테스트 (1~11, 14)
	@test -x $(VERIFY_PY) || { echo "make deps 를 먼저 실행하세요"; exit 1; }
	@$(VERIFY_PY) scripts/verify.py

verify-full: ## 초기 테스트 + rate limit·폴백 (12~13)
	@$(VERIFY_PY) scripts/verify.py --full

lint: ## 정적 검사 (shellcheck, Python 구문, 공개 파일 개인 정보). 커밋 전에 실행
	@command -v shellcheck >/dev/null || { echo "shellcheck가 없습니다: brew install shellcheck"; exit 1; }
	@shellcheck -x -S warning scripts/*.sh
	@python3 -m py_compile scripts/*.py services/whisper/app.py services/gateway/callbacks/*.py
	@scripts/privacy-check.sh
	@echo "lint OK"

logs: ## 서비스 로그 따라가기
	@tail -n 50 -F .run/gateway.log .run/whisper.log

status: ## 헬스 상태
	@set -a; . ./.env; set +a; \
	 printf "gateway  "; curl -s -m 3 http://127.0.0.1:$$GATEWAY_PORT/health/liveliness || printf "down"; echo; \
	 printf "whisper  "; curl -s -m 3 http://127.0.0.1:$$WHISPER_PORT/health || printf "down"; echo

dev: ## 포그라운드 실행 (honcho, Procfile)
	@set -a; . ./.env; set +a; uvx honcho start

clean: down ## 중지 후 venv·생성물·데이터 볼륨 삭제 (.env는 유지)
	@read -p "venv, config.yaml, .run, .verify, Docker 볼륨(Postgres/Redis 데이터)을 지웁니다. 계속? [y/N] " a; [ "$$a" = y ]
	@bash -c '. scripts/lib.sh; [ -f .env ] && compose down -v || true'
	rm -rf services/gateway/.venv services/whisper/.venv services/gateway/config.yaml .run .verify
