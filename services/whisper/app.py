"""OpenAI 호환 Whisper 전사 서버 (mlx-whisper, Apple Silicon Metal).

게이트웨이(LiteLLM)의 내부 백엔드다. 외부에 직접 노출하지 않으며 127.0.0.1에만 바인딩한다.

  POST /v1/audio/transcriptions   multipart: file, model, language, prompt, response_format, temperature
  GET  /health                    모델 로드·워밍업이 끝나야 200

환경변수:
  WHISPER_MODEL       large-v3 | large-v3-turbo | <HF repo id>   (기본 large-v3)
  WHISPER_PORT        기본 9811
  STT_MAX_UPLOAD_MB   업로드 상한(MB), 기본 25
  WHISPER_MAX_QUEUE   추론 대기 요청 상한. 넘으면 503, 기본 4
  WHISPER_DEFAULT_LANGUAGE  요청에 language가 없을 때 쓸 언어, 기본 ko (빈 값이면 자동 감지)
  WHISPER_CONDITION_ON_PREVIOUS_TEXT  기본 0. 1이면 이전 구간 텍스트를 다음 구간 프롬프트로 쓴다
                      (스파이크에서 large-v3가 이 옵션으로 반복·환각을 일으켜 CER 0.23 → 끄면 0.034)
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse

log = logging.getLogger("whisper")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

MODEL_ALIASES = {
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "turbo": "mlx-community/whisper-large-v3-turbo",
}
HOST = "127.0.0.1"  # 의도적으로 고정. 외부 노출은 게이트웨이만 한다.
PORT = int(os.environ.get("WHISPER_PORT", "9811"))
MODEL_NAME = os.environ.get("WHISPER_MODEL", "large-v3")
MODEL_REPO = MODEL_ALIASES.get(MODEL_NAME, MODEL_NAME)
MAX_UPLOAD_BYTES = int(float(os.environ.get("STT_MAX_UPLOAD_MB", "25")) * 1024 * 1024)
MAX_QUEUE = int(os.environ.get("WHISPER_MAX_QUEUE", "4"))
DEFAULT_LANGUAGE = os.environ.get("WHISPER_DEFAULT_LANGUAGE", "ko") or None
CONDITION_ON_PREVIOUS_TEXT = os.environ.get("WHISPER_CONDITION_ON_PREVIOUS_TEXT", "0") == "1"
SAMPLE_RATE = 16000
RESPONSE_FORMATS = {"json", "text", "verbose_json"}


def ensure_ffmpeg() -> None:
    """mlx-whisper는 ffmpeg 실행 파일로 디코딩한다. 시스템에 없으면 imageio-ffmpeg 번들을 PATH에 올린다."""
    if shutil.which("ffmpeg"):
        return
    import imageio_ffmpeg

    exe = imageio_ffmpeg.get_ffmpeg_exe()
    shim = Path(tempfile.gettempdir()) / f"svc-ai-gateway-ffmpeg-{os.getuid()}"
    shim.mkdir(exist_ok=True)
    link = shim / "ffmpeg"
    if not link.exists():
        link.symlink_to(exe)
    os.environ["PATH"] = f"{shim}{os.pathsep}{os.environ.get('PATH', '')}"
    log.info("system ffmpeg not found; using bundled %s", exe)


class State:
    ready = False
    model_path: str | None = None
    sem = asyncio.Semaphore(1)
    waiting = 0
    served = 0  # 처리한 전사 요청 수 (verify가 캐시 우회 여부를 확인할 때 쓴다)


def _load_model() -> str:
    from huggingface_hub import snapshot_download
    import mlx_whisper

    t = time.time()
    path = snapshot_download(MODEL_REPO)
    # 1초 무음으로 워밍업: 가중치 로드와 Metal 커널 컴파일을 기동 시점에 끝낸다.
    mlx_whisper.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), path_or_hf_repo=path, language="en")
    log.info("model %s ready in %.1fs (%s)", MODEL_NAME, time.time() - t, path)
    return path


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_ffmpeg()
    State.model_path = await asyncio.to_thread(_load_model)
    State.ready = True
    yield


app = FastAPI(title="svc-ai-gateway whisper", lifespan=lifespan)


@app.get("/health")
async def health():
    if not State.ready:
        return JSONResponse({"status": "loading", "model": MODEL_NAME}, status_code=503)
    return {"status": "ok", "model": MODEL_NAME, "repo": MODEL_REPO, "waiting": State.waiting, "served": State.served}


async def _read_limited(upload: UploadFile) -> bytes:
    chunks, size = [], 0
    while chunk := await upload.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"file too large: limit {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
        chunks.append(chunk)
    return b"".join(chunks)


def _transcribe(data: bytes, filename: str, language: str | None, prompt: str | None, temperature: float) -> dict:
    import mlx_whisper
    from mlx_whisper.audio import load_audio

    suffix = Path(filename or "audio").suffix or ".bin"
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(data)
        f.flush()
        try:
            audio = load_audio(f.name)
        except Exception as e:  # ffmpeg 디코딩 실패
            raise HTTPException(400, f"could not decode audio: {e}") from e
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=State.model_path,
        language=language or DEFAULT_LANGUAGE,
        initial_prompt=prompt or None,
        temperature=temperature,
        condition_on_previous_text=CONDITION_ON_PREVIOUS_TEXT,
    )
    result["duration"] = round(len(audio) / SAMPLE_RATE, 3)
    return result


@app.post("/v1/audio/transcriptions")
async def transcriptions(
    file: UploadFile = File(...),
    model: str = Form("whisper-1"),
    language: str | None = Form(None),
    prompt: str | None = Form(None),
    response_format: str = Form("json"),
    temperature: float = Form(0.0),
):
    if not State.ready:
        raise HTTPException(503, "model is loading")
    if response_format not in RESPONSE_FORMATS:
        raise HTTPException(400, f"unsupported response_format {response_format!r}; use one of {sorted(RESPONSE_FORMATS)}")
    data = await _read_limited(file)
    if not data:
        raise HTTPException(400, "empty file")

    if State.waiting >= MAX_QUEUE:
        raise HTTPException(503, f"busy: {State.waiting} requests waiting", headers={"Retry-After": "10"})
    State.waiting += 1
    queued = True
    try:
        async with State.sem:
            State.waiting -= 1
            queued = False
            t = time.time()
            result = await asyncio.to_thread(_transcribe, data, file.filename, language, prompt, temperature)
    finally:
        if queued:  # 대기 중 연결이 끊긴 경우
            State.waiting -= 1
    State.served += 1
    log.info("transcribed %.1fs audio in %.1fs (model=%s, req_model=%s)", result["duration"], time.time() - t, MODEL_NAME, model)

    text = result["text"].strip()
    if response_format == "text":
        return PlainTextResponse(text)
    if response_format == "json":
        return {"text": text}
    return {
        "task": "transcribe",
        "language": result.get("language") or language,
        "duration": result["duration"],
        "text": text,
        "segments": [
            {
                "id": s["id"],
                "seek": s.get("seek"),
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
                "tokens": s.get("tokens"),
                "temperature": s.get("temperature"),
                "avg_logprob": s.get("avg_logprob"),
                "compression_ratio": s.get("compression_ratio"),
                "no_speech_prob": s.get("no_speech_prob"),
            }
            for s in result.get("segments", [])
        ],
    }


def main() -> None:
    import uvicorn

    if MAX_UPLOAD_BYTES <= 0:
        sys.exit("STT_MAX_UPLOAD_MB must be positive")
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
