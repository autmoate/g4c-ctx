#!/usr/bin/env python3
"""Pre-commit/pre-push privacy guard for operational and benchmark artifacts.

Prints only category and location (never the matched sensitive value) and exits
non-zero on findings.
"""
from __future__ import annotations

import argparse
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_NAMES = re.compile(
    r"(^|/)(?:\.env(?:\..*)?|override\.env(?:\..*)?|.*\.(?:sqlite3?|litertlm|onnx|"
    r"safetensors|gguf|pt|pth|pem|key|p12|crt|kdbx|enc|age|log|ogg|wav|mp3|m4a|flac|"
    r"tar|tgz|zip|gz))$", re.I)
ALLOWED_NAMES = {".env.example"}
SECRET_PATTERNS = [
    ("telegram_token", re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b")),
    ("private_key", re.compile(r"BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY")),
    ("api_token", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")),
    ("env_secret_assignment", re.compile(r"(?m)^\s*(?:export\s+)?[\"']?([A-Z][A-Z0-9_]*(?:_?TOKEN|_SECRET|_PASSWORD|_API_KEY|APIKEY|_PASSWD)[A-Z0-9_]*)[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9_:/+.-]{24,})")),
]
ARTIFACT_PATTERNS = [
    ("personal_path", re.compile(r"(?:/home|/Users)/[A-Za-z0-9._-]+")),
    ("production_path", re.compile(r"/opt/(?!((?:parakeet-)?venv)(?![A-Za-z0-9._-]))[A-Za-z0-9._-]+")),
    ("ipv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("hostname_domain", re.compile(r"\b[a-zA-Z0-9-]+\.(?:local|lan|home|internal|ts\.net|duckdns\.org|fritz\.box)\b", re.I)),
    ("numeric_id_context", re.compile(r"(?i)(?:chat[_-]?id|user[_-]?id|owner[_-]?id|group[_-]?id|allowed[_-]?(?:user|chat)[a-z_]*|admin[_-]?[a-z_]*|uid|telegram[_-]?id)\s*[\"']?\s*[:=]\s*[\"']?(-?\d{8,15})")),
    ("hostname_field", re.compile(r'(?i)"(?:host|hostname)"\s*:\s*"[^"<]{3,}"')),
]
ARTIFACT_PREFIXES = (
    "docs/", "benchmarks/", "deploy/", "AGENTS.md", "README.md", "finetuning/README.md",
)
SKIP_ARTIFACT_FILES = {"parakeet/uv.lock", "uv.lock", "finetuning/data/manifest.json"}
IP_ALLOW = {
    ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("0.0.0.0/32"),
    ipaddress.ip_network("192.0.2.0/24"), ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
}
EMAIL_ALLOW = re.compile(r"(?i)(?:@example\.(?:com|org|invalid)$|@localhost$|@users\.noreply\.github\.com$|^noreply@github\.com$|^maintainers@example\.invalid$)")


def _artifact(path: str) -> bool:
    if path in SKIP_ARTIFACT_FILES:
        return False
    return any(path == p or path.startswith(p) for p in ARTIFACT_PREFIXES)


def _ip_allowed(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True
    return any(ip in net for net in IP_ALLOW)


def scan_text(path: str, text: str) -> list[tuple[str, int, str]]:
    findings: list[tuple[str, int, str]] = []
    if path not in ALLOWED_NAMES and FORBIDDEN_NAMES.search(path):
        findings.append((path, 0, "forbidden_filename"))
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pat in SECRET_PATTERNS:
            for m in pat.finditer(line):
                if name == "env_secret_assignment":
                    val = m.group(2)
                    if re.search(r"(?i)(test|dummy|fake|example|placeholder|sample|redacted|<|>|\$|os\.environ|getenv)", val):
                        continue
                findings.append((path, lineno, name))
                break
        if not _artifact(path):
            continue
        for name, pat in ARTIFACT_PATTERNS:
            for m in pat.finditer(line):
                if name == "ipv4" and _ip_allowed(m.group(0)):
                    continue
                if name == "email" and EMAIL_ALLOW.search(m.group(0)):
                    continue
                findings.append((path, lineno, name))
                break
    return findings


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def _staged_files() -> list[str]:
    raw = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR").decode()
    return [x for x in raw.splitlines() if x]


def _tracked_files() -> list[str]:
    return [x for x in _git("ls-files").decode().splitlines() if x]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true", help="scan staged blob contents")
    mode.add_argument("--all", action="store_true", help="scan all tracked files")
    args = ap.parse_args(argv)
    files = _staged_files() if args.staged else _tracked_files()
    findings: list[tuple[str, int, str]] = []
    for path in files:
        try:
            if args.staged:
                data = _git("show", f":{path}")
            else:
                data = (ROOT / path).read_bytes()
        except (OSError, subprocess.CalledProcessError):
            continue
        if b"\x00" in data or len(data) > 5_000_000:
            continue
        text = data.decode("utf-8", "replace")
        findings.extend(scan_text(path, text))
    # Also scan commit messages for accidental secrets/tokens (no identity emails).
    if args.all:
        try:
            msgs = _git("log", "--all", "--format=%B%x00").decode("utf-8", "replace").split("\x00")
            for msg in msgs:
                for lineno, line in enumerate(msg.splitlines(), 1):
                    for name, pat in SECRET_PATTERNS:
                        if pat.search(line):
                            findings.append(("<commit-message>", lineno, name))
                            break
                    for name, pat in ARTIFACT_PATTERNS[:2]:
                        if pat.search(line):
                            findings.append(("<commit-message>", lineno, name))
                            break
        except subprocess.CalledProcessError:
            pass
    if findings:
        seen = set()
        for path, lineno, name in findings:
            key = (path, lineno, name)
            if key in seen:
                continue
            seen.add(key)
            loc = f"{path}:{lineno}" if lineno else path
            print(f"PRIVACY_FAIL {loc} [{name}]", file=sys.stderr)
        print(f"Datenschutzcheck fehlgeschlagen: {len(seen)} Fund(e). Keine Werte werden ausgegeben.", file=sys.stderr)
        return 1
    print(f"Datenschutzcheck OK ({len(files)} Datei(en) geprueft)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
