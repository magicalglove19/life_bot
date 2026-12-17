"""유니버스 로드 -> 시세 수집 -> 종목별 이벤트/현재상태 계산."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from . import data, detect, setups
from .config import Config
from .universe import get_universe, yahoo_symbol


@dataclass
class Scan:
    universe: pd.DataFrame
    daily: Dict[str, pd.DataFrame]
    events: Dict[str, List[detect.Event]]
    status: Dict[str, detect.Status]
    ind: Dict[str, pd.DataFrame]


def run(cfg: Config, offline: bool = False, refresh: bool = False,
        codes: Optional[Iterable[str]] = None, include_cases: bool = True,
        as_of: Optional[str] = None, verbose: bool = True) -> Scan:
    uni = get_universe(cfg.min_marcap, cfg.markets, include_cases=include_cases,
                       offline=offline, codes=codes, exclude_bio=cfg.exclude_bio,
                       verbose=verbose)
    if verbose:
        print(f"[universe] 대상 {len(uni)}종목")
    items = [(r.Code, yahoo_symbol(r.Code, r.Market)) for r in uni.itertuples()]
    daily = data.load_all(items, offline=offline, refresh=refresh, verbose=verbose)

    ts = pd.Timestamp(as_of) if as_of else None
    events: Dict[str, List[detect.Event]] = {}
    status: Dict[str, detect.Status] = {}
    inds: Dict[str, pd.DataFrame] = {}
    for i, code in enumerate(uni["Code"], 1):
        df = daily.get(code)
        if df is None or len(df) < 260:
            continue
        if ts is not None:
            df = df.loc[:ts]
        evs = detect.find_events(df, cfg)
        events[code] = evs
        ind = setups.indicators(df, cfg)
        inds[code] = ind
        st = detect.evaluate(code, df, evs, cfg)
        if st is not None:
            st.setups = setups.active_now(setups.signals(ind, st.event, cfg), ind)
            status[code] = st
        if verbose and i % 100 == 0:
            print(f"  분석 {i}/{len(uni)}", flush=True)
    return Scan(uni, daily, events, status, inds)


def status_table(scan: Scan, stages: Optional[Iterable[str]] = None) -> pd.DataFrame:
    info = scan.universe.set_index("Code")
    rows = []
    for code, st in scan.status.items():
        if stages and st.stage not in stages and not st.setups:
            continue
        ev = st.event
        r = info.loc[code]
        top = st.setups[0] if st.setups else None
        rows.append({
            "code": code, "name": r["Name"], "market": r["Market"],
            "industry": r.get("Industry", ""), "marcap_eok": r["Marcap"] / 1e8,
            "stage": st.stage, "stage_ko": detect.STAGES[st.stage],
            "signal": ev.label(), "signal_date": ev.anchor.strftime("%Y-%m-%d"),
            "months_since": round(st.months_since, 1),
            "drawdown": ev.drawdown, "vol_multiple": ev.vol_multiple,
            "record_years": ev.record_years,
            "close": st.close, "dist150": st.dist150, "dist200": st.dist200,
            "ma200_rising": st.ma200_rising,
            "stop": st.stop, "target": st.target,
            "risk_pct": st.risk_pct, "reward_pct": st.reward_pct, "rr": st.rr,
            "broke_low_before": st.broke_low_before,
            "as_of": st.as_of.strftime("%Y-%m-%d"),
            "price_gap": bool(scan.ind[code]["jump"].iloc[-250:].any()),
            # 매수 타점 (여러 개면 우선순위 가장 높은 것이 대표)
            "setup": top["name"] if top else "",
            "setup_key": top["key"] if top else "",
            "setup_all": " / ".join(x["name"] + (f"({x['note']})" if x["note"] else "") for x in st.setups),
            "setup_risk": top["risk"] if top else "",
            "setup_date": top["date"] if top else "",
            "setup_stop": top["stop"] if top else np.nan,
            "setup_target": (top["target"] if top["target"] else np.nan) if top else np.nan,
            "setup_rr": (top["rr"] if top["rr"] is not None else np.nan) if top else np.nan,
            "setups": st.setups,
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["_s"] = df["setup_key"].map(setups.PRIORITY).fillna(99)
    df["_o"] = df["stage"].map(detect.STAGE_ORDER)
    df["_r"] = df["setup_rr"].fillna(df["rr"])
    df = df.sort_values(["_s", "_o", "_r", "record_years"], ascending=[True, True, False, False],
                        na_position="last").drop(columns=["_s", "_o", "_r"])
    return df.reset_index(drop=True)
