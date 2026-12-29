"""Process configuration without automatic .env discovery."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = BASE_DIR / "models" / "gemma4-e2b" / "model.litertlm"


class ConfigError(RuntimeError):
    pass


def _value(environ: dict[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = environ.get(name)
        if value:
            return value
    return default


def parse_ids(raw: str, label: str, *, required: bool = False) -> frozenset[int]:
    raw = (raw or "").strip()
    if not raw:
        if required:
            raise ConfigError(f"{label} ist leer.")
        return frozenset()
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    try:
        ids = {int(part) for part in parts}
    except ValueError as exc:
        raise ConfigError(f"{label} enthält keine gültigen numerischen IDs.") from exc
    if 0 in ids:
        raise ConfigError(f"{label} enthält die ungültige ID 0.")
    return frozenset(ids)


def parse_labels(raw: str, label: str) -> dict[int, str]:
    raw = (raw or "").strip()
    if not raw:
        return {}
    labels: dict[int, str] = {}
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        user_raw, sep, name = item.partition(":")
        if not sep or not user_raw.strip() or not name.strip():
            raise ConfigError(f"{label} enthält ein ungültiges Label.")
        try:
            user_id = int(user_raw.strip())
        except ValueError as exc:
            raise ConfigError(f"{label} enthält eine ungültige ID.") from exc
        if user_id == 0 or user_id in labels:
            raise ConfigError(f"{label} enthält eine doppelte oder ungültige ID.")
        labels[user_id] = name.strip()
    return labels


def _bool(raw: str, default: bool = False) -> bool:
    return (raw or ("1" if default else "0")).strip().lower() in {"1", "true", "yes", "on"}


def _positive_int(raw: str, label: str, default: int, minimum: int = 256) -> int:
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{label} muss eine Ganzzahl sein.") from exc
    if value < minimum:
        raise ConfigError(f"{label} ist zu klein.")
    return value


@dataclass(frozen=True)
class Config:
    telegram_token: str
    allowed_user_ids: frozenset[int]
    allowed_group_ids: frozenset[int]
    user_labels: dict[int, str]
    model_path: Path
    timezone_name: str
    timezone: ZoneInfo
    context_tokens: int
    output_tokens: int
    state_dir: Path
    parakeet_enabled: bool
    parakeet_preload: bool
    parakeet_python: Path | None
    parakeet_worker: Path
    parakeet_model: Path
    parakeet_cache: Path
    parakeet_host: str
    parakeet_port: int
    parakeet_start_timeout: int
    parakeet_timeout: int
    parakeet_max_bytes: int
    parakeet_max_seconds: int
    duckling_host: str
    duckling_port: int
    duckling_timeout: int


def load_config(environ: dict[str, str] | None = None) -> Config:
    env = dict(os.environ if environ is None else environ)
    token = _value(env, "TELEGRAM_BOT_TOKEN", "G4C_TELEGRAM_BOT_TOKEN")
    if not token:
        raise ConfigError("TELEGRAM_BOT_TOKEN fehlt.")
    user_raw = (
        env["TELEGRAM_ALLOWED_USER_IDS"]
        if "TELEGRAM_ALLOWED_USER_IDS" in env
        else env.get("G4C_ALLOWED_USER_IDS", "")
    )
    users = parse_ids(user_raw, "TELEGRAM_ALLOWED_USER_IDS", required=True)
    group_raw = (
        env["TELEGRAM_ALLOWED_GROUP_IDS"]
        if "TELEGRAM_ALLOWED_GROUP_IDS" in env
        else env.get("G4C_ALLOWED_CHAT_IDS", "")
    )
    groups = parse_ids(group_raw, "TELEGRAM_ALLOWED_GROUP_IDS")
    labels = parse_labels(
        _value(env, "TELEGRAM_USER_LABELS", "G4C_USER_LABELS"),
        "TELEGRAM_USER_LABELS",
    )
    unknown_labels = set(labels) - set(users)
    if unknown_labels:
        raise ConfigError("TELEGRAM_USER_LABELS enthält eine nicht erlaubte ID.")
    model_path = Path(
        _value(env, "GEMMA_MODEL_PATH", default=str(DEFAULT_MODEL))
    ).expanduser()
    if not model_path.is_file():
        raise ConfigError("GEMMA_MODEL_PATH verweist auf keine lesbare Datei.")
    timezone_name = _value(env, "TIMEZONE", "G4C_TZ", default="Europe/Berlin")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError("TIMEZONE ist unbekannt.") from exc
    context_tokens = _positive_int(
        _value(env, "CONTEXT_TOKENS"), "CONTEXT_TOKENS", 4096
    )
    output_tokens = _positive_int(
        _value(env, "OUTPUT_TOKENS"), "OUTPUT_TOKENS", 320
    )
    if context_tokens <= output_tokens + 512:
        raise ConfigError("CONTEXT_TOKENS ist für OUTPUT_TOKENS zu klein.")
    state_dir = Path(
        _value(env, "STATE_DIR", default=str(BASE_DIR / "state"))
    ).expanduser()
    parakeet_enabled = _bool(_value(env, "PARAKEET_ENABLED"), False)
    parakeet_preload = _bool(_value(env, "PARAKEET_PRELOAD"), True)
    parakeet_python_raw = _value(env, "PARAKEET_VENV_PYTHON")
    parakeet_python = Path(parakeet_python_raw).expanduser() if parakeet_python_raw else None
    parakeet_worker = Path(
        _value(env, "PARAKEET_WORKER", default=str(BASE_DIR / "scripts" / "parakeet_worker.py"))
    ).expanduser()
    parakeet_model = Path(
        _value(
            env,
            "PARAKEET_MODEL_PATH",
            default=str(BASE_DIR / "models" / "parakeet_tdt_0.6b_v3_5s_i8_stateful.litertlm"),
        )
    ).expanduser()
    parakeet_cache = Path(
        _value(env, "PARAKEET_CACHE", default=str(state_dir / "parakeet-cache"))
    ).expanduser()
    if parakeet_enabled:
        if parakeet_python is None or not parakeet_python.is_file():
            raise ConfigError("PARAKEET_VENV_PYTHON fehlt oder ist nicht lesbar.")
        if not parakeet_worker.is_file():
            raise ConfigError("PARAKEET_WORKER fehlt oder ist nicht lesbar.")
        if not parakeet_model.is_file():
            raise ConfigError("PARAKEET_MODEL_PATH fehlt oder ist nicht lesbar.")
    return Config(
        telegram_token=token,
        allowed_user_ids=users,
        allowed_group_ids=groups,
        user_labels=labels,
        model_path=model_path,
        timezone_name=timezone_name,
        timezone=timezone,
        context_tokens=context_tokens,
        output_tokens=output_tokens,
        state_dir=state_dir,
        parakeet_enabled=parakeet_enabled,
        parakeet_preload=parakeet_preload,
        parakeet_python=parakeet_python,
        parakeet_worker=parakeet_worker,
        parakeet_model=parakeet_model,
        parakeet_cache=parakeet_cache,
        parakeet_host=_value(env, "PARAKEET_HOST", default="127.0.0.1"),
        parakeet_port=_positive_int(
            _value(env, "PARAKEET_PORT"), "PARAKEET_PORT", 8093, 1
        ),
        parakeet_start_timeout=_positive_int(
            _value(env, "PARAKEET_START_TIMEOUT"), "PARAKEET_START_TIMEOUT", 60, 1
        ),
        parakeet_timeout=_positive_int(
            _value(env, "PARAKEET_TIMEOUT"), "PARAKEET_TIMEOUT", 120, 1
        ),
        parakeet_max_bytes=_positive_int(
            _value(env, "PARAKEET_MAX_BYTES"), "PARAKEET_MAX_BYTES", 25 * 1024 * 1024, 1024
        ),
        parakeet_max_seconds=_positive_int(
            _value(env, "PARAKEET_MAX_SECONDS"), "PARAKEET_MAX_SECONDS", 120, 1
        ),
        duckling_host=_value(
            env, "DUCKLING_HOST", "G4C_DUCKLING_HOST", default="127.0.0.1"
        ),
        duckling_port=_positive_int(
            _value(env, "DUCKLING_PORT", "G4C_DUCKLING_PORT"),
            "DUCKLING_PORT",
            18739,
            1,
        ),
        duckling_timeout=_positive_int(
            _value(env, "DUCKLING_TIMEOUT", "G4C_DUCKLING_TIMEOUT"),
            "DUCKLING_TIMEOUT",
            3,
            1,
        ),
    )
