"""위키 엔진 — md CRUD, index.md/log.md 기계적 갱신, [[크로스링크]], 아카이빙.

llm-wiki 원문과 달리 index/log는 LLM이 아닌 코드가 생성한다 (토큰 절감).
"""
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import WIKI_DIR

KST = ZoneInfo("Asia/Seoul")
MAX_NEWS_ITEMS = 15  # 기업 페이지 '주요 뉴스' 최대 항목 수


def read_page(rel: str) -> str | None:
    p = _resolve(rel)
    return p.read_text(encoding="utf-8") if p and p.exists() else None


def write_page(rel: str, content: str, log_msg: str = "") -> None:
    p = _resolve(rel)
    if p is None:
        raise ValueError(f"invalid wiki path: {rel}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    append_log(log_msg or f"write {rel}")
    rebuild_index()


def _resolve(rel: str) -> Path | None:
    rel = rel.strip("/").replace("\\", "/")
    if ".." in rel:
        return None
    if not rel.endswith(".md"):
        rel += ".md"
    return WIKI_DIR / rel


def list_pages() -> list[dict]:
    out = []
    for p in sorted(WIKI_DIR.rglob("*.md")):
        rel = str(p.relative_to(WIKI_DIR))
        if rel in ("index.md", "log.md"):
            continue
        first = ""
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("#"):
                first = line.lstrip("# ").strip()
                break
        out.append({"path": rel[:-3], "title": first or rel[:-3],
                    "category": rel.split("/")[0] if "/" in rel else "root"})
    return out


def rebuild_index() -> None:
    pages = list_pages()
    lines = ["# 위키 인덱스", "",
             f"_기계 생성 — 최종 갱신 {datetime.now(KST).strftime('%Y-%m-%d %H:%M')}_", ""]
    by_cat: dict[str, list[dict]] = {}
    for pg in pages:
        by_cat.setdefault(pg["category"], []).append(pg)
    cat_names = {"daily": "일일 브리핑", "companies": "기업", "root": "기타"}
    for cat in sorted(by_cat):
        lines.append(f"## {cat_names.get(cat, cat)}")
        entries = by_cat[cat]
        if cat == "daily":
            entries = sorted(entries, key=lambda x: x["path"], reverse=True)
        for pg in entries:
            lines.append(f"- [[{pg['path']}]] — {pg['title']}")
        lines.append("")
    (WIKI_DIR / "index.md").write_text("\n".join(lines), encoding="utf-8")


def append_log(msg: str) -> None:
    p = WIKI_DIR / "log.md"
    if not p.exists():
        p.write_text("# 위키 로그 (append-only)\n\n", encoding="utf-8")
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"- {datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S')} — {msg}\n")


def render_crosslinks(md_text: str) -> str:
    """[[path]] / [[path|label]] → 마크다운 링크로 변환 (md 렌더 전 처리)."""
    def repl(m):
        target = m.group(1).strip()
        label = (m.group(2) or target.rsplit("/", 1)[-1]).strip()
        # 기업명으로만 쓴 경우 companies/ 경로 추정은 뷰 레이어에서 처리
        return f"[{label}](/wiki/{target})"
    return re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", repl, md_text)


def archive_company_overflow(slug: str) -> int:
    """기업 페이지 '주요 뉴스' 초과 항목을 기계적으로 아카이브 파일로 이동."""
    page = read_page(f"companies/{slug}")
    if not page:
        return 0
    lines = page.splitlines()
    out, moved, in_news = [], [], False
    count = 0
    for ln in lines:
        if ln.startswith("## "):
            in_news = ln.strip() == "## 주요 뉴스"
            count = 0
        if in_news and ln.lstrip().startswith("- "):
            count += 1
            if count > MAX_NEWS_ITEMS:
                moved.append(ln)
                continue
        out.append(ln)
    if moved:
        arch = _resolve(f"companies/{slug}-archive")
        header = "" if arch.exists() else f"# {slug} 뉴스 아카이브\n\n"
        with open(arch, "a", encoding="utf-8") as f:
            f.write(header + "\n".join(moved) + "\n")
        _resolve(f"companies/{slug}").write_text("\n".join(out), encoding="utf-8")
        append_log(f"archive {len(moved)} items from companies/{slug}")
    return len(moved)
