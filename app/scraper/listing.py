"""한경 섹션 목록 페이지 스크래퍼.

정찰 결과:
- 목록 아이템: .news-item > (h2|h3).news-tit a / p.lead / p.txt-date / figure.thumb img
- 페이지네이션: ?page=N (쿠키+리퍼러 없으면 403)
- 날짜 형식: '2026.07.07 15:21'
"""
import logging
import re
import time
from dataclasses import dataclass, field

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


@dataclass
class ListItem:
    url: str
    title: str
    lead: str = ""
    published_at: str = ""   # 'YYYY-MM-DD HH:MM'
    thumb: str = ""
    source_key: str = ""


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
    })
    # 첫 방문으로 쿠키 확보 (페이지네이션 403 회피)
    try:
        s.get("https://www.hankyung.com/", timeout=15)
    except requests.RequestException as e:
        log.warning("homepage warmup failed: %s", e)
    return s


def _parse_date(text: str) -> str:
    m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})(?:\s+(\d{2}:\d{2}))?", text or "")
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4) or '00:00'}"


def parse_list_page(html: str, source_key: str) -> list[ListItem]:
    soup = BeautifulSoup(html, "lxml")
    items: list[ListItem] = []
    seen_urls: set[str] = set()

    for node in soup.select(".news-item"):
        a = node.select_one(".news-tit a") or node.select_one("a[href*='/article/']")
        if not a or not a.get("href"):
            continue
        url = a["href"].split("?")[0]
        if not url.startswith("http"):
            url = f"https://www.hankyung.com{url}"
        if "/article/" not in url or url in seen_urls:
            continue
        seen_urls.add(url)
        lead = node.select_one(".lead")
        date = node.select_one(".txt-date") or node.select_one(".date")
        thumb = node.select_one(".thumb img") or node.select_one("img")
        title = a.get_text(strip=True)
        if not title:
            continue
        items.append(ListItem(
            url=url,
            title=title,
            lead=lead.get_text(strip=True) if lead else "",
            published_at=_parse_date(date.get_text(strip=True) if date else ""),
            thumb=(thumb.get("src") or "") if thumb else "",
            source_key=source_key,
        ))

    for a in soup.find_all("a", href=True):
        href = a["href"].split("?")[0]
        if "/article/" not in href:
            continue
        url = href if href.startswith("http") else f"https://www.hankyung.com{href}"
        if url in seen_urls:
            continue
        title = a.get_text(strip=True)
        if not title or len(title) < 4 or title in ("기사상세", "관련기사", "더보기"):
            continue
        seen_urls.add(url)

        parent = a.find_parent(["li", "div", "article"])
        lead_text = ""
        date_text = ""
        thumb_url = ""
        if parent:
            lead_el = parent.select_one(".lead, .txt-lead, p.txt")
            if lead_el:
                lead_text = lead_el.get_text(strip=True)
            date_el = parent.select_one(".txt-date, .date, span.time")
            if date_el:
                date_text = date_el.get_text(strip=True)
            img_el = parent.select_one("img")
            if img_el and img_el.get("src"):
                thumb_url = img_el["src"]

        items.append(ListItem(
            url=url,
            title=title,
            lead=lead_text,
            published_at=_parse_date(date_text),
            thumb=thumb_url,
            source_key=source_key,
        ))

    return items


def collect_source(session: requests.Session, source: dict, limit: int,
                   target_date: str | None = None, delay: float = 0.4,
                   max_pages: int = 40, skip_urls: set[str] | None = None) -> list[ListItem]:
    """소스(섹션) 하나에서 최대 limit개 수집.

    target_date(YYYY-MM-DD) 지정 시 해당 날짜 기사만. 목록은 최신순이므로
    페이지 전체가 target_date 이전이면 탐색 중단.
    """
    skip_urls = skip_urls or set()
    collected: dict[str, ListItem] = {}
    for list_url in source["list_urls"]:
        if len(collected) >= limit:
            break
        for page in range(1, max_pages + 1):
            if len(collected) >= limit:
                break
            url = list_url if page == 1 else f"{list_url}?page={page}"
            try:
                r = session.get(url, headers={"Referer": list_url}, timeout=20)
                if r.status_code != 200:
                    log.warning("%s -> HTTP %s, stop paging", url, r.status_code)
                    break
                items = parse_list_page(r.text, source["key"])
            except requests.RequestException as e:
                log.warning("%s fetch failed: %s", url, e)
                break
            if not items:
                break
            page_dates = [i.published_at[:10] for i in items if i.published_at]
            for it in items:
                if len(collected) >= limit:
                    break
                if it.url in collected or it.url in skip_urls:
                    continue
                if target_date and it.published_at[:10] != target_date:
                    continue
                collected[it.url] = it
            # 최신순 목록: 전부 target_date 미만이면 더 볼 필요 없음
            if target_date and page_dates and all(d < target_date for d in page_dates):
                break
            time.sleep(delay)
    return list(collected.values())
