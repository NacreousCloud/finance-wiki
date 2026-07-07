# finance-wiki

경제 뉴스를 매일 스크랩하여 [llm-wiki 패턴](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)으로
정리·분류하는 로컬 웹 서비스. 뉴스 뷰어, 관심기업 분석(호재/악재/전망), 주가 차트, 대시보드 제공.

## 실행

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8400
# → http://127.0.0.1:8400
```

LLM 처리: `ANTHROPIC_API_KEY` 있으면 anthropic SDK, 없으면 `claude` CLI(-p 헤드리스)를 사용.
모델은 sonnet 고정 (`config.yaml`의 `llm` 섹션).

## 구조 (llm-wiki 3계층)

| 계층 | 위치 | 설명 |
|------|------|------|
| Raw Sources | `data/raw/YYYY-MM-DD/` | 기사 원문 json + 이미지. 불변 |
| Wiki | `data/wiki/` | LLM 생성 md — `daily/`(일일 브리핑), `companies/`(기업 페이지) |
| Schema | `SCHEMA.md` | LLM 필링 규칙, 프롬프트에 주입 |

`index.md`/`log.md`는 llm-wiki 원문과 달리 코드가 기계적으로 갱신 (토큰 절감).

## 파이프라인

```
스케줄러(일 N회) → 목록 스크랩(섹션당 N개) → 본문/이미지 저장(Raw)
  → Stage A 트리아지: 제목+리드만 50개 배치 → 태그/중요도/기업연관/원라이너
  → Stage B 요약: 기업연관·중요 기사만 본문 3천자 → 요약/호악재 판정
  → 일일 브리핑(daily/) + 기업 페이지(companies/) 갱신
  → 주가 갱신(yfinance)
```

토큰 최소화: 파싱은 전부 bs4(0 토큰), LLM은 트리아지/선별 요약/위키 생성만.
전체 사용량은 대시보드에서 확인.

## 설정

`config.yaml` — 수집 소스 URL, 관심기업(티커/별칭), 실행 횟수/시각, LLM 배치 크기.
대부분 대시보드에서 편집 가능.

## 페이지

- `/` 대시보드 — 수집 현황, 수동 수집, 스케줄/소스/기업 관리, 토큰 사용량
- `/news` 뉴스 뷰어 — 필터(날짜/섹션/기업/태그/검색), 본문+이미지
- `/wiki` 위키 — 인덱스/브리핑/기업 페이지, [[크로스링크]]
- `/companies/{slug}` 기업 — 위키 페이지 + 관련 기사 + 주가 차트
- `/charts` 차트 — 관심기업 캔들 + 지수 비교(코스피/코스닥/나스닥/S&P500)
