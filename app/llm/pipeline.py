"""LLM 파이프라인 — Stage A 트리아지 / Stage B 요약 / 일일 브리핑 / 기업 페이지.

토큰 전략:
- Stage A: 제목+리드 200자만, 소스당 배치 1콜
- Stage B: 기업 연관 or 중요도 상위 기사만 본문 3천자 컷
- 브리핑: Stage A 산출물(원라이너)만 재사용, 본문 재전송 없음
- 기업 페이지: 현재 페이지 + 신규 요약만
"""
import logging
import re

from .. import db
from ..config import SCHEMA_PATH
from ..scraper.article import load_raw
from ..wiki import engine as wiki
from .client import LLMClient, LLMError, extract_json

log = logging.getLogger(__name__)

TAGS = "금리, 환율, 증시, 채권, 부동산, 산업, 기업실적, 정책, 국제, 원자재, 에너지, 반도체, AI, 암호화폐, 고용, 물가, 소비, M&A"

TRIAGE_SYSTEM = """너는 한국 경제 뉴스 트리아지 엔진이다. 기사 목록(id, 제목, 리드)을 받아 JSON으로만 응답한다.

각 기사에 대해:
- tags: 다음 중 1~3개 — {tags}
- importance: 1~5 (5=시장 전체에 영향을 주는 중대 뉴스, 3=업계/종목 단위 유의미, 1=단신/홍보성)
- companies: 아래 관심 기업과 직접 관련된 경우만 기업명 배열 (관련 없으면 빈 배열)
- one_liner: 기사 핵심 한 문장 (한국어, 40자 내외)

관심 기업 및 별칭:
{companies}

출력 형식 (JSON 배열만, 다른 텍스트 금지):
[{{"id": 1, "tags": ["증시"], "importance": 3, "companies": [], "one_liner": "..."}}]"""

SUMMARY_SYSTEM = """너는 경제 뉴스 요약 엔진이다. 기사들(id, 제목, 본문)을 받아 JSON으로만 응답한다.

각 기사에 대해:
- summary: 핵심 내용 2~3문장 요약 (수치·고유명사 정확히 보존)
- sentiments: 기사에 언급된 관심 기업별 호재/악재/중립 판정. 대상: {company_names}. 언급 없으면 빈 객체.

출력 형식 (JSON 배열만):
[{{"id": 1, "summary": "...", "sentiments": {{"삼성전자": "호재"}}}}]"""


def _clean_md(md: str) -> str:
    """코드펜스 제거 + 첫 `# ` 제목 이전의 LLM 메타 코멘트 제거.

    모델이 '마크다운만 출력' 규칙을 어기고 판단 근거를 서두에 붙이는
    경우가 있어(기업 페이지에서 실제 발생) 코드로 방어한다.
    """
    md = md.strip()
    md = md.removeprefix("```markdown").removeprefix("```").removesuffix("```").strip()
    m = re.search(r"^# \S", md, flags=re.M)
    if m and m.start() > 0:
        md = md[m.start():]
    return md.strip()


def _schema_excerpt(section: str) -> str:
    """SCHEMA.md에서 해당 페이지 유형 규칙 부분만 추출해 프롬프트에 주입."""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    marker = f"### {section}"
    i = text.find(marker)
    if i == -1:
        return text
    j = text.find("\n### ", i + 1)
    common_start = text.find("## 작성 공통 규칙")
    common = text[common_start:text.find("## 페이지 유형")] if common_start != -1 else ""
    return common + "\n" + (text[i:j] if j != -1 else text[i:])


def _company_block(cfg: dict) -> str:
    return "\n".join(f"- {c['name']} (별칭: {', '.join(c.get('aliases', []))})"
                     for c in cfg.get("companies", []))


# ---------- Stage A: 트리아지 ----------

def triage(cfg: dict, client: LLMClient) -> dict:
    llm_cfg = cfg["llm"]
    batch_size = llm_cfg.get("triage_batch", 50)
    lead_chars = llm_cfg.get("max_lead_chars", 200)
    system = TRIAGE_SYSTEM.format(tags=TAGS, companies=_company_block(cfg))
    stats = {"processed": 0, "failed": 0}

    pending = db.list_articles(status="scraped", limit=1000)
    for i in range(0, len(pending), batch_size):
        batch = pending[i:i + batch_size]
        lines = [f'{a["id"]}\t{a["title"]}\t{(a["lead"] or "")[:lead_chars]}' for a in batch]
        prompt = "기사 목록 (id\\t제목\\t리드):\n" + "\n".join(lines)
        try:
            result = extract_json(client.complete(
                "triage", system, prompt, max_tokens=max(2000, len(batch) * 120)))
        except LLMError as e:
            log.error("triage batch failed: %s", e)
            stats["failed"] += len(batch)
            continue  # status 유지 → 다음 런에서 재처리
        by_id = {a["id"]: a for a in batch}
        for item in result:
            a = by_id.get(item.get("id"))
            if not a:
                continue
            merged_companies = sorted(set(a["companies"]) | set(item.get("companies", [])))
            db.update_article(
                a["id"], tags=item.get("tags", []),
                importance=int(item.get("importance", 1) or 1),
                companies=merged_companies,
                one_liner=item.get("one_liner", ""), status="triaged")
            stats["processed"] += 1
    return stats


# ---------- Stage B: 선별 요약 ----------

def summarize(cfg: dict, client: LLMClient) -> dict:
    llm_cfg = cfg["llm"]
    batch_size = llm_cfg.get("summary_batch", 8)
    body_chars = llm_cfg.get("max_body_chars", 3000)
    threshold = llm_cfg.get("importance_threshold", 4)
    names = ", ".join(c["name"] for c in cfg.get("companies", []))
    system = SUMMARY_SYSTEM.format(company_names=names)
    stats = {"processed": 0, "failed": 0, "skipped": 0}

    triaged = db.list_articles(status="triaged", limit=1000)
    targets = [a for a in triaged if a["companies"] or a["importance"] >= threshold]
    stats["skipped"] = len(triaged) - len(targets)

    for i in range(0, len(targets), batch_size):
        batch = targets[i:i + batch_size]
        parts = []
        for a in batch:
            raw = load_raw(a["raw_path"]) if a["raw_path"] else None
            body = (raw or {}).get("body_text", "")[:body_chars] or a["lead"]
            parts.append(f'### {a["id"]}\n제목: {a["title"]}\n본문: {body}')
        try:
            result = extract_json(client.complete(
                "summary", system, "\n\n".join(parts), max_tokens=max(1500, len(batch) * 250)))
        except LLMError as e:
            log.error("summary batch failed: %s", e)
            stats["failed"] += len(batch)
            continue
        by_id = {a["id"]: a for a in batch}
        for item in result:
            a = by_id.get(item.get("id"))
            if not a:
                continue
            db.update_article(a["id"], summary=item.get("summary", ""),
                              sentiments=item.get("sentiments", {}), status="summarized")
            stats["processed"] += 1
    return stats


# ---------- 일일 브리핑 ----------

def daily_briefing(cfg: dict, client: LLMClient, date: str) -> bool:
    arts = [a for a in db.list_articles(date=date, limit=500)
            if a["status"] in ("triaged", "summarized")]
    if not arts:
        return False
    source_names = {s["key"]: s["name"] for s in cfg["sources"]}
    by_source: dict[str, list] = {}
    for a in sorted(arts, key=lambda x: -x["importance"]):
        by_source.setdefault(a["source_key"], []).append(a)

    lines = []
    for key, items in by_source.items():
        lines.append(f"[{source_names.get(key, key)}]")
        for a in items[:40]:  # 소스당 상위 40개
            comp = f' 관련기업:{",".join(a["companies"])}' if a["companies"] else ""
            lines.append(f'- id={a["id"]} (중요도{a["importance"]}, {",".join(a["tags"])})'
                         f' {a["title"]} — {a["one_liner"]}{comp}')
    comp_lines = [f'- id={a["id"]} [{",".join(a["companies"])}] {a["summary"]}'
                  for a in arts if a["companies"] and a["summary"]]

    system = ("너는 llm-wiki의 일일 브리핑 작성자다. 아래 스키마 규칙을 정확히 따라 "
              "마크다운 문서만 출력한다 (코드펜스 금지).\n\n" + _schema_excerpt("일일 브리핑"))
    prompt = (f"날짜: {date}\n\n분류된 기사 목록:\n" + "\n".join(lines)
              + ("\n\n관심 기업 관련 요약:\n" + "\n".join(comp_lines) if comp_lines else ""))
    try:
        md = client.complete("briefing", system, prompt, max_tokens=3000).strip()
    except LLMError as e:
        log.error("briefing failed: %s", e)
        return False
    md = _clean_md(md)
    wiki.write_page(f"daily/{date}", md, f"daily briefing {date} ({len(arts)} articles)")
    return True


# ---------- 기업 페이지 ----------

def update_company_pages(cfg: dict, client: LLMClient, date: str) -> dict:
    stats = {"updated": [], "failed": []}
    schema = _schema_excerpt("기업 페이지")
    for comp in cfg.get("companies", []):
        arts = [a for a in db.list_articles(date=date, company=comp["name"], limit=100)
                if a["summary"]]
        if not arts:
            continue
        current = wiki.read_page(f'companies/{comp["slug"]}') or "(신규 페이지 — 아직 없음)"
        items = "\n".join(
            f'- 날짜:{(a["published_at"] or date)[:10]} id:{a["id"]} 판정:{a["sentiments"].get(comp["name"], "중립")}\n'
            f'  제목: {a["title"]}\n  요약: {a["summary"]}'
            for a in arts)
        system = ("너는 llm-wiki의 기업 페이지 관리자다. 아래 스키마 규칙을 정확히 따라 "
                  "갱신된 페이지 전체를 마크다운으로만 출력한다 (코드펜스 금지).\n"
                  "필수: 다음 섹션 헤더를 정확히 이 순서·이 표기로 모두 포함하라 — "
                  "`## 개요`, `## 현재 상황`, `### 호재`, `### 악재`, `### 중립/참고`, "
                  "`## 주요 뉴스`, `## 전망`. 해당 항목이 없으면 섹션 아래 '- (해당 없음)' 한 줄을 쓴다. "
                  "임의로 섹션을 추가·개명·생략하지 마라. "
                  "출력 첫 줄은 반드시 `# <기업명>` 제목이다. 페이지 앞뒤에 설명·판단 근거·"
                  "코멘트를 붙이지 마라. 기업과 무관한 기사는 조용히 무시하고 페이지에 "
                  "언급하지 마라.\n\n" + schema)
        prompt = (f"기업: {comp['name']} (티커 {comp['ticker']}, 최종 갱신일 {date})\n\n"
                  f"현재 페이지:\n<<<\n{current}\n>>>\n\n신규 기사 요약:\n{items}\n\n"
                  "현재 페이지에 신규 항목을 통합해 전체 페이지를 다시 출력하라. "
                  "기존 항목은 유지하고 중복은 병합하라.")
        try:
            md = _clean_md(client.complete("company", system, prompt, max_tokens=4000))
            wiki.write_page(f'companies/{comp["slug"]}', md,
                            f'company page update {comp["name"]} (+{len(arts)})')
            wiki.archive_company_overflow(comp["slug"])
            stats["updated"].append(comp["name"])
        except LLMError as e:
            log.error("company page failed %s: %s", comp["name"], e)
            stats["failed"].append(comp["name"])
    return stats


# ---------- 오케스트레이션 ----------

def process_all(cfg: dict, dates: list[str]) -> dict:
    """수집 이후 LLM 처리 전체 실행. dates: 브리핑/기업 페이지 대상 날짜들."""
    client = LLMClient(cfg)
    out = {"mode": client.mode}
    out["triage"] = triage(cfg, client)
    out["summary"] = summarize(cfg, client)
    out["briefing"] = {d: daily_briefing(cfg, client, d) for d in dates}
    out["companies"] = {d: update_company_pages(cfg, client, d) for d in dates}
    return out
