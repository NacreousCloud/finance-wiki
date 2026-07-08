"""수집/처리 잡 실행 — 수동 트리거·스케줄 공용. 진행 상태 추적."""
import logging
import threading
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, db
from .llm import pipeline
from .scraper import stocks
from .scraper.article import fetch_article, match_companies
from .scraper.listing import collect_source, make_session

log = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")

_state = {"running": False, "phase": "", "detail": "", "last_result": None}
_lock = threading.Lock()


def get_state() -> dict:
    with _lock:
        return dict(_state)


def _set(phase: str, detail: str = "") -> None:
    with _lock:
        _state["phase"] = phase
        _state["detail"] = detail


def collect(cfg: dict, target_date: str | None = None,
            per_source_limit: int | None = None) -> dict:
    sc = cfg["scraping"]
    limit = per_source_limit or sc.get("per_source_limit", 50)
    delay = sc.get("request_delay", 0.4)
    session = make_session()
    stats = {"sources": {}, "inserted": 0, "dates": set()}

    for source in cfg["sources"]:
        _set("scrape:list", source["name"])
        items = collect_source(session, source, limit, target_date,
                               delay=delay, max_pages=sc.get("max_pages", 40))
        ok = 0
        for idx, it in enumerate(items):
            if db.url_exists(it.url):
                continue
            _set("scrape:article", f'{source["name"]} {idx + 1}/{len(items)}')
            date_dir = (it.published_at or "unknown")[:10] or "unknown"
            art = fetch_article(session, it.url, date_dir)
            if art is None:
                continue
            published = art["published_at"] or it.published_at
            aid = db.insert_article({
                "url": it.url, "source_key": source["key"],
                "title": art["title"] or it.title, "lead": it.lead,
                "published_at": published, "raw_path": art["raw_path"],
                "thumb": it.thumb, "images": art["images"],
                "companies": match_companies(f'{art["title"]} {it.lead}',
                                             art["body_text"],
                                             cfg.get("companies", [])),
            })
            if aid:
                ok += 1
                if published:
                    stats["dates"].add(published[:10])
        stats["sources"][source["key"]] = {"listed": len(items), "inserted": ok}
        stats["inserted"] += ok

    _set("stocks", "refreshing")
    stats["stocks"] = stocks.refresh_all(cfg)
    stats["dates"] = sorted(stats["dates"])
    return stats


def full_run(target_date: str | None = None, per_source_limit: int | None = None,
             do_llm: bool = True) -> dict:
    cfg = config.load()
    rid = db.start_run("full", {"target_date": target_date, "limit": per_source_limit})
    result: dict = {}
    try:
        _set("scrape", "starting")
        result["collect"] = collect(cfg, target_date, per_source_limit)
        if do_llm:
            _set("llm", "processing")
            # 브리핑/기업 페이지는 기준일(전일~당일)만 대상. 보조 수집이 물어온
            # 옛 발행일 기사마다 브리핑을 생성하면 LLM 콜이 날짜 수만큼 폭증한다
            # (실제 발생: 발행일 46개 → 브리핑 46콜). 옛 기사는 트리아지/요약만 된다.
            ref = target_date or datetime.now(KST).strftime("%Y-%m-%d")
            cutoff = (datetime.strptime(ref, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
            dates = sorted({d for d in result["collect"]["dates"] if d >= cutoff} | {ref})
            result["llm"] = pipeline.process_all(cfg, dates)
        db.finish_run(rid, "ok", result)
        return result
    except Exception as e:
        log.exception("full_run failed")
        db.finish_run(rid, "error", {"error": str(e), "trace": traceback.format_exc()[-2000:]})
        raise


def start_background(target_date: str | None = None, per_source_limit: int | None = None,
                     do_llm: bool = True) -> bool:
    with _lock:
        if _state["running"]:
            return False
        _state["running"] = True
        _state["last_result"] = None

    def worker():
        try:
            res = full_run(target_date, per_source_limit, do_llm)
            with _lock:
                _state["last_result"] = {"ok": True, "collect": res.get("collect", {}).get("sources")}
        except Exception as e:
            with _lock:
                _state["last_result"] = {"ok": False, "error": str(e)}
        finally:
            with _lock:
                _state["running"] = False
                _state["phase"] = "idle"

    threading.Thread(target=worker, daemon=True).start()
    return True
