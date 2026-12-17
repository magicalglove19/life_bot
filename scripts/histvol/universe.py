"""
유니버스 - 시가총액 상위 우량주
--------------------------------
FinanceDataReader 상장종목 목록(시가총액 포함)에서
코스피/코스닥, 시가총액 하한, 보통주(우선주·스팩·리츠 제외) 조건으로 거른다.
온라인 조회에 실패하면 직전 실행 때 저장한 cache/listing.csv 를 쓴다.
"""

from __future__ import annotations

import os
from typing import Dict, Iterable, List, Optional

import pandas as pd

CACHE_ROOT = os.environ.get("HISTVOL_CACHE", "cache")
LISTING_CACHE = os.path.join(CACHE_ROOT, "listing.csv")
DESC_CACHE = os.path.join(CACHE_ROOT, "listing_desc.csv")

# 지수 편입 여부와 무관하게 늘 검사하고 싶은 영상 속 사례 종목
CASE_STOCKS: Dict[str, str] = {
    "000150": "두산",
    "034020": "두산에너빌리티",
    "006400": "삼성SDI",
    "000660": "SK하이닉스",
    "012450": "한화에어로스페이스",
}


def _read_cache(path: str) -> Optional[pd.DataFrame]:
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    try:
        df = pd.read_csv(path, dtype={"Code": str})
        return df if not df.empty else None
    except Exception:                                       # noqa: BLE001
        return None


def _save_cache(df: pd.DataFrame, path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")


def _fetch_listing(kind: str) -> pd.DataFrame:
    import FinanceDataReader as fdr

    df = fdr.StockListing(kind)
    if df is None or df.empty:
        raise RuntimeError("빈 응답")
    return df


def _fdr_closes(codes: List[str], workers: int = 4) -> Dict[str, float]:
    """네이버(FDR) 최근 종가. 종목당 한 번 조회하므로 적은 수에만 쓴다."""
    from concurrent.futures import ThreadPoolExecutor

    import FinanceDataReader as fdr

    start = (pd.Timestamp.today() - pd.Timedelta(days=10)).strftime("%Y-%m-%d")

    def one(code: str):
        try:
            df = fdr.DataReader(code, start)
            if df is not None and len(df):
                return code, float(df["Close"].iloc[-1])
        except Exception:                                   # noqa: BLE001
            pass
        return code, None

    out: Dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for code, px in ex.map(one, codes):
            if px:
                out[code] = px
    return out


def _marcap_from_prices(df: pd.DataFrame, batch: int = 300, verify: int = 600) -> pd.DataFrame:
    """
    최후 수단: 전 종목 최근 종가를 yfinance 로 받아 Stocks 를 곱해 시가총액을 만든다.
    캐시가 없는 첫 장중 실행에서만 쓴다(약 1~2분).
    """
    import numpy as np
    import yfinance as yf

    live = df[df["Market"].isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])].copy()
    syms = np.where(live["Market"].str.startswith("KOSDAQ"),
                    live["Code"] + ".KQ", live["Code"] + ".KS")
    live["sym"] = syms
    print(f"[universe] 캐시가 없어 {len(live)}종목 종가로 시가총액을 만듭니다(1~2분)", flush=True)

    px: Dict[str, float] = {}
    for i in range(0, len(live), batch):
        chunk = list(live["sym"].iloc[i:i + batch])
        try:
            raw = yf.download(chunk, period="5d", auto_adjust=False, progress=False,
                              group_by="ticker", threads=True)
        except Exception as exc:                            # noqa: BLE001
            print(f"[universe] 종가 조회 실패: {type(exc).__name__} {exc}")
            continue
        for sym in chunk:
            try:
                col = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
                close = col["Close"].dropna()
                if len(close):
                    px[sym] = float(close.iloc[-1])
            except Exception:                               # noqa: BLE001
                pass

    df = df.copy()
    shares = pd.to_numeric(df.get("Stocks"), errors="coerce")
    df["Marcap"] = df["Code"].map(live.set_index("Code")["sym"].map(px)) * shares

    # yfinance 는 일부 한국 종목에 엉뚱한 가격을 준다(예: 000300 을 2,100만원으로).
    # 컷에 걸릴 만한 상위 종목만 네이버(FDR) 종가로 검증해 바로잡는다.
    top = df.nlargest(min(verify, len(df)), "Marcap")["Code"]
    fixed = _fdr_closes(list(top))
    if fixed:
        good = df["Code"].map(fixed) * shares
        changed = int((good.notna() & (good / df["Marcap"] - 1).abs().gt(0.05)).sum())
        df["Marcap"] = good.fillna(df["Marcap"])
        print(f"[universe] 상위 {len(top)}종목 시가총액 검증 — {changed}종목 정정")
    return df


def _krx_listing(offline: bool) -> pd.DataFrame:
    """
    상장종목 + 시가총액.

    장중(09:00~15:30)에는 FDR 이 Close 를 '-', Marcap 을 NaN 으로 준다. 시가총액은
    장 마감 후에야 채워지므로 그때는 직전 캐시의 시가총액을 쓴다. 시총 1조 컷은
    대략적인 우량주 필터라 며칠 지난 값이어도 뽑히는 종목이 사실상 같다.
    """
    cached = _read_cache(LISTING_CACHE)
    if cached is not None:
        cached["Code"] = cached["Code"].astype(str).str.zfill(6)

    fetched = None
    if not offline:
        try:
            fetched = _fetch_listing("KRX")
        except Exception as exc:                            # noqa: BLE001
            print(f"[universe] 상장종목 조회 실패({type(exc).__name__}) -> 캐시 사용")

    no_cache = ("상장종목 시가총액을 만들지 못했습니다. "
                "장 마감 후(15:40 이후) 한 번 실행하면 캐시가 만들어집니다.")
    if fetched is None:
        if cached is None:
            raise RuntimeError(no_cache)
        return cached

    fetched["Code"] = fetched["Code"].astype(str).str.zfill(6)
    fetched["Marcap"] = pd.to_numeric(fetched.get("Marcap"), errors="coerce")
    if (fetched["Marcap"] > 0).any():
        _save_cache(fetched, LISTING_CACHE)
        return fetched

    n = 0
    if cached is not None:
        fetched["Marcap"] = fetched["Code"].map(cached.set_index("Code")["Marcap"])
        n = int((fetched["Marcap"] > 0).sum())
    if n:
        print(f"[universe] 장중이라 시가총액이 비어 있어 캐시 값을 씁니다({n}종목)")
        return fetched

    fetched = _marcap_from_prices(fetched)   # 캐시도 없으면 종가로 직접 만든다
    if not (fetched["Marcap"] > 0).any():
        raise RuntimeError(no_cache)
    _save_cache(fetched, LISTING_CACHE)
    return fetched


def _load(kind: str, path: str) -> pd.DataFrame:
    """업종 등 시가총액이 없는 목록용. 조회 실패 시 캐시."""
    try:
        df = _fetch_listing(kind)
        _save_cache(df, path)
        return df
    except Exception as exc:                                # noqa: BLE001
        cached = _read_cache(path)
        if cached is None:
            raise
        print(f"[universe] {kind} 온라인 조회 실패({type(exc).__name__}) -> 캐시 사용")
        return cached


def listing(offline: bool = False) -> pd.DataFrame:
    """Code, Name, Market, Marcap, Industry 컬럼의 상장종목 표."""
    base = _krx_listing(offline)
    base["Code"] = base["Code"].astype(str).str.zfill(6)
    base = base[["Code", "Name", "Market", "Marcap"]].copy()

    try:
        if offline and os.path.exists(DESC_CACHE):
            desc = pd.read_csv(DESC_CACHE, dtype={"Code": str})
        else:
            desc = _load("KRX-DESC", DESC_CACHE)
        desc["Code"] = desc["Code"].astype(str).str.zfill(6)
        base = base.merge(desc[["Code", "Industry"]], on="Code", how="left")
    except Exception:                                       # noqa: BLE001
        base["Industry"] = ""
    base["Industry"] = base["Industry"].fillna("")
    return base


# 바이오/제약 판별: KRX 업종 기준 + 업종 정보가 비었을 때를 위한 종목명 키워드
BIO_INDUSTRY = "의약품 제조업|기초 의약물질|의료용품 및 기타 의약|자연과학 및 공학 연구개발업"
BIO_NAME = "바이오|제약|파마|테라퓨틱|메디신"


def is_bio(df: pd.DataFrame) -> pd.Series:
    by_ind = df["Industry"].str.contains(BIO_INDUSTRY, regex=True, na=False)
    by_name = df["Industry"].eq("") & df["Name"].str.contains(BIO_NAME, regex=True, na=False)
    return by_ind | by_name


def get_universe(min_marcap: float, markets: Iterable[str],
                 include_cases: bool = True, offline: bool = False,
                 codes: Optional[Iterable[str]] = None,
                 exclude_bio: bool = True, verbose: bool = True) -> pd.DataFrame:
    lst = listing(offline=offline)
    lst["Market"] = lst["Market"].replace({"KOSDAQ GLOBAL": "KOSDAQ"})

    if codes:
        want = {c.strip().zfill(6) for c in codes}
        uni = lst[lst["Code"].isin(want)].copy()
    else:
        common = lst["Code"].str.endswith("0")               # 우선주(5,7,9,K 등) 제외
        junk = lst["Name"].str.contains("스팩|리츠|인프라|ETN|호스팩", regex=True, na=False)
        uni = lst[lst["Market"].isin(list(markets)) & (lst["Marcap"] >= min_marcap)
                  & common & ~junk].copy()
        if exclude_bio:
            bio = is_bio(uni)
            if verbose and bio.any():
                print(f"[universe] 바이오/제약 {int(bio.sum())}종목 제외")
            uni = uni[~bio]
        if include_cases:
            uni = pd.concat([uni, lst[lst["Code"].isin(CASE_STOCKS)]])

    uni = uni.drop_duplicates("Code").sort_values("Marcap", ascending=False)
    return uni.reset_index(drop=True)


def yahoo_symbol(code: str, market: str) -> str:
    return f"{code}.KQ" if str(market).startswith("KOSDAQ") else f"{code}.KS"
