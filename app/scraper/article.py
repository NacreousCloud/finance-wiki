"""기사 본문 스크래퍼 — #articletxt 본문, 이미지 로컬 다운로드, raw json 저장."""
import hashlib
import html as htmllib
import json
import logging
import re
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from ..config import RAW_DIR

log = logging.getLogger(__name__)

MAX_IMAGES = 8
IMG_HOST_RE = re.compile(r"^https?://(img|static|photo)[a-z.]*\.hankyung\.com/", re.I)


def _meta(soup: BeautifulSoup, *names: str) -> str:
    for n in names:
        tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
        if tag and tag.get("content"):
            return htmllib.unescape(tag["content"]).strip()
    return ""


def fetch_article(session: requests.Session, url: str, date_dir: str) -> dict | None:
    """기사 페이지 → {title, published_at, section, body_html, body_text, images, raw_path}"""
    try:
        r = session.get(url, headers={"Referer": "https://www.hankyung.com/"}, timeout=20)
        r.raise_for_status()
    except requests.RequestException as e:
        log.warning("article fetch failed %s: %s", url, e)
        return None

    soup = BeautifulSoup(r.text, "lxml")
    body = soup.select_one("#articletxt")
    if body is None:
        log.warning("no #articletxt: %s", url)
        return None

    for bad in body.select("script, style, ins, iframe, .ad-wrap, .article-ad, .ad_wrap"):
        bad.decompose()

    aid_slug = url.rstrip("/").rsplit("/", 1)[-1]
    img_dir = RAW_DIR / date_dir / "images" / aid_slug
    images = []
    for img in body.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        if not src.startswith("http"):
            src = "https:" + src if src.startswith("//") else src
        if not IMG_HOST_RE.match(src) or len(images) >= MAX_IMAGES:
            img.decompose()
            continue
        local = _download_image(session, src, img_dir)
        if local:
            rel = str(local.relative_to(RAW_DIR))
            img["src"] = f"/raw/{rel}"
            img["loading"] = "lazy"
            images.append({"orig": src, "local": rel})
        else:
            # 다운로드 실패 시 원본 핫링크 유지
            img["src"] = src
            images.append({"orig": src, "local": None})

    body_html = str(body)
    body_text = re.sub(r"\s+", " ", body.get_text(" ", strip=True))

    published = _meta(soup, "article:published_time", "article:published")
    published = published.replace("T", " ")[:16] if published else ""

    art = {
        "url": url,
        "title": _meta(soup, "og:title") or (soup.title.get_text(strip=True) if soup.title else url),
        "published_at": published,
        "section": _meta(soup, "article:section"),
        "body_html": body_html,
        "body_text": body_text,
        "images": images,
    }

    raw_dir = RAW_DIR / date_dir
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / f"{aid_slug}.json"
    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump(art, f, ensure_ascii=False, indent=1)
    art["raw_path"] = str(raw_path.relative_to(RAW_DIR.parent))
    return art


def _download_image(session: requests.Session, src: str, img_dir: Path) -> Path | None:
    try:
        r = session.get(src, timeout=15)
        r.raise_for_status()
        ext = src.rsplit(".", 1)[-1].split("?")[0].lower()
        if ext not in ("jpg", "jpeg", "png", "gif", "webp"):
            ext = "jpg"
        name = hashlib.md5(src.encode()).hexdigest()[:12] + "." + ext
        img_dir.mkdir(parents=True, exist_ok=True)
        p = img_dir / name
        p.write_bytes(r.content)
        return p
    except requests.RequestException as e:
        log.warning("image download failed %s: %s", src, e)
        return None


def load_raw(raw_path: str) -> dict | None:
    p = RAW_DIR.parent / raw_path
    if not p.exists():
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def match_companies(title_lead: str, body: str, companies_cfg: list[dict]) -> list[str]:
    """별칭 문자열 매칭 (0 토큰). LLM 트리아지 결과와 합집합으로 사용.

    본문에만 1회 등장하는 별칭은 무시 — 사진 크레딧("/구글 AI Gemini") 같은
    스치는 언급이 무관 기사를 관심기업에 오태그하는 것 방지.
    제목/리드 등장 또는 본문 2회 이상만 인정.
    """
    found = []
    for c in companies_cfg:
        for alias in c.get("aliases", [c["name"]]):
            if alias and (alias in title_lead or body.count(alias) >= 2):
                found.append(c["name"])
                break
    return found
