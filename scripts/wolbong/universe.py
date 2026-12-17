"""
유니버스(Universe) 모듈  - 사양서 2.1
------------------------------------
대상: 코스피200 + 코스닥150 (잡주 배제, 우량주 한정)

구성종목 조회 경로를 4가지로 이중화한다.
  1) krx       : pykrx 지수 구성종목 API. 가장 정확하고 과거 시점 조회도 가능하지만
                 최신 pykrx는 KRX 인증(KRX_ID/KRX_PW 환경변수)이 필요하다.
  2) naver     : 네이버 지수 구성종목 JSON API (코스피200만, 현재 시점만).
  3) csv       : data/universe/kospi200.csv, kosdaq150.csv 를 직접 관리(권장 백업).
                 형식: code,name  (헤더 필수, code 는 6자리 문자열)
  4) marketcap : 네이버 시가총액 상위 N개로 만드는 '대체(proxy) 유니버스'.
                 실제 지수 구성종목과 100% 같지는 않으나 우량주 필터 목적은 충족.

source="auto" 이면 1 -> 2/3 -> 4 -> 직전 스냅샷(cache/universe) 순으로 자동 폴백한다.
"""

from __future__ import annotations

import os
import time
from typing import Dict, List, Optional

import pandas as pd
import requests

# 지수 코드
KRX_INDEX_CODE: Dict[str, str] = {"KOSPI200": "1028", "KOSDAQ150": "2203"}
# 네이버 시가총액 페이지 sosok 코드 / 대체 유니버스 크기
_NAVER_SOSOK: Dict[str, int] = {"KOSPI200": 0, "KOSDAQ150": 1}
_PROXY_SIZE: Dict[str, int] = {"KOSPI200": 200, "KOSDAQ150": 150}

_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            "Referer": "https://stock.naver.com/"}
# life-bot: 직접 관리 목록은 쓰지 않는다(있으면 코스닥150 시총 근사보다 앞서 잡혀 낡은 목록이 굳는다).
# 직전 스냅샷(최후 수단)은 레포의 data/wolbong/universe 에 둔다.
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CSV_DIR = os.path.join(_REPO, "data", "wolbong", "universe-manual")
_CACHE_DIR = os.path.join(_REPO, "data", "wolbong", "universe")


# --------------------------------------------------------------------------
# 개별 provider
# --------------------------------------------------------------------------
def _from_krx(market: str, date: Optional[str]) -> List[str]:
    """pykrx 지수 구성종목 (KRX 인증 필요)."""
    from pykrx import stock

    code = KRX_INDEX_CODE[market]
    ymd = (date or pd.Timestamp.today().strftime("%Y-%m-%d")).replace("-", "")
    tickers = stock.get_index_portfolio_deposit_file(code, ymd)
    tickers = list(tickers) if tickers is not None else []
    if len(tickers) == 0:
        raise RuntimeError("KRX 지수 구성종목 응답이 비어 있음(KRX_ID/KRX_PW 미설정 가능)")
    return tickers


def _naver_json(url: str) -> object:
    resp = requests.get(url, headers=_HEADERS, timeout=15)
    resp.raise_for_status()
    return resp.json()


def _from_naver_index(market: str) -> "pd.DataFrame":
    """네이버 지수 구성종목 JSON API(코스피200만 제공).

    2026-09-11 네이버 금융 구 HTML(entryJongmok.naver)이 SPA 로 바뀌며 410 을 준다.
    """
    if market != "KOSPI200":
        raise RuntimeError(f"네이버 지수 구성종목 API는 {market} 를 제공하지 않음")
    rows: List[tuple] = []
    for page in range(1, 11):                       # 페이지당 50종목
        data = _naver_json("https://m.stock.naver.com/api/index/KPI200/enrollStocks"
                           f"?page={page}&pageSize=50")
        if not data:
            break
        rows.extend((d["itemCode"], d["stockName"]) for d in data)
        time.sleep(0.2)
    df = pd.DataFrame(rows, columns=["ticker", "name"]).drop_duplicates(subset="ticker")
    if len(df) < 150:
        raise RuntimeError(f"네이버 구성종목 수집 실패(수집 {len(df)}종목)")
    return df.reset_index(drop=True)


def _from_marketcap(market: str) -> "pd.DataFrame":
    """네이버 시가총액 상위 N개(대체 유니버스). ETF/ETN 은 제외."""
    category = "KOSPI" if _NAVER_SOSOK[market] == 0 else "KOSDAQ"
    size = _PROXY_SIZE[market]
    rows: List[tuple] = []
    for page in range(1, size // 100 + 3):          # pageSize 상한 100
        data = _naver_json(f"https://m.stock.naver.com/api/stocks/marketValue/{category}"
                           f"?page={page}&pageSize=100")
        stocks = data.get("stocks") or []
        if not stocks:
            break
        rows.extend((d["itemCode"], d["stockName"]) for d in stocks
                    if d.get("stockEndType") == "stock")
        if len(rows) >= size:
            break
        time.sleep(0.2)
    df = pd.DataFrame(rows, columns=["ticker", "name"]).drop_duplicates(subset="ticker")
    if len(df) < size * 0.8:
        raise RuntimeError(f"시가총액 상위 수집 실패(수집 {len(df)}종목)")
    return df.head(size).reset_index(drop=True)


def _read_universe_csv(path: str) -> "pd.DataFrame":
    if not os.path.exists(path):
        raise FileNotFoundError(f"유니버스 CSV 없음: {path}")
    df = pd.read_csv(path, dtype={"code": str, "ticker": str})
    col = "code" if "code" in df.columns else "ticker"
    out = pd.DataFrame({"ticker": df[col].astype(str).str.zfill(6)})
    out["name"] = df["name"] if "name" in df.columns else ""
    return out.drop_duplicates(subset="ticker").reset_index(drop=True)


def _from_csv(market: str) -> "pd.DataFrame":
    """사용자가 직접 관리하는 CSV(code,name)."""
    return _read_universe_csv(os.path.join(_CSV_DIR, f"{market.lower()}.csv"))


def _from_cache(market: str) -> "pd.DataFrame":
    """직전 온라인 실행 때 자동 저장해 둔 구성종목(오프라인 전용)."""
    return _read_universe_csv(os.path.join(_CACHE_DIR, f"{market.lower()}.csv"))


# --------------------------------------------------------------------------
# 공개 API
# --------------------------------------------------------------------------
def get_universe(
    markets: List[str] = ("KOSPI200", "KOSDAQ150"),
    source: str = "auto",
    date: Optional[str] = None,
    verbose: bool = True,
) -> "pd.DataFrame":
    """
    Parameters
    ----------
    markets : ["KOSPI200", "KOSDAQ150"]
    source  : auto | krx | naver | csv | marketcap
    date    : 'YYYY-MM-DD' (krx provider 에서만 과거 시점 지원)

    Returns
    -------
    DataFrame[ticker, name, market, source]
    """
    frames: List[pd.DataFrame] = []

    for market in markets:
        if source == "auto":
            order = ["krx", "naver", "csv", "marketcap", "cache"]   # cache = 직전 스냅샷(최후 수단)
        elif source == "offline":
            order = ["csv", "cache"]        # 네트워크를 쓰지 않는 경로만
        else:
            order = [source]
        got: Optional[pd.DataFrame] = None
        errors: List[str] = []

        for prov in order:
            try:
                if prov == "krx":
                    tickers = _from_krx(market, date)
                    part = pd.DataFrame({"ticker": tickers, "name": ""})
                elif prov == "naver":
                    part = _from_naver_index(market)
                elif prov == "csv":
                    part = _from_csv(market)
                elif prov == "cache":
                    part = _from_cache(market)
                elif prov == "marketcap":
                    part = _from_marketcap(market)
                else:
                    raise ValueError(f"알 수 없는 source: {prov}")
                part["market"] = market
                part["source"] = prov
                got = part
                if verbose:
                    print(f"[universe] {market}: {len(part)}종목 (source={prov})")
                break
            except Exception as exc:                       # noqa: BLE001
                errors.append(f"{prov}: {type(exc).__name__} {exc}")

        if got is None:
            raise RuntimeError(f"{market} 유니버스 조회 실패\n  - " + "\n  - ".join(errors))
        frames.append(got)

    uni = pd.concat(frames, ignore_index=True)
    uni["ticker"] = uni["ticker"].astype(str).str.zfill(6)
    return uni.drop_duplicates(subset="ticker").reset_index(drop=True)


def fill_names(uni: "pd.DataFrame", pause: float = 0.05) -> "pd.DataFrame":
    """이름이 비어 있는 종목만 pykrx 로 종목명을 채운다."""
    from pykrx import stock

    uni = uni.copy()
    blank = uni["name"].isna() | (uni["name"].astype(str).str.strip() == "")
    for idx in uni.index[blank]:
        try:
            uni.at[idx, "name"] = stock.get_market_ticker_name(uni.at[idx, "ticker"])
            time.sleep(pause)
        except Exception:                                   # noqa: BLE001
            uni.at[idx, "name"] = uni.at[idx, "ticker"]
    return uni


def save_universe(uni: "pd.DataFrame", market: str, to_cache: bool = True) -> str:
    """
    조회한 유니버스를 CSV 형식으로 저장한다.
    to_cache=True 면 cache/universe/ 에 저장한다(오프라인 재사용용 스냅샷).
    to_cache=False 면 data/universe/ 에 저장한다(사용자가 관리하는 목록을 덮어씀).
    """
    outdir = _CACHE_DIR if to_cache else _CSV_DIR
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, f"{market.lower()}.csv")
    sub = uni[uni["market"] == market][["ticker", "name"]].rename(columns={"ticker": "code"})
    sub.to_csv(path, index=False, encoding="utf-8-sig")
    return path
