# finance-wiki 설계 문서

날짜: 2026-07-08 · 상태: 사용자 승인 완료

## 목적

경제 뉴스를 매일 스크랩하여 karpathy의 llm-wiki 패턴(Raw Sources / Wiki / Schema 3계층)으로
정리·분류하고, 뷰어·관심기업 분석·주가 차트·대시보드를 제공하는 로컬 웹 서비스.

## 확정 요구사항 (사용자 질의응답 반영)

| 항목 | 결정 |
|------|------|
| 기술 스택 | Python 단일 (FastAPI + Jinja2 + ECharts) |
| LLM 호출 | 어댑터: `ANTHROPIC_API_KEY` 있으면 anthropic SDK, 없으면 `claude -p` CLI. 모델 sonnet 고정 |
| 주가 데이터 | 한경 내부 API 우선, 실패 시 yfinance 폴백 |
| 스케줄러 | 앱 내장 APScheduler. 일 N회(설정 가능), 대시보드에서 변경 |
| 테스트 수집 | 2026-07-07자 기사, economy/koreamarket/globalmarket 섹션당 50개 = 총 150개 |
| 관심기업 테스트 | 삼성전자(005930), 알파벳 A(GOOGL) |

## 아키텍처

```
finance-wiki/
├── app/
│   ├── main.py            # FastAPI 서버 + 라우트
│   ├── scheduler.py       # APScheduler — 일 N회 수집
│   ├── config.py          # config.yaml 로드/저장
│   ├── db.py              # SQLite (기사 메타, 실행 이력)
│   ├── scraper/
│   │   ├── listing.py     # 섹션 목록 → 기사 URL (페이지네이션, 날짜 필터)
│   │   ├── article.py     # 본문/이미지/날짜 추출, 이미지 로컬 저장
│   │   └── stocks.py      # 한경 API → yfinance 폴백
│   ├── llm/
│   │   ├── client.py      # SDK/CLI 어댑터, 토큰 사용량 로깅
│   │   └── pipeline.py    # Stage A/B, 브리핑, 기업 페이지 갱신
│   ├── wiki/engine.py     # md CRUD, index/log 기계 갱신, [[링크]]
│   ├── templates/ static/
├── data/
│   ├── raw/YYYY-MM-DD/    # Raw Sources: 기사 json + images/ (불변)
│   ├── wiki/              # Wiki: index.md, log.md, daily/, companies/
│   ├── stocks/            # 주가 json 캐시
│   └── db.sqlite
├── config.yaml            # 소스/관심기업/스케줄/LLM 설정
└── SCHEMA.md              # llm-wiki Schema 계층: LLM 필링 규칙
```

## llm-wiki 패턴 적용

- **Raw Sources**: 스크랩 기사 원문 json — LLM은 읽기만, 수정 불가
- **Wiki**: LLM 생성 md — `daily/YYYY-MM-DD.md`(일일 브리핑), `companies/<이름>.md`(호재/악재/주요뉴스/전망)
- **Schema**: `SCHEMA.md` — 파일 규칙·섹션 구조·작성 지침, 모든 LLM 프롬프트에 주입
- **index.md / log.md**: 기계적(비-LLM) 갱신 — 원문 패턴에서 LLM 생성이던 것을 코드 생성으로 변경 (토큰 절감)
- **Ingest**: 스크랩→트리아지→선별 요약→위키 통합. **Query/Lint**: 1차 범위 제외 (뷰어가 조회 대체)

## 토큰 최소화 전략 (핵심 요구)

1. 파싱(제목/본문/이미지/날짜) = bs4, LLM 무관여
2. **Stage A 트리아지**: 기사 50개 배치 × 제목+리드200자 → 태그/중요도/기업연관 (섹션당 1콜)
3. **Stage B 요약**: 연관·중요 기사만(~15%), 본문 3,000자 컷, 10개 배치
4. 일일 브리핑: Stage A 산출물만 입력 (본문 재전송 없음)
5. 기업 페이지: 현재 페이지 + 신규 요약만 전송. 과거 항목 기계적 아카이빙
6. index/log/주가/뷰어: LLM 미사용
7. URL·제목 중복 제거 후 LLM 진입. SDK 경로에서 prompt caching

예상 소비: 150기사 풀 런 기준 입력 ~70k / 출력 ~15k 토큰.

## UI (5페이지)

1. `/` 대시보드 — 수집 현황, 스케줄 설정(횟수/소스/기업 편집), 기업 카드, 수동 수집 버튼, 최근 로그
2. `/news` 뷰어 — 날짜/섹션/태그 필터 + `/news/{id}` 본문(로컬 이미지, 원문 링크)
3. `/wiki` — index 탐색, md 렌더, [[크로스링크]]
4. `/companies/{slug}` — 위키 페이지 + 관련 기사 + 주가 차트
5. `/charts` — 관심기업 + 코스피/코스닥/나스닥/S&P500 (ECharts)

## 에러 처리

- 기사 단위 실패: 로그 후 스킵, 수집 계속
- LLM 실패: 1회 재시도 → pending 큐(다음 런에서 재처리)
- 주가 한경 API 실패: yfinance 자동 폴백
- 개발 지장 수준 장애: 해당 기능 중단, 잔여 작업 마무리 후 보고 (사용자 지시)

## 구현 노트 (2026-07-08 완료 후 기록)

- 한경 markets API는 전 엔드포인트 토큰 인가(403) → 주가 데이터 **yfinance 단독** 확정
- 목록 수집 실 URL: `all-news-economy` / `koreamarket/news/all-news` / globalmarket 하위 8개 뉴스 페이지 (`?page=N`, 쿠키+리퍼러 필수)
- CLI 모드(claude -p)는 콜당 ~45k 입력 토큰 오버헤드 (CLI 자체 시스템 프롬프트, 대부분 캐시) — 토큰 최소화 관점에서 SDK(ANTHROPIC_API_KEY) 모드 권장

## 자체 판단 사항 (보고 대상)

- 기사 이미지 로컬 다운로드 (핫링크 referer 차단 리스크 회피)
- 관심기업 뉴스 = 메인 수집분 태깅 필터 + 한경 종목 페이지 관련뉴스 보조 수집
- index/log를 LLM 생성→코드 생성으로 변경 (llm-wiki 원문 구조 수정)
- Query/Lint 연산은 1차 범위 제외
