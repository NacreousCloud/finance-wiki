"""config.yaml 로드/저장. 대시보드에서 편집 가능."""
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
WIKI_DIR = DATA_DIR / "wiki"
STOCKS_DIR = DATA_DIR / "stocks"
DB_PATH = DATA_DIR / "db.sqlite"
SCHEMA_PATH = ROOT / "SCHEMA.md"

_lock = threading.Lock()


def load() -> dict:
    with _lock:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f)


def save(cfg: dict) -> None:
    with _lock:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)


def ensure_dirs() -> None:
    for d in (RAW_DIR, WIKI_DIR / "daily", WIKI_DIR / "companies", STOCKS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def get_company(cfg: dict, slug: str) -> dict | None:
    for c in cfg.get("companies", []):
        if c["slug"] == slug:
            return c
    return None
