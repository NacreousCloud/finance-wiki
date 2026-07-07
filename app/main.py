"""finance-wiki FastAPI 앱."""
import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import markdown as md_lib
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, db, jobs, scheduler
from .scraper import stocks
from .wiki import engine as wiki

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
KST = ZoneInfo("Asia/Seoul")

app = FastAPI(title="finance-wiki")
templates = Jinja2Templates(directory=str(config.ROOT / "app" / "templates"))
app.mount("/static", StaticFiles(directory=str(config.ROOT / "app" / "static")), name="static")


@app.on_event("startup")
def startup():
    config.ensure_dirs()
    db.init_db()
    app.mount("/raw", StaticFiles(directory=str(config.RAW_DIR)), name="raw")
    scheduler.apply_schedule(config.load())


def render_md(text: str, cfg: dict) -> str:
    # 기업명 크로스링크 → 슬러그 경로로 치환
    for c in cfg.get("companies", []):
        text = text.replace(f'[[{c["name"]}]]', f'[[companies/{c["slug"]}|{c["name"]}]]')
    text = wiki.render_crosslinks(text)
    return md_lib.markdown(text, extensions=["tables", "fenced_code", "nl2br"])


# ---------- 대시보드 ----------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    cfg = config.load()
    comp_cards = []
    for c in cfg.get("companies", []):
        arts = db.list_articles(company=c["name"], limit=100)
        pos = sum(1 for a in arts if a["sentiments"].get(c["name"]) == "호재")
        neg = sum(1 for a in arts if a["sentiments"].get(c["name"]) == "악재")
        quote = stocks.load_cached(c["ticker"])
        last = quote["ohlcv"][-1] if quote and quote["ohlcv"] else None
        prev = quote["ohlcv"][-2] if quote and len(quote["ohlcv"]) > 1 else None
        change = round((last[4] - prev[4]) / prev[4] * 100, 2) if last and prev and prev[4] else None
        comp_cards.append({"cfg": c, "n_articles": len(arts), "pos": pos, "neg": neg,
                           "price": last[4] if last else None, "change": change,
                           "has_wiki": wiki.read_page(f'companies/{c["slug"]}') is not None})
    briefings = sorted(
        [p["path"] for p in wiki.list_pages() if p["category"] == "daily"], reverse=True)[:7]
    return templates.TemplateResponse("dashboard.html", {
        "request": request, "cfg": cfg, "counts": db.counts(),
        "runs": db.recent_runs(8), "usage": db.usage_summary(),
        "state": jobs.get_state(), "next_runs": scheduler.next_runs(),
        "companies": comp_cards, "briefings": briefings,
        "yesterday": (datetime.now(KST) - timedelta(days=1)).strftime("%Y-%m-%d"),
        "active": "dashboard",
    })


@app.post("/api/run")
def api_run(target_date: str = Form(default=""), per_source_limit: int = Form(default=0),
            do_llm: bool = Form(default=True)):
    started = jobs.start_background(target_date or None, per_source_limit or None, do_llm)
    if not started:
        return JSONResponse({"ok": False, "error": "already running"}, status_code=409)
    return {"ok": True}


@app.get("/api/run/state")
def api_run_state():
    return jobs.get_state()


@app.post("/config/schedule")
def update_schedule(runs_per_day: int = Form(...), run_hours: str = Form(...),
                    per_source_limit: int = Form(...)):
    cfg = config.load()
    hours = [int(h.strip()) for h in run_hours.split(",") if h.strip().isdigit()]
    if not hours:
        raise HTTPException(400, "run_hours empty")
    cfg["scraping"]["runs_per_day"] = max(1, min(runs_per_day, len(hours)))
    cfg["scraping"]["run_hours"] = hours
    cfg["scraping"]["per_source_limit"] = max(1, per_source_limit)
    config.save(cfg)
    scheduler.apply_schedule(cfg)
    return RedirectResponse("/", status_code=303)


@app.post("/config/sources")
def update_sources(source_key: str = Form(...), list_urls: str = Form(...)):
    cfg = config.load()
    for s in cfg["sources"]:
        if s["key"] == source_key:
            s["list_urls"] = [u.strip() for u in list_urls.splitlines() if u.strip()]
    config.save(cfg)
    return RedirectResponse("/", status_code=303)


@app.post("/config/companies")
def add_company(name: str = Form(...), slug: str = Form(...), ticker: str = Form(...),
                aliases: str = Form(default="")):
    cfg = config.load()
    if any(c["slug"] == slug for c in cfg.get("companies", [])):
        raise HTTPException(400, "slug exists")
    cfg.setdefault("companies", []).append({
        "name": name.strip(), "slug": slug.strip(), "ticker": ticker.strip(),
        "aliases": [a.strip() for a in aliases.split(",") if a.strip()] or [name.strip()],
        "links": []})
    config.save(cfg)
    return RedirectResponse("/", status_code=303)


@app.post("/config/companies/{slug}/delete")
def delete_company(slug: str):
    cfg = config.load()
    cfg["companies"] = [c for c in cfg.get("companies", []) if c["slug"] != slug]
    config.save(cfg)
    return RedirectResponse("/", status_code=303)


# ---------- 뉴스 뷰어 ----------

@app.get("/news", response_class=HTMLResponse)
def news_list(request: Request, date: str = "", source: str = "", company: str = "",
              q: str = "", tag: str = ""):
    cfg = config.load()
    arts = db.list_articles(date=date or None, source=source or None,
                            company=company or None, q=q or None, limit=300)
    if tag:
        arts = [a for a in arts if tag in a["tags"]]
    return templates.TemplateResponse("news_list.html", {
        "request": request, "cfg": cfg, "articles": arts,
        "dates": db.dates_with_articles()[:14],
        "filters": {"date": date, "source": source, "company": company, "q": q, "tag": tag},
        "active": "news",
    })


@app.get("/news/{aid}", response_class=HTMLResponse)
def news_detail(request: Request, aid: int):
    from .scraper.article import load_raw
    cfg = config.load()
    a = db.get_article(aid)
    if not a:
        raise HTTPException(404)
    raw = load_raw(a["raw_path"]) if a["raw_path"] else None
    return templates.TemplateResponse("news_detail.html", {
        "request": request, "cfg": cfg, "a": a,
        "body_html": (raw or {}).get("body_html", "<p>(본문 없음)</p>"),
        "active": "news",
    })


# ---------- 위키 ----------

@app.get("/wiki", response_class=HTMLResponse)
@app.get("/wiki/{path:path}", response_class=HTMLResponse)
def wiki_view(request: Request, path: str = "index"):
    cfg = config.load()
    content = wiki.read_page(path or "index")
    if content is None and (path or "index") == "index":
        wiki.rebuild_index()
        content = wiki.read_page("index") or "# 위키 인덱스\n\n(아직 페이지 없음)"
    if content is None:
        raise HTTPException(404, f"위키 페이지 없음: {path}")
    return templates.TemplateResponse("wiki.html", {
        "request": request, "cfg": cfg, "path": path,
        "html": render_md(content, cfg), "pages": wiki.list_pages(),
        "active": "wiki",
    })


# ---------- 기업 ----------

@app.get("/companies/{slug}", response_class=HTMLResponse)
def company_view(request: Request, slug: str):
    cfg = config.load()
    comp = config.get_company(cfg, slug)
    if not comp:
        raise HTTPException(404)
    content = wiki.read_page(f"companies/{slug}")
    arts = db.list_articles(company=comp["name"], limit=50)
    return templates.TemplateResponse("company.html", {
        "request": request, "cfg": cfg, "comp": comp,
        "html": render_md(content, cfg) if content else None,
        "articles": arts, "active": "companies",
    })


# ---------- 차트 ----------

@app.get("/charts", response_class=HTMLResponse)
def charts(request: Request):
    cfg = config.load()
    series = [{"ticker": c["ticker"], "name": c["name"], "kind": "company"}
              for c in cfg.get("companies", [])]
    series += [{"ticker": i["ticker"], "name": i["name"], "kind": "index"}
               for i in cfg.get("indices", [])]
    return templates.TemplateResponse("charts.html", {
        "request": request, "cfg": cfg, "series": series, "active": "charts",
    })


@app.get("/api/stocks/{ticker:path}")
def api_stock(ticker: str):
    data = stocks.load_cached(ticker)
    if not data:
        raise HTTPException(404, "no cached data — refresh first")
    return data


@app.post("/api/stocks/refresh")
def api_stocks_refresh():
    return stocks.refresh_all(config.load())
