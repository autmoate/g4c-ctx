"""Local Parakeet TDT STT worker on 127.0.0.1, complete WAV requests only."""
from __future__ import annotations

import io
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import soundfile as sf
from mediapipe.tasks.python.audio import audio_transcriber
from mediapipe.tasks.python.core import base_options

MODEL = os.environ.get("PARAKEET_MODEL_PATH", "")
HOST = os.environ.get("PARAKEET_HOST", "127.0.0.1")
PORT = int(os.environ.get("PARAKEET_PORT", "8093"))
CACHE = os.environ.get("PARAKEET_CACHE", "")
MAX_BYTES = int(os.environ.get("PARAKEET_MAX_BYTES", str(25 * 1024 * 1024)))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("parakeet")

TR = None
TR_LOCK = threading.Lock()


def build():
    opts = audio_transcriber.AudioTranscriberOptions(
        base_options=base_options.BaseOptions(
            model_asset_path=MODEL,
            delegate=base_options.BaseOptions.Delegate.CPU,
        ),
        sample_rate_hz=16000,
        cache_dir=CACHE,
    )
    transcriber = audio_transcriber.AudioTranscriber.create_from_options(opts)
    transcriber.prewarm()
    return transcriber


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _reply(self, status: int, payload: dict):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200, {"status": "ok"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length <= 0:
            self._reply(400, {"error": "missing length"})
            return
        if length > MAX_BYTES:
            self.close_connection = True
            self._reply(413, {"error": "audio too large"})
            return
        wav = self.rfile.read(length)
        try:
            info = sf.info(io.BytesIO(wav))
            if info.format != "WAV":
                raise ValueError("WAV required")
            if int(info.samplerate) != 16000 or int(info.channels) != 1:
                raise ValueError("16000 Hz mono required")
            data, rate = sf.read(io.BytesIO(wav), dtype="float32")
            data = np.asarray(data, dtype=np.float32)
            if int(rate) != 16000 or data.ndim > 1:
                raise ValueError("invalid audio")
            with TR_LOCK:
                result = TR.transcribe(data, end_of_stream=True)
            text = " ".join(segment.transcript for segment in result.segments).strip()
            self._reply(200, {"text": text})
        except Exception as exc:
            log.error("transcription failed: %s", type(exc).__name__)
            self._reply(500, {"error": "transcription failed"})


if __name__ == "__main__":
    if not MODEL or not Path(MODEL).is_file():
        raise SystemExit("PARAKEET_MODEL_PATH missing")
    if not CACHE:
        raise SystemExit("PARAKEET_CACHE missing")
    Path(CACHE).mkdir(parents=True, exist_ok=True)
    TR = build()
    log.info("parakeet worker ready")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
