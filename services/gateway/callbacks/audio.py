"""오디오 전사 요청용 LiteLLM 콜백.

- 업로드 크기 제한: async_pre_call_hook에서 STT_MAX_UPLOAD_MB를 넘으면 413.
- private 보장: model_info.private 배포를 부르는 요청에 no-log와 cache no-cache·no-store를 강제한다.
  외부 로그 콜백을 끄고, 응답(민감 내용)을 Redis 응답 캐시에서 읽지도 쓰지도 않는다.
- 오디오 길이(초) 기록: 기본 SpendLogs에는 남지 않으므로(스파이크 확인) 성공 로그 이벤트에서
  gateway_audio_usage 테이블에 기록한다. request_id는 LiteLLM_SpendLogs.request_id와 같아 조인할 수 있다.

config.yaml:  litellm_settings.callbacks: [callbacks.audio.audio_hooks]
"""

from __future__ import annotations

import logging
import os

from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

log = logging.getLogger("svc-ai-gateway.audio")

AUDIO_CALL_TYPES = {"atranscription", "transcription"}
MAX_UPLOAD_BYTES = int(float(os.environ.get("STT_MAX_UPLOAD_MB", "25")) * 1024 * 1024)

DDL = """
CREATE TABLE IF NOT EXISTS gateway_audio_usage (
    request_id   text PRIMARY KEY,
    api_key      text,
    key_alias    text,
    team_id      text,
    model_group  text,
    duration_s   double precision,
    created_at   timestamptz NOT NULL DEFAULT now()
)
"""
INSERT = """
INSERT INTO gateway_audio_usage (request_id, api_key, key_alias, team_id, model_group, duration_s)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (request_id) DO NOTHING
"""


def _upload_size(f) -> int | None:
    if f is None:
        return None
    if isinstance(f, (bytes, bytearray)):
        return len(f)
    if isinstance(f, tuple) and len(f) >= 2:  # (filename, content, ...)
        return _upload_size(f[1])
    if hasattr(f, "getbuffer"):  # BytesIO (프록시가 넘기는 형태)
        return f.getbuffer().nbytes
    if hasattr(f, "seek") and hasattr(f, "tell"):
        pos = f.tell()
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(pos)
        return size
    return None


def _is_private(model) -> bool:
    """요청 모델(별칭 또는 직접 이름)의 배포 중 하나라도 model_info.private이면 True."""
    if not model:
        return False
    from litellm.proxy.proxy_server import llm_router

    if llm_router is None:
        return False
    for d in llm_router.get_model_list(model_name=model) or []:
        if (d.get("model_info") or {}).get("private"):
            return True
    return False


class AudioHooks(CustomLogger):
    def __init__(self) -> None:
        super().__init__()
        self._table_ready = False

    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        if _is_private(data.get("model")):
            # private 보장: 외부 로그 콜백을 끈다. 클라이언트가 값을 바꿔도 덮어쓴다.
            # LiteLLM 내부 비용·사용량 기록(_PROXY_ 콜백)은 no-log와 무관하게 계속 돈다.
            data["no-log"] = True
            cache_ctl = data.get("cache") if isinstance(data.get("cache"), dict) else {}
            data["cache"] = {**cache_ctl, "no-cache": True, "no-store": True}
            log.info("private model %s: no-log, cache bypassed", data.get("model"))
        if call_type in AUDIO_CALL_TYPES:
            size = _upload_size(data.get("file"))
            if size is not None and size > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"audio file too large: {size} bytes > limit {MAX_UPLOAD_BYTES // (1024 * 1024)}MB (STT_MAX_UPLOAD_MB)",
                )
        return data

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        if kwargs.get("call_type") not in AUDIO_CALL_TYPES:
            return
        try:
            await self._record(kwargs, response_obj)
        except Exception:  # 기록 실패가 요청을 깨뜨리지 않게 한다
            log.exception("failed to record audio usage")

    async def _record(self, kwargs, response_obj) -> None:
        from litellm.proxy.proxy_server import prisma_client

        if prisma_client is None:
            return
        duration = getattr(response_obj, "duration", None)
        if duration is None and hasattr(response_obj, "get"):
            duration = response_obj.get("duration")
        slo = kwargs.get("standard_logging_object") or {}
        meta = slo.get("metadata") or {}
        if not self._table_ready:
            await prisma_client.db.execute_raw(DDL)
            self._table_ready = True
        await prisma_client.db.execute_raw(
            INSERT,
            slo.get("id") or kwargs.get("litellm_call_id"),
            meta.get("user_api_key_hash"),
            meta.get("user_api_key_alias"),
            meta.get("user_api_key_team_id"),
            slo.get("model_group"),
            float(duration) if duration is not None else None,
        )


audio_hooks = AudioHooks()
