"""On-demand local Parakeet worker and OGG/Opus to 16 kHz WAV conversion."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from modules.local_http import build_local_opener


class SttError(RuntimeError):
    pass


class SttManager:
    def __init__(
        self,
        *,
        python: Path,
        worker: Path,
        model: Path,
        cache: Path,
        host: str = "127.0.0.1",
        port: int = 8093,
        start_timeout: int = 60,
        timeout: int = 120,
        max_bytes: int = 25 * 1024 * 1024,
    ):
        self.python = Path(python)
        self.worker = Path(worker)
        self.model = Path(model)
        self.cache = Path(cache)
        self.host = host
        self.port = int(port)
        self.start_timeout = int(start_timeout)
        self.timeout = int(timeout)
        self.max_bytes = int(max_bytes)
        self.ffmpeg = shutil.which("ffmpeg")
        self._process: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._client = build_local_opener()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _health(self) -> bool:
        try:
            with self._client.open(self.url + "/health", timeout=1) as response:
                return response.status == 200
        except Exception:
            return False

    def _environment(self) -> dict[str, str]:
        cache = self.cache
        temp = cache / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        temp.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(cache, 0o700)
        except OSError:
            pass
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(cache),
            "TMPDIR": str(temp),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PARAKEET_MODEL_PATH": str(self.model),
            "PARAKEET_HOST": self.host,
            "PARAKEET_PORT": str(self.port),
            "PARAKEET_CACHE": str(cache),
            "PARAKEET_MAX_BYTES": str(self.max_bytes),
        }

    def _terminate_locked(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

    def ensure_started(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                if self._health():
                    return
            self._terminate_locked()
            self._process = subprocess.Popen(
                [str(self.python), str(self.worker)],
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            deadline = time.monotonic() + self.start_timeout
            while time.monotonic() < deadline:
                if self._process.poll() is not None:
                    raise SttError("Der lokale STT-Worker ist beendet.")
                if self._health():
                    return
                time.sleep(0.2)
            self._terminate_locked()
            raise SttError("Der lokale STT-Worker wurde nicht rechtzeitig bereit.")

    def to_wav(self, data: bytes, suffix: str = ".ogg") -> bytes:
        if not self.ffmpeg:
            raise SttError("FFmpeg fehlt.")
        self.cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="audio-", dir=self.cache) as tmp:
            source = Path(tmp) / f"in{suffix}"
            target = Path(tmp) / "out.wav"
            source.write_bytes(data)
            try:
                subprocess.run(
                    [
                        self.ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-i",
                        str(source),
                        "-ar",
                        "16000",
                        "-ac",
                        "1",
                        "-c:a",
                        "pcm_s16le",
                        "-f",
                        "wav",
                        str(target),
                    ],
                    check=True,
                    timeout=60,
                    capture_output=True,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise SttError("Audio konnte nicht konvertiert werden.") from exc
            return target.read_bytes()

    def transcribe(self, wav: bytes) -> str:
        self.ensure_started()
        request = urllib.request.Request(
            self.url + "/transcribe",
            data=wav,
            headers={"Content-Type": "application/octet-stream"},
        )
        try:
            with self._client.open(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except Exception as exc:
            self._terminate_locked()
            raise SttError("Der lokale STT-Worker war nicht erreichbar.") from exc
        text = (payload.get("text") or "").strip()
        return text

    def transcribe_audio(self, data: bytes, suffix: str = ".ogg") -> str:
        return self.transcribe(self.to_wav(data, suffix))

    def close(self) -> None:
        with self._lock:
            self._terminate_locked()
