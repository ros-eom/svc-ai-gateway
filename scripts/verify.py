#!/usr/bin/env python3
"""초기 테스트. 항목별 PASS / FAIL / SKIP과 소요 시간을 출력하고 .verify/report.json에 남긴다.

  make verify          # 1~11
  make verify-full     # + 12 rate limit, 13 폴백

gateway venv에서 실행한다(httpx, PyYAML). 하나라도 FAIL이면 종료 코드 1.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_WAV = ROOT / "tests/fixtures/ko_sample.wav"
FIXTURE_TXT = ROOT / "tests/fixtures/ko_sample.txt"
FULL = "--full" in sys.argv
TTY = sys.stdout.isatty()
COL = {"PASS": "\033[32m", "FAIL": "\033[31m", "SKIP": "\033[33m"} if TTY else {}
RESET = "\033[0m" if TTY else ""


class Skip(Exception):
    pass


def read_env() -> dict[str, str]:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


ENV = read_env()
GW = f"http://127.0.0.1:{ENV.get('GATEWAY_PORT', '4000')}"
WH = f"http://127.0.0.1:{ENV.get('WHISPER_PORT', '9811')}"
MASTER = {"Authorization": f"Bearer {ENV.get('LITELLM_MASTER_KEY', '')}"}
WHISPER_ON = ENV.get("WHISPER_ENABLED", "1") == "1"
client = httpx.Client(timeout=180)
ctx: dict = {}


def config() -> dict:
    if "config" not in ctx:
        ctx["config"] = yaml.safe_load((ROOT / "services/gateway/config.yaml").read_text())
    return ctx["config"]


def model_names() -> list[str]:
    return [m["model_name"] for m in config()["model_list"]]


def chat_aliases() -> list[str]:
    aliases = []
    for m in config()["model_list"]:
        info = m.get("model_info", {})
        if "alias_of" in info and info.get("mode") not in ("audio_transcription", "embedding"):
            aliases.append(m["model_name"])
    return aliases


def embedding_aliases() -> list[str]:
    return [m["model_name"] for m in config()["model_list"]
            if "alias_of" in m.get("model_info", {}) and m["model_info"].get("mode") == "embedding"]


def psql(sql: str) -> str:
    if shutil.which("docker") is None:
        raise RuntimeError("docker CLI 없음")
    base = ["docker", "compose"] if subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0 else ["docker-compose"]
    cmd = base + ["-f", str(ROOT / "docker-compose.yml"), "--env-file", str(ROOT / ".env"), "exec", "-T", "postgres",
                  "psql", "-U", ENV.get("POSTGRES_USER", "gateway"), "-d", ENV.get("POSTGRES_DB", "gateway"), "-tAc", sql]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300])
    return r.stdout.strip()


def norm(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", s.lower())


def cer(ref: str, hyp: str) -> float:
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hc in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rc != hc))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(len(r), 1)


def ensure_fixture() -> None:
    """샘플 음성이 없으면 이 Mac의 say(한국어 음성, Yuna 우선)로 만든다.

    합성 음성은 저장소에 넣지 않는다(macOS 음성 결과물의 재배포 조건 때문). 각 사용자의 Mac에서 생성하고 gitignore한다.
    """
    if FIXTURE_WAV.exists() and FIXTURE_WAV.stat().st_size > 0:
        return
    say = shutil.which("say")
    if not say:
        raise Skip("샘플 음성 없음: macOS say가 필요합니다 (tests/fixtures/README.md)")
    voices = subprocess.run([say, "-v", "?"], capture_output=True, text=True).stdout
    korean = [line.split()[0] for line in voices.splitlines() if " ko_KR " in line]
    if not korean:
        raise Skip("샘플 음성 없음: say에 한국어 음성이 없습니다. 시스템 설정 > 손쉬운 사용 > 읽기 및 말하기에서 한국어 음성을 추가하세요")
    voice = "Yuna" if "Yuna" in korean else korean[0]  # Yuna 우선, 없으면 다른 한국어 음성
    tmp = FIXTURE_WAV.with_suffix(".tmp.wav")
    r = subprocess.run([say, "-v", voice, "-o", str(tmp), "--data-format=LEI16@16000", FIXTURE_TXT.read_text().strip()],
                       capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists():
        raise Skip(f"샘플 음성 생성 실패: {r.stderr.strip()[:120]}")
    tmp.replace(FIXTURE_WAV)


def stt(headers=None, fmt="verbose_json", data: bytes | None = None, name="ko_sample.wav") -> httpx.Response:
    if data is None:
        ensure_fixture()
    content = data if data is not None else FIXTURE_WAV.read_bytes()
    return client.post(f"{GW}/v1/audio/transcriptions", headers=headers or MASTER,
                       files={"file": (name, content, "audio/wav")},
                       data={"model": "stt", "response_format": fmt, "language": "ko"})


def whisper_served() -> int:
    return client.get(f"{WH}/health").json()["served"]


# ------------------------------------------------------------------ 항목
def t_env():
    required = ["LITELLM_MASTER_KEY", "LITELLM_SALT_KEY", "DATABASE_URL", "GATEWAY_PORT", "POSTGRES_PASSWORD", "REDIS_HOST", "REDIS_PORT"]
    missing = [k for k in required if not ENV.get(k)]
    assert not missing, f".env에 없음: {missing}"
    cfg = config()
    for key in ("model_list", "router_settings", "litellm_settings", "general_settings"):
        assert key in cfg, f"config.yaml에 {key} 없음"
    assert not any(k.startswith("x-") for k in cfg), "config.yaml에 템플릿 전용 키가 남음"
    secrets = [v for k, v in ENV.items() if k.endswith(("_KEY", "PASSWORD")) and len(v) > 8]
    text = (ROOT / "services/gateway/config.yaml").read_text()
    assert not any(s in text for s in secrets), "config.yaml에 비밀값이 들어 있음"
    return f"{len(cfg['model_list'])}개 배포, provider: {ENV.get('ENABLED_PROVIDERS') or '(없음)'}"


def t_infra():
    with socket.create_connection((ENV.get("REDIS_HOST", "127.0.0.1"), int(ENV["REDIS_PORT"])), timeout=3) as s:
        s.sendall(b"PING\r\n")
        assert s.recv(16).startswith(b"+PONG"), "Redis PING 실패"
    assert psql("select 1") == "1", "Postgres 질의 실패"
    return f"Redis :{ENV['REDIS_PORT']} PONG, Postgres :{ENV['POSTGRES_PORT']} OK"


def t_health():
    r = client.get(f"{GW}/health/liveliness")
    assert r.status_code == 200, f"gateway {r.status_code}"
    if not WHISPER_ON:
        return "gateway 200 (whisper 비활성)"
    r = client.get(f"{WH}/health")
    assert r.status_code == 200, f"whisper {r.status_code}"
    ctx["whisper_model"] = r.json().get("model")
    return f"gateway 200, whisper 200 ({ctx['whisper_model']})"


def t_auth():
    a = client.get(f"{GW}/v1/models").status_code
    b = client.get(f"{GW}/v1/models", headers={"Authorization": "Bearer sk-wrong"}).status_code
    c = client.get(f"{GW}/v1/models", headers=MASTER).status_code
    assert a == 401 and b == 401 and c == 200, f"키 없음 {a}, 틀린 키 {b}, master {c}"
    return "키 없음 401, 틀린 키 401, master 200"


def t_models():
    ids = {m["id"] for m in client.get(f"{GW}/v1/models", headers=MASTER).json()["data"]}
    expected = set(chat_aliases()) | set(embedding_aliases()) | ({"stt"} if WHISPER_ON else set())
    missing = expected - ids
    assert not missing, f"/v1/models에 없음: {sorted(missing)}"
    return f"별칭 {sorted(expected)}"


def t_chat():
    aliases = chat_aliases()
    if not aliases:
        raise Skip("활성 LLM provider 없음")
    done = []
    for a in aliases:
        r = client.post(f"{GW}/v1/chat/completions", headers=MASTER,
                        json={"model": a, "messages": [{"role": "user", "content": "Reply with: ok"}], "max_tokens": 5})
        assert r.status_code == 200, f"{a}: HTTP {r.status_code} {r.text[:200]}"
        done.append(f"{a}→{r.json().get('model')}")
    ctx["chat_done"] = True
    return ", ".join(done)


def t_anthropic():
    anth = [m["model_name"] for m in config()["model_list"]
            if m.get("model_info", {}).get("provider") == "anthropic" and "alias_of" in m["model_info"]]
    if not anth:
        raise Skip("anthropic 비활성")
    r = client.post(f"{GW}/v1/messages", headers={**MASTER, "anthropic-version": "2023-06-01"},
                    json={"model": anth[-1], "max_tokens": 5, "messages": [{"role": "user", "content": "Reply with: ok"}]})
    assert r.status_code == 200 and r.json().get("type") == "message", f"HTTP {r.status_code} {r.text[:200]}"
    return f"/v1/messages model={anth[-1]}"


def t_stt():
    if not WHISPER_ON:
        raise Skip("whisper 비활성")
    t = time.time()
    r = stt()
    assert r.status_code == 200, f"HTTP {r.status_code} {r.text[:200]}"
    body = r.json()
    assert body.get("duration"), "응답에 duration 없음"
    score = cer(FIXTURE_TXT.read_text(), body["text"])
    ctx["stt_text"] = body["text"]
    assert score <= 0.15, f"CER {score:.3f} > 0.15: {body['text']!r}"
    return f"CER {score:.3f}, duration {body['duration']}s, {time.time() - t:.1f}s"


def t_stt_cache():
    if not WHISPER_ON:
        raise Skip("whisper 비활성")
    before = whisper_served()
    headers = [stt().headers for _ in range(2)]
    after = whisper_served()
    hits = [h.get("x-litellm-cache-key") for h in headers if h.get("x-litellm-cache-key")]
    assert after - before == 2 and not hits, f"Whisper 호출 {after - before}/2, cache-key 헤더 {hits}"
    return "같은 요청 2회 모두 Whisper까지 전달 (캐시 없음)"


def t_upload_limit():
    if not WHISPER_ON:
        raise Skip("whisper 비활성")
    limit_mb = float(ENV.get("STT_MAX_UPLOAD_MB", "25"))
    r = stt(data=b"\0" * int((limit_mb + 1) * 1024 * 1024), name="big.wav")
    assert r.status_code == 413, f"HTTP {r.status_code} (기대 413) {r.text[:200]}"
    return f"{limit_mb + 1:.0f}MB → 413"


def t_usage():
    time.sleep(12)  # SpendLogs는 일괄 기록된다
    parts = []
    if ctx.get("chat_done"):
        n = psql("""select count(*) from "LiteLLM_SpendLogs" where call_type in ('acompletion','completion') and total_tokens > 0 and "startTime" > now() - interval '15 minutes'""")
        assert int(n) > 0, "SpendLogs에 채팅 토큰 기록 없음"
        parts.append(f"채팅 {n}건")
    if WHISPER_ON:
        row = psql("""select count(*), coalesce(max(a.duration_s),0) from gateway_audio_usage a join "LiteLLM_SpendLogs" s on s.request_id = a.request_id where a.created_at > now() - interval '15 minutes'""")
        n, dur = row.split("|")
        assert int(n) > 0 and float(dur) > 0, f"gateway_audio_usage 기록 없음 ({row})"
        parts.append(f"오디오 {n}건 (최대 {float(dur):.2f}s, SpendLogs와 조인)")
    if not parts:
        raise Skip("기록할 호출 없음")
    return ", ".join(parts)


def t_rate_limit():
    if not FULL:
        raise Skip("--full 에서만")
    if not WHISPER_ON:
        raise Skip("whisper 비활성")
    r = client.post(f"{GW}/key/generate", headers=MASTER, json={"key_alias": f"verify-rpm-{int(time.time())}", "rpm_limit": 2, "duration": "10m"})
    assert r.status_code == 200, f"임시 키 발급 실패 {r.status_code}"
    key = r.json()["key"]
    try:
        codes = [stt(headers={"Authorization": f"Bearer {key}"}, fmt="json").status_code for _ in range(3)]
        assert codes[:2] == [200, 200] and codes[2] == 429, f"응답 코드 {codes} (기대 200,200,429)"
        return f"rpm 2 키로 3회: {codes}"
    finally:
        client.post(f"{GW}/key/delete", headers=MASTER, json={"keys": [key]})


def t_fallback():
    if not FULL:
        raise Skip("--full 에서만")
    fb = config()["router_settings"].get("fallbacks") or []
    if not fb:
        raise Skip("폴백이 있는 별칭 없음 (provider·모델이 하나뿐)")
    alias, targets = next(iter(fb[0].items()))
    r = client.post(f"{GW}/v1/chat/completions", headers=MASTER,
                    json={"model": alias, "messages": [{"role": "user", "content": "Reply with: ok"}], "max_tokens": 5,
                          "mock_testing_fallbacks": True})
    assert r.status_code == 200, f"HTTP {r.status_code} {r.text[:200]}"
    return f"{alias} 1차 강제 실패 → {r.json().get('model')} (폴백 후보 {targets})"


def t_embedding():
    """임베딩 별칭은 private 배포만 가리키고 벡터를 돌려줘야 한다."""
    aliases = embedding_aliases()
    if not aliases:
        raise Skip("임베딩 별칭 없음 (Ollama 비활성 또는 모델 미설치)")
    done = []
    for a in aliases:
        info = next(m["model_info"] for m in config()["model_list"] if m["model_name"] == a)
        assert info.get("private") is True, f"{a}: 대상 배포에 model_info.private: true 가 없음"
        r = client.post(f"{GW}/v1/embeddings", headers=MASTER, json={"model": a, "input": ["ok"]})
        assert r.status_code == 200, f"{a}: HTTP {r.status_code} {r.text[:200]}"
        done.append(f"{a}→{info['alias_of']} {len(r.json()['data'][0]['embedding'])}차원")
    return ", ".join(done)


def t_client_policy():
    """클라이언트 가상 키는 공개 엔드포인트와 별칭만 쓸 수 있어야 한다 (provider 패스스루·직접 모델명·관리 경로 차단)."""
    keyfile = ROOT / ".run" / f"{ENV.get('CLIENT_KEY_NAME') or 'default-client'}.key"
    if not keyfile.exists():
        raise Skip(f"클라이언트 키 없음 ({keyfile.name}). make up 이 발급한다")
    h = {"Authorization": f"Bearer {keyfile.read_text().strip()}"}
    msg = {"max_tokens": 5, "messages": [{"role": "user", "content": "ok"}]}
    assert client.get(f"{GW}/v1/models", headers=h).status_code == 200, "/v1/models 가 막힘"
    assert client.get(f"{GW}/v1/model/info", headers=h).status_code == 200, "/v1/model/info 가 막힘"
    for a in embedding_aliases():
        r = client.post(f"{GW}/v1/embeddings", headers=h, json={"model": a, "input": ["ok"]})
        assert r.status_code == 200, f"/v1/embeddings({a}) 가 막힘: HTTP {r.status_code}"
    blocked = {
        "/anthropic/v1/messages (패스스루)": client.post(f"{GW}/anthropic/v1/messages", headers={**h, "anthropic-version": "2023-06-01"},
                                                     json={"model": "claude-haiku-5-5", **msg}).status_code,
        "/v1/responses": client.post(f"{GW}/v1/responses", headers=h, json={"model": "fast", "input": "ok"}).status_code,
        "/key/generate": client.post(f"{GW}/key/generate", headers=h, json={}).status_code,
        "직접 모델명": client.post(f"{GW}/v1/chat/completions", headers=h, json={"model": "anthropic/claude-sonnet-5-5", **msg}).status_code,
    }
    leaked = {k: v for k, v in blocked.items() if v < 400}
    assert not leaked, f"차단돼야 할 요청이 통과: {leaked}"
    return "허용 /v1/models·/v1/model/info·/v1/embeddings 200, 차단 " + ", ".join(f"{k} {v}" for k, v in blocked.items())


TESTS = [
    (1, "환경", t_env), (2, "인프라", t_infra), (3, "헬스", t_health), (4, "인증", t_auth),
    (5, "모델 목록", t_models), (6, "채팅", t_chat), (7, "Anthropic 형식", t_anthropic), (8, "STT", t_stt),
    (9, "STT 캐시 제외", t_stt_cache), (10, "업로드 상한", t_upload_limit), (11, "사용량 기록", t_usage),
    (12, "rate limit", t_rate_limit), (13, "폴백", t_fallback),
    (14, "클라이언트 키 제한", t_client_policy), (15, "임베딩", t_embedding),
]


def main() -> int:
    print(f"▶ verify {'(full)' if FULL else ''}  gateway {GW}" + (f", whisper {WH}" if WHISPER_ON else ""))
    results = []
    for no, name, fn in TESTS:
        t = time.time()
        try:
            status, detail = "PASS", fn()
        except Skip as e:
            status, detail = "SKIP", str(e)
        except AssertionError as e:
            status, detail = "FAIL", str(e)
        except Exception as e:  # 연결 실패 등
            status, detail = "FAIL", f"{type(e).__name__}: {e}"
        dt = time.time() - t
        results.append({"no": no, "name": name, "status": status, "seconds": round(dt, 2), "detail": detail})
        print(f"  {no:>2}  {name:<14} {COL.get(status, '')}{status}{RESET}  {dt:6.1f}s  {detail}")
    counts = {s: sum(r["status"] == s for r in results) for s in ("PASS", "FAIL", "SKIP")}
    print(f"  → PASS {counts['PASS']} / FAIL {counts['FAIL']} / SKIP {counts['SKIP']}")
    out = ROOT / ".verify"
    out.mkdir(exist_ok=True)
    (out / "report.json").write_text(json.dumps({
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "full": FULL, "gateway": GW, "providers": ENV.get("ENABLED_PROVIDERS", ""),
        "whisper_model": ctx.get("whisper_model"), "counts": counts, "results": results,
    }, ensure_ascii=False, indent=2))
    print("  리포트: .verify/report.json")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
