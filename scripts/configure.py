#!/usr/bin/env python3
"""대화형 설정: .env 와 services/gateway/config.yaml 을 만든다.

  make setup                      # 대화형
  make setup NONINTERACTIVE=1     # 환경변수 + 기존 .env 만 사용

다시 실행해도 안전하다. 기존 .env 값은 기본값으로 보여 주고, 자동 생성 비밀값은 덮어쓰지 않는다.
실행: uv run --no-project --with pyyaml scripts/configure.py
"""

from __future__ import annotations

import getpass
import json
import os
import platform
import re
import secrets
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
TEMPLATE = ROOT / "services/gateway/config.template.yaml"
OUTPUT = ROOT / "services/gateway/config.yaml"

NONINTERACTIVE = os.environ.get("NONINTERACTIVE", "") not in ("", "0", "false")
ALL_PROVIDERS = ["anthropic", "openai", "gemini", "nvidia", "local"]
PROVIDER_KEY = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "local": "OLLAMA_API_BASE",
}

C = {"r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "b": "\033[1m", "0": "\033[0m"} if sys.stdout.isatty() else dict.fromkeys("rgyb0", "")


def info(msg: str) -> None:
    print(f"  {msg}")


def warn(msg: str) -> None:
    print(f"  {C['y']}! {msg}{C['0']}")


def fail(msg: str, fix: str | None = None) -> None:
    print(f"{C['r']}✗ configure: {msg}{C['0']}", file=sys.stderr)
    if fix:
        print(f"  해결: {fix}", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------- .env 입출력
def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV_LAYOUT = [
    ("게이트웨이 인증 (자동 생성. LITELLM_SALT_KEY는 가상 키 암호화에 쓰이므로 바꾸지 말 것)",
     ["LITELLM_MASTER_KEY", "LITELLM_SALT_KEY"]),
    ("provider (ENABLED_PROVIDERS에 있는 것만 config.yaml에 들어간다)",
     ["ENABLED_PROVIDERS", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "NVIDIA_API_KEY", "OLLAMA_API_BASE"]),
    ("포트", ["GATEWAY_PORT", "WHISPER_PORT", "POSTGRES_PORT", "REDIS_PORT"]),
    ("Whisper / STT", ["WHISPER_ENABLED", "WHISPER_MODEL", "WHISPER_API_BASE", "STT_MAX_UPLOAD_MB", "STT_RPM"]),
    ("기본 클라이언트 가상 키 (up.sh가 처음 기동 때 .run/<CLIENT_KEY_NAME>.key로 발급)", ["CLIENT_KEY_NAME", "DEFAULT_RPM", "DEFAULT_TPM"]),
    ("인프라 (docker-compose.yml)", ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "DATABASE_URL", "REDIS_HOST"]),
]


def write_env(values: dict[str, str]) -> None:
    lines = ["# svc-ai-gateway 로컬 설정. scripts/configure.py가 생성했다. 커밋하지 않는다.", ""]
    written = set()
    for title, keys in ENV_LAYOUT:
        lines.append(f"# --- {title} ---")
        for k in keys:
            lines.append(f"{k}={values.get(k, '')}")
            written.add(k)
        lines.append("")
    extra = [k for k in values if k not in written and values[k]]  # 빈 값은 버린다(예: 이전 버전의 선택 항목)
    if extra:
        lines.append("# --- 기타 (기존 .env에서 유지) ---")
        lines += [f"{k}={values[k]}" for k in extra]
    tmp = ENV_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines).rstrip() + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV_PATH)


# ---------------------------------------------------------------- 입력
def ask(label: str, default: str = "", secret: bool = False) -> str:
    if NONINTERACTIVE:
        return default
    shown = ("(입력됨, Enter로 유지)" if default else "") if secret else (f"[{default}]" if default else "")
    prompt = f"  {label} {shown}: "
    val = getpass.getpass(prompt) if secret else input(prompt)
    return val.strip() or default


def ask_yes(label: str, default: bool = True) -> bool:
    if NONINTERACTIVE:
        return default
    val = input(f"  {label} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not val else val.startswith("y")


# ---------------------------------------------------------------- 키 검증
def _get(url: str, headers: dict[str, str]) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200].decode(errors="replace")
    except Exception as e:  # 네트워크 오류
        return 0, str(e)


def check_provider(p: str, value: str) -> tuple[bool, str]:
    """가벼운 호출(모델 목록 조회)로 키·주소를 확인한다."""
    if p == "anthropic":
        code, body = _get("https://api.anthropic.com/v1/models?limit=1", {"x-api-key": value, "anthropic-version": "2023-06-01"})
    elif p == "openai":
        code, body = _get("https://api.openai.com/v1/models", {"Authorization": f"Bearer {value}"})
    elif p == "gemini":
        code, body = _get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", {"x-goog-api-key": value})
    elif p == "nvidia":
        code, body = _get("https://integrate.api.nvidia.com/v1/models", {"Authorization": f"Bearer {value}"})
    elif p == "local":
        code, body = _get(value.rstrip("/") + "/api/tags", {})
    else:
        return True, ""
    if code == 200:
        return True, ""
    if code in (401, 403):
        return False, f"인증 실패(HTTP {code})"
    if code == 0:
        return False, f"연결 실패: {body}"
    return False, f"HTTP {code}: {body}"


# ---------------------------------------------------------------- 렌더링
def render(env: dict[str, str]) -> list[str]:
    tpl = yaml.safe_load(TEMPLATE.read_text())
    providers: dict = tpl.pop("x-providers")
    aliases: dict = tpl.pop("x-aliases")
    active = set(env["ENABLED_PROVIDERS"].split(",")) - {""}
    if env.get("WHISPER_ENABLED", "1") == "1":
        active.add("whisper")
    unknown = active - set(providers)
    if unknown:
        fail(f"알 수 없는 provider: {', '.join(sorted(unknown))}", f"사용 가능: {', '.join(ALL_PROVIDERS)}")

    deployments = {m["model_name"]: m for m in tpl["model_list"]}
    kept = [m for m in tpl["model_list"] if m["model_info"]["provider"] in active]
    notes: list[str] = []
    alias_entries, fallbacks = [], []
    for alias, targets in aliases.items():
        missing = [t for t in targets if t not in deployments]
        if missing:
            fail(f"템플릿 오류: 별칭 {alias}의 대상 {missing}가 model_list에 없음")
        remaining = [t for t in targets if deployments[t]["model_info"]["provider"] in active]
        if not remaining:
            notes.append(f"별칭 '{alias}' 제거: 활성 provider에 대상이 없음 ({', '.join(targets)})")
            continue
        if remaining[0] != targets[0]:
            notes.append(f"별칭 '{alias}': 1차 대상 {targets[0]} 비활성 → {remaining[0]}")
        primary = deployments[remaining[0]]
        alias_entries.append({
            "model_name": alias,
            "litellm_params": dict(primary["litellm_params"]),
            "model_info": dict(primary["model_info"], alias_of=remaining[0]),
        })
        if len(remaining) > 1:
            fallbacks.append({alias: remaining[1:]})

    stt_rpm = int(env.get("STT_RPM") or 30)
    for m in kept + alias_entries:
        if m["model_info"].get("mode") == "audio_transcription":
            m["litellm_params"]["rpm"] = stt_rpm

    tpl["model_list"] = alias_entries + kept
    tpl["router_settings"]["fallbacks"] = fallbacks

    header = (
        "# 생성물: scripts/configure.py가 config.template.yaml에서 렌더링했다. 직접 고치지 말 것.\n"
        f"# 활성 provider: {', '.join(sorted(active))}\n"
    )
    OUTPUT.write_text(header + yaml.safe_dump(tpl, sort_keys=False, allow_unicode=True, width=120))
    return notes


# ---------------------------------------------------------------- 본체
def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(default: int) -> int:
    for p in [default, default + 10000, *range(default + 10001, default + 10100)]:
        if p < 65536 and port_free(p):
            return p
    fail(f"{default} 근처에 빈 포트가 없습니다")


def main() -> None:
    existing = read_env(ENV_PATH)
    # 우선순위: 환경변수 > 기존 .env > 기본값
    def cur(k: str, default: str = "") -> str:
        return os.environ.get(k) or existing.get(k) or default

    env = dict(existing)
    print(f"{C['b']}▶ 설정 ({'비대화형' if NONINTERACTIVE else '대화형'}){C['0']}  기존 .env: {'있음' if existing else '없음'}")

    # 1) provider
    default_providers = cur("ENABLED_PROVIDERS")
    if not default_providers:
        default_providers = ",".join(p for p in ALL_PROVIDERS if p != "local" and cur(PROVIDER_KEY[p]))
    if NONINTERACTIVE:
        chosen = [p.strip() for p in default_providers.split(",") if p.strip()]
    else:
        info(f"사용할 provider를 쉼표로 고르세요: {', '.join(ALL_PROVIDERS)}")
        chosen = [p.strip() for p in ask("provider", default_providers).split(",") if p.strip()]
    bad = [p for p in chosen if p not in ALL_PROVIDERS]
    if bad:
        fail(f"알 수 없는 provider: {', '.join(bad)}", f"사용 가능: {', '.join(ALL_PROVIDERS)}")

    enabled: list[str] = []
    for p in chosen:
        key = PROVIDER_KEY[p]
        default = cur(key, "http://127.0.0.1:11434" if p == "local" else "")
        while True:
            value = ask(f"{key}", default, secret=(p != "local"))
            if not value:
                if NONINTERACTIVE:
                    fail(f"{p}가 선택됐지만 {key}가 없습니다", f"{key}를 환경변수나 .env에 넣거나 ENABLED_PROVIDERS에서 빼세요")
                warn(f"{key}가 비어 있어 {p}를 끕니다")
                break
            ok, why = check_provider(p, value)
            if ok:
                info(f"{C['g']}✓{C['0']} {p} 확인")
                env[key] = value
                enabled.append(p)
                break
            if p == "local":
                warn(f"Ollama({value}) 응답 없음: {why}. 'private' 별칭을 끕니다 (Ollama는 이 저장소가 관리하지 않음)")
                env[key] = value
                break
            if NONINTERACTIVE:
                fail(f"{p} 키 확인 실패: {why}", f"{key} 값을 확인하세요. 키가 맞다면 네트워크를 확인하세요")
            warn(f"{p} 키 확인 실패: {why}")
            if not ask_yes("다시 입력할까요? (n이면 이 provider를 끕니다)"):
                break
            default = ""
    if not enabled:
        warn("활성 LLM provider가 없습니다. STT(whisper)만 동작합니다. 나중에 키를 넣고 make setup을 다시 실행하세요")
    env["ENABLED_PROVIDERS"] = ",".join(enabled)

    # 2) 포트·Whisper·한도
    for k, d in [("GATEWAY_PORT", "4000"), ("WHISPER_PORT", "9811"), ("POSTGRES_PORT", "5432"), ("REDIS_PORT", "6379")]:
        chosen_port = cur(k)
        if not chosen_port:  # 처음 설정: 기본 포트가 다른 프로세스에 점유돼 있으면 빈 포트를 고른다
            chosen_port = str(pick_port(int(d)))
            if chosen_port != d:
                warn(f"{k}: 기본 {d}가 사용 중이라 {chosen_port}를 씁니다")
        env[k] = ask(k, chosen_port)
        if not env[k].isdigit():
            fail(f"{k}가 숫자가 아닙니다: {env[k]}")
    apple_silicon = sys.platform == "darwin" and platform.machine() == "arm64"
    env["WHISPER_ENABLED"] = cur("WHISPER_ENABLED", "1" if apple_silicon else "0")
    if env["WHISPER_ENABLED"] == "1" and not apple_silicon:
        fail("Whisper(mlx)는 Apple Silicon macOS에서만 동작합니다", "WHISPER_ENABLED=0으로 두세요")
    if env["WHISPER_ENABLED"] == "1":
        env["WHISPER_MODEL"] = ask("WHISPER_MODEL (large-v3 | large-v3-turbo)", cur("WHISPER_MODEL", "large-v3"))
    else:
        warn("WHISPER_ENABLED=0: Whisper 서버와 stt 별칭을 쓰지 않습니다")
        env.setdefault("WHISPER_MODEL", cur("WHISPER_MODEL", "large-v3"))
    env["WHISPER_API_BASE"] = f"http://127.0.0.1:{env['WHISPER_PORT']}/v1"
    env["STT_MAX_UPLOAD_MB"] = ask("STT_MAX_UPLOAD_MB", cur("STT_MAX_UPLOAD_MB", "25"))
    env["STT_RPM"] = ask("STT_RPM (stt 배포 rpm)", cur("STT_RPM", "30"))
    env["CLIENT_KEY_NAME"] = ask("CLIENT_KEY_NAME (기본 클라이언트 가상 키 이름)", cur("CLIENT_KEY_NAME", "default-client"))
    if not re.fullmatch(r"[a-z0-9-]+", env["CLIENT_KEY_NAME"]):
        fail(f"CLIENT_KEY_NAME은 영소문자·숫자·하이픈만 쓸 수 있습니다: {env['CLIENT_KEY_NAME']}")
    env["DEFAULT_RPM"] = ask("DEFAULT_RPM (가상 키 기본)", cur("DEFAULT_RPM", "60"))
    env["DEFAULT_TPM"] = ask("DEFAULT_TPM (가상 키 기본)", cur("DEFAULT_TPM", "100000"))

    # 3) 자동 생성 (기존 값 유지)
    env["LITELLM_MASTER_KEY"] = cur("LITELLM_MASTER_KEY") or "sk-" + secrets.token_urlsafe(32)
    env["LITELLM_SALT_KEY"] = cur("LITELLM_SALT_KEY") or "sk-" + secrets.token_urlsafe(32)
    if not env["LITELLM_MASTER_KEY"].startswith("sk-"):
        fail("LITELLM_MASTER_KEY는 'sk-'로 시작해야 합니다 (LiteLLM 요건)")
    env["POSTGRES_USER"] = cur("POSTGRES_USER", "gateway")
    env["POSTGRES_DB"] = cur("POSTGRES_DB", "gateway")
    env["POSTGRES_PASSWORD"] = cur("POSTGRES_PASSWORD") or secrets.token_hex(16)
    env["DATABASE_URL"] = (
        f"postgresql://{env['POSTGRES_USER']}:{env['POSTGRES_PASSWORD']}@127.0.0.1:{env['POSTGRES_PORT']}/{env['POSTGRES_DB']}"
    )
    env["REDIS_HOST"] = cur("REDIS_HOST", "127.0.0.1")

    write_env(env)
    info(f"{C['g']}✓{C['0']} .env 저장 (권한 600)")

    notes = render(env)
    for n in notes:
        warn(n)
    active = [p for p in env["ENABLED_PROVIDERS"].split(",") if p] + (["whisper"] if env["WHISPER_ENABLED"] == "1" else [])
    info(f"{C['g']}✓{C['0']} {OUTPUT.relative_to(ROOT)} 생성 (활성: {', '.join(active) or '없음'})")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
        fail("사용자가 중단했습니다")
