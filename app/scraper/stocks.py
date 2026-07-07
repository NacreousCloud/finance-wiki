"""주가/지수 데이터 — yfinance.

한경 markets API(v2)는 토큰 인가가 필요해 사용 불가(정찰 결과 403).
설계상 '한경 우선 + yfinance 폴백'이었으나 yfinance 단독으로 확정. 보고 대상.
"""
import json
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from ..config import STOCKS_DIR

log = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")


def _safe_name(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", ticker)


def fetch_history(ticker: str, name: str, period: str = "1y") -> dict | None:
    """일봉 OHLCV 수집 → data/stocks/<ticker>.json 캐시."""
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        df = t.history(period=period, interval="1d", auto_adjust=False)
        if df is None or df.empty:
            log.warning("yfinance empty for %s", ticker)
            return None
        rows = []
        for idx, r in df.iterrows():
            o, h, l, c = (float(r["Open"]), float(r["High"]),
                          float(r["Low"]), float(r["Close"]))
            if any(v != v for v in (o, h, l, c)):  # NaN 행 스킵 (JSON 비호환)
                continue
            rows.append([
                idx.strftime("%Y-%m-%d"),
                round(o, 4), round(h, 4), round(l, 4), round(c, 4),
                int(r["Volume"]) if r["Volume"] == r["Volume"] else 0,
            ])
        data = {
            "ticker": ticker, "name": name,
            "updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
            "ohlcv": rows,
        }
        with open(STOCKS_DIR / f"{_safe_name(ticker)}.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return data
    except Exception as e:  # yfinance는 다양한 예외를 던짐
        log.warning("yfinance failed for %s: %s", ticker, e)
        return None


def load_cached(ticker: str) -> dict | None:
    p = STOCKS_DIR / f"{_safe_name(ticker)}.json"
    if not p.exists():
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def refresh_all(cfg: dict) -> dict:
    """관심기업 + 지수 전체 갱신. 실패 항목은 기록 후 계속."""
    results = {"ok": [], "failed": []}
    targets = [(c["ticker"], c["name"]) for c in cfg.get("companies", [])]
    targets += [(i["ticker"], i["name"]) for i in cfg.get("indices", [])]
    for ticker, name in targets:
        (results["ok"] if fetch_history(ticker, name) else results["failed"]).append(ticker)
    return results
