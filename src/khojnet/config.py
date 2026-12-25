"""Paths, .env loading, tier registry and startup checks."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tomllib
from functools import cache
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
# Reference corpus + india-osint registry; override with KHOJNET_RESEARCH.
RESEARCH = Path(os.environ.get("KHOJNET_RESEARCH", ROOT.parent / "dtc-driver-hiring"))


def data_dir() -> Path:
    return Path(os.environ.get("KHOJNET_DATA", ROOT / "data"))


def db_path() -> Path:
    return Path(os.environ.get("KHOJNET_DB", data_dir() / "khojnet.db"))


def load_env(path: Path | None = None) -> None:
    """Load KEY=VALUE lines in order; ${VAR} expands from earlier keys or the shell. Shell env wins."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        value = os.path.expandvars(value)
        if "${" in value or re.search(r"\$[A-Za-z_]", value):
            raise ValueError(f"{path.name}: unresolved variable in {key}")
        os.environ.setdefault(key, value)


def setup() -> None:
    load_env()
    d = data_dir()
    for sub in ("archive", "hitl", "models", ".crawl4ai", "drop/court", "drop/official", "drop/news"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("CRAWL4_AI_BASE_DIRECTORY", str(d / ".crawl4ai"))
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(d / "models"))
    os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
    _install_redactor()


# --- tiers -----------------------------------------------------------------

def host(url: str) -> str:
    h = urlparse(url if "//" in url else "//" + url).hostname or ""
    return h.removeprefix("www.")


@cache
def tiers() -> dict:
    return tomllib.loads((ROOT / "tiers.toml").read_text(encoding="utf-8"))


@cache
def tier1_registry() -> dict[str, dict]:
    """host -> india-osint entry (with `gated` flag). Hosts in tiers.toml [tier1].extra are added."""
    reg: dict[str, dict] = {}
    entries = RESEARCH / "tools/repos/india-osint/research/entries.json"
    if entries.exists():
        for e in json.loads(entries.read_text(encoding="utf-8")):
            access, status = str(e.get("access", "")).lower(), str(e.get("status", "")).lower()
            e["gated"] = any(w in access for w in ("captcha", "login")) or status == "unreachable"
            reg.setdefault(host(e["url"]), e)
    for h in tiers()["tier1"]["extra"]:
        reg.setdefault(h, {"url": "https://" + h, "category": "extra", "gated": False})
    for h in tiers()["tier1"]["gated"]:
        reg.setdefault(h, {"url": "https://" + h, "category": "extra"})["gated"] = True
    return reg


def _match(h: str, hosts) -> bool:
    return any(h == x or h.endswith("." + x) for x in hosts)


def tier_of(url: str) -> str:
    h = host(url)
    if _match(h, tier1_registry()):
        return "IN_OFFICIAL"
    if _match(h, tiers()["tier2"]["domains"]):
        return "IN_NEWS"
    if h.endswith((".gov.in", ".nic.in")):
        return "IN_OFFICIAL"
    return "GLOBAL_FALLBACK"


def is_gated(url: str) -> bool:
    h = host(url)
    return any(e["gated"] for x, e in tier1_registry().items() if h == x or h.endswith("." + x))


# --- startup ---------------------------------------------------------------

def check_startup() -> list[str]:
    """Return problems; empty list means OCR and browser are ready."""
    problems = []
    if not shutil.which("tesseract"):
        problems.append("tesseract not installed")
    else:
        langs = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout.split()
        problems += [f"tesseract language '{l}' missing (install tesseract-data-{l})" for l in ("eng", "hin") if l not in langs]
    if not (shutil.which("chromium") or shutil.which("chromium-browser")):
        problems.append("chromium not found (Crawl4AI JS fallback disabled)")
    return problems


# --- log redaction ---------------------------------------------------------

_PII = [
    (re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b"), "[AADHAAR]"),
    (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"), "[PAN]"),
    (re.compile(r"\b[A-Z]{2}[-\s]?\d{2}[-\s]?\d{4}[-\s]?\d{7}\b"), "[DL]"),
    (re.compile(r"\b(?:sk|gsk|sgai|AIza|AQ\.)[-_A-Za-z0-9.]{16,}"), "[KEY]"),
]


class _Redact(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        for rx, sub in _PII:
            msg = rx.sub(sub, msg)
        return msg


def _install_redactor() -> None:
    h = logging.StreamHandler()
    h.setFormatter(_Redact("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("khojnet")
    if not root.handlers:
        root.addHandler(h)
        root.setLevel(os.environ.get("KHOJNET_LOG", "WARNING"))
