"""SQLite 저장소 — 기사 메타, 실행 이력, LLM 토큰 사용량."""
import json
import sqlite3
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import DB_PATH

KST = ZoneInfo("Asia/Seoul")
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE NOT NULL,
    source_key TEXT NOT NULL,
    title TEXT NOT NULL,
    lead TEXT DEFAULT '',
    published_at TEXT,
    scraped_at TEXT,
    raw_path TEXT,
    thumb TEXT,
    images TEXT DEFAULT '[]',
    tags TEXT DEFAULT '[]',
    importance INTEGER DEFAULT 0,
    companies TEXT DEFAULT '[]',
    sentiments TEXT DEFAULT '{}',
    one_liner TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'scraped'
);
CREATE INDEX IF NOT EXISTS idx_articles_pub ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    status TEXT DEFAULT 'running',
    detail TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT,
    stage TEXT,
    mode TEXT,
    model TEXT,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0
);
"""


def now_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        _local.conn = c
    return c


def init_db() -> None:
    conn().executescript(SCHEMA)
    conn().commit()


def _row_to_article(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("images", "tags", "companies"):
        d[k] = json.loads(d.get(k) or "[]")
    d["sentiments"] = json.loads(d.get("sentiments") or "{}")
    return d


def insert_article(a: dict) -> int | None:
    """URL 중복이면 None 반환 (중복 제거)."""
    try:
        cur = conn().execute(
            """INSERT INTO articles(url, source_key, title, lead, published_at,
               scraped_at, raw_path, thumb, images, companies)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (a["url"], a["source_key"], a["title"], a.get("lead", ""),
             a.get("published_at"), now_kst(), a.get("raw_path"),
             a.get("thumb"), json.dumps(a.get("images", []), ensure_ascii=False),
             json.dumps(a.get("companies", []), ensure_ascii=False)),
        )
        conn().commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def url_exists(url: str) -> bool:
    return conn().execute("SELECT 1 FROM articles WHERE url=?", (url,)).fetchone() is not None


def update_article(aid: int, **fields) -> None:
    sets, vals = [], []
    for k, v in fields.items():
        if k in ("images", "tags", "companies", "sentiments"):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        vals.append(v)
    vals.append(aid)
    conn().execute(f"UPDATE articles SET {', '.join(sets)} WHERE id=?", vals)
    conn().commit()


def get_article(aid: int) -> dict | None:
    r = conn().execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()
    return _row_to_article(r) if r else None


def list_articles(date: str | None = None, source: str | None = None,
                  company: str | None = None, q: str | None = None,
                  status: str | None = None, limit: int = 500) -> list[dict]:
    sql, vals = "SELECT * FROM articles WHERE 1=1", []
    if date:
        sql += " AND published_at LIKE ?"
        vals.append(f"{date}%")
    if source:
        sql += " AND source_key=?"
        vals.append(source)
    if company:
        sql += " AND companies LIKE ?"
        vals.append(f'%"{company}"%')
    if q:
        sql += " AND (title LIKE ? OR lead LIKE ?)"
        vals += [f"%{q}%", f"%{q}%"]
    if status:
        sql += " AND status=?"
        vals.append(status)
    sql += " ORDER BY published_at DESC, id DESC LIMIT ?"
    vals.append(limit)
    return [_row_to_article(r) for r in conn().execute(sql, vals).fetchall()]


def counts() -> dict:
    c = conn()
    total = c.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    by_source = {r[0]: r[1] for r in c.execute(
        "SELECT source_key, COUNT(*) FROM articles GROUP BY source_key")}
    by_status = {r[0]: r[1] for r in c.execute(
        "SELECT status, COUNT(*) FROM articles GROUP BY status")}
    by_date = [{"date": r[0], "n": r[1]} for r in c.execute(
        "SELECT substr(published_at,1,10) d, COUNT(*) FROM articles GROUP BY d ORDER BY d DESC LIMIT 14")]
    return {"total": total, "by_source": by_source, "by_status": by_status, "by_date": by_date}


def dates_with_articles() -> list[str]:
    return [r[0] for r in conn().execute(
        "SELECT DISTINCT substr(published_at,1,10) FROM articles ORDER BY 1 DESC").fetchall() if r[0]]


# ---- runs ----

def start_run(kind: str, detail: dict | None = None) -> int:
    cur = conn().execute(
        "INSERT INTO runs(kind, started_at, detail) VALUES(?,?,?)",
        (kind, now_kst(), json.dumps(detail or {}, ensure_ascii=False)))
    conn().commit()
    return cur.lastrowid


def finish_run(rid: int, status: str, detail: dict | None = None) -> None:
    conn().execute(
        "UPDATE runs SET finished_at=?, status=?, detail=? WHERE id=?",
        (now_kst(), status, json.dumps(detail or {}, ensure_ascii=False), rid))
    conn().commit()


def recent_runs(limit: int = 10) -> list[dict]:
    rows = conn().execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["detail"] = json.loads(d.get("detail") or "{}")
        out.append(d)
    return out


# ---- llm usage ----

def add_usage(stage: str, mode: str, model: str, input_tokens: int, output_tokens: int) -> None:
    conn().execute(
        "INSERT INTO llm_usage(ts, stage, mode, model, input_tokens, output_tokens) VALUES(?,?,?,?,?,?)",
        (now_kst(), stage, mode, model, input_tokens, output_tokens))
    conn().commit()


def usage_summary() -> dict:
    r = conn().execute(
        "SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), COUNT(*) FROM llm_usage").fetchone()
    by_stage = [dict(x) for x in conn().execute(
        """SELECT stage, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens, COUNT(*) calls
           FROM llm_usage GROUP BY stage""").fetchall()]
    return {"input_tokens": r[0], "output_tokens": r[1], "calls": r[2], "by_stage": by_stage}
