"""On-demand local Parakeet worker and OGG/Opus to 16 kHz WAV conversion."""
from __future__ import annotations

import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path


class SttError(RuntimeError):
    pass


_ORDINALS = {
    "erst": 1,
    "zweit": 2,
    "dritt": 3,
    "viert": 4,
    "fünft": 5,
    "sechst": 6,
    "siebt": 7,
    "siebent": 7,
    "acht": 8,
    "neunt": 9,
    "zehnt": 10,
    "elft": 11,
    "zwölft": 12,
    "dreizehnt": 13,
    "vierzehnt": 14,
    "fünfzehnt": 15,
    "sechzehnt": 16,
    "siebzehnt": 17,
    "achtzehnt": 18,
    "neunzehnt": 19,
    "zwanzigst": 20,
    "einundzwanzigst": 21,
    "zweiundzwanzigst": 22,
    "dreiundzwanzigst": 23,
    "vierundzwanzigst": 24,
    "fünfundzwanzigst": 25,
    "sechsundzwanzigst": 26,
    "siebenundzwanzigst": 27,
    "achtundzwanzigst": 28,
    "neunundzwanzigst": 29,
    "dreißigst": 30,
    "dreissigst": 30,
    "einunddreißigst": 31,
    "einunddreissigst": 31,
}
_MONTHS = {
    "januar": 1,
    "jänner": 1,
    "jaenner": 1,
    "februar": 2,
    "märz": 3,
    "maerz": 3,
    "april": 4,
    "mai": 5,
    "juni": 6,
    "juli": 7,
    "august": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "dezember": 12,
}
_ORDINAL_SUFFIX = r"(?:e|en|em|er|es)?"
_ORDINAL_STEMS = "|".join(
    re.escape(stem) for stem in sorted(_ORDINALS, key=len, reverse=True)
)
_MONTH_NAMES = "|".join(
    re.escape(name) for name in sorted(_MONTHS, key=len, reverse=True)
)
_DAY = rf"(?P<day>{_ORDINAL_STEMS}){_ORDINAL_SUFFIX}"
_MONTH = rf"(?P<month>{_ORDINAL_STEMS}){_ORDINAL_SUFFIX}"
_ORDINAL_PAIR = re.compile(rf"\b{_DAY}\s+{_MONTH}\b", re.IGNORECASE)
_NAMED_PAIR = re.compile(
    rf"\b{_DAY}\s+(?P<month_name>{_MONTH_NAMES})\b", re.IGNORECASE
)


def _replace_ordinal_pair(match: re.Match) -> str:
    day = _ORDINALS.get(match.group("day").lower())
    month = _ORDINALS.get(match.group("month").lower())
    if day is None or month is None or not 1 <= day <= 31 or not 1 <= month <= 12:
        return match.group(0)
    return f"{day}.{month}."


def _replace_named_pair(match: re.Match) -> str:
    day = _ORDINALS.get(match.group("day").lower())
    month = _MONTHS.get(match.group("month_name").lower())
    if day is None or month is None:
        return match.group(0)
    return f"{day}.{month}."


def normalize_transcript(text: str) -> str:
    clean = text or ""
    clean = _NAMED_PAIR.sub(_replace_named_pair, clean)
    return _ORDINAL_PAIR.sub(_replace_ordinal_pair, clean)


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

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _health(self) -> bool:
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=1) as response:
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
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except Exception as exc:
            self._terminate_locked()
            raise SttError("Der lokale STT-Worker war nicht erreichbar.") from exc
        text = (payload.get("text") or "").strip()
        return normalize_transcript(text)

    def transcribe_audio(self, data: bytes, suffix: str = ".ogg") -> str:
        return self.transcribe(self.to_wav(data, suffix))

    def close(self) -> None:
        with self._lock:
            self._terminate_locked()
