# -*- coding: utf-8 -*-
"""매월 마지막 거래일 14:30 KST — 월봉 5개월 이평선 돌파 종목.

조건(원본 ~/Desktop/코딩/2026 월봉5개월, 부자회사원 기법):
  A~C  최근 3개월 월봉 종가가 5개월선 위 (3개월 연속 안착)
  D    그 전달 종가는 5개월선 아래 (이번이 첫 돌파)
  E    종가가 60개월선 아래 (역배열 바닥권)
  +    조용한 돌파(3개월 평균 월수익률 ≤20%, 단월 ≤60%), 긴 윗꼬리·장대음봉 제외
유니버스: 코스피200 + 코스닥150(시총 상위 150 근사). 매도 기준은 없다(사용자 판단).

■ 왜 마지막 거래일 14:30 인가
  기법은 '월말 종가'로 고르고 익월 초에 분할 매집한다. 사용자가 월말에 깜빡해서
  안 돌리는 일이 잦아 자동 발송으로 바꿨다(2026-12-17). 장중이라 이번 달 봉은
  14:30 현재가로 계산한 잠정치다 — 메시지에 박아 둔다.

■ 트리거
  맥 launchd 가 평일 14:30 에 repository_dispatch "wolbong" 으로 찌르고,
  이 스크립트가 '오늘이 이달 마지막 거래일인가'를 직접 판단해 아니면 조용히 끝낸다.
    설치:  ./scripts/local/install-trigger.sh wolbong 14:30
  GitHub 예약(28~31일, 1~3일)은 백업이다. 맥이 자느라 못 찔렀으면
    · 마지막 거래일 당일에 늦게 도착 → 종가 기준으로 보냄
    · 다음 달 첫 3거래일 안에 도착 → 지난달 확정 월봉 기준으로 보냄
  같은 달을 두 번 보내지 않게 data/wolbong_state.json 에 보낸 달을 적는다.

환경변수: WOLBONG_FORCE=1 (날짜 판단 건너뛰고 지금 기준으로 발송), WOLBONG_DRY=1 (발송 안 함),
          WOLBONG_WARM=1 (시세 캐시만 데우고 종료)
"""
import datetime as dt
import html
import json
import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import telegram, timeutil
from wolbong import data as data_mod
from wolbong.config import ScreenConfig
from wolbong.pipeline import prepare
from wolbong.screener import screen_at

REPO = Path(__file__).resolve().parent.parent
STATE_PATH = REPO / "data" / "wolbong_state.json"
FIRST_MONTH = "2026-12"        # 이 달 이전은 '못 보낸 달'로 보지 않는다(기능 도입 시점)
CATCHUP_DAYS = 3               # 다음 달 첫 N거래일까지는 지난달 분을 보낸다
MARKETS = ["KOSPI200", "KOSDAQ150"]
YEARS = 13                     # 60개월선 + 여유. pykrx 는 최근 약 3,000거래일만 준다.
MAX_LINES = 30
WD = "월화수목금토일"


# ---------------------------------------------------------------------------
# 거래일 판단
# ---------------------------------------------------------------------------
def _krx_closed(day: dt.date) -> bool:
    """주말·공휴일(대체공휴일 포함)·근로자의 날·연말 휴장(12/31)."""
    if day.weekday() >= 5:
        return True
    if (day.month, day.day) in ((12, 31), (5, 1)):
        return True
    import holidays
    return day in holidays.KR(years=day.year)


def trading_days_of_month(year: int, month: int) -> list:
    d = dt.date(year, month, 1)
    out = []
    while d.month == month:
        if not _krx_closed(d):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def month_end(year: int, month: int) -> dt.date:
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def prev_month(year: int, month: int) -> tuple:
    return (year - 1, 12) if month == 1 else (year, month - 1)


# ---------------------------------------------------------------------------
# 상태
# ---------------------------------------------------------------------------
def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sent": {}}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")


def decide(now: dt.datetime, state: dict, force: bool):
    """(대상 연, 월, 모드) 또는 None. 모드: intraday(마감 전 잠정) | close(당일 종가) | catchup(지난달 확정)."""
    today = now.date()
    after_close = (now.hour, now.minute) >= (15, 30)
    if force:
        return today.year, today.month, "close" if after_close else "intraday"

    sent = state.get("sent", {})
    days = trading_days_of_month(today.year, today.month)
    if today in days and today == days[-1]:
        ym = f"{today.year}-{today.month:02d}"
        if ym in sent:
            print(f"[wolbong] {ym} 은 이미 보냈습니다 ({sent[ym]}).")
            return None
        return today.year, today.month, "close" if after_close else "intraday"

    if today in days and days.index(today) < CATCHUP_DAYS:
        py, pm = prev_month(today.year, today.month)
        ym = f"{py}-{pm:02d}"
        if ym >= FIRST_MONTH and ym not in sent:
            return py, pm, "catchup"

    print(f"[wolbong] 오늘({today}) 은 월말 마지막 거래일이 아닙니다 — 건너뜁니다."
          + (f" 이달 마지막 거래일: {days[-1]}" if days else ""))
    return None


# ---------------------------------------------------------------------------
# 메시지
# ---------------------------------------------------------------------------
def _funnel(signals: dict, ref_ym: tuple) -> dict:
    keys = ["n", "abc", "abcd", "abcde", "final"]
    cnt = dict.fromkeys(keys, 0)
    for sig in signals.values():
        if sig.empty:
            continue
        idx = sig.index[-1]
        if (idx.year, idx.month) != ref_ym:
            continue
        r = sig.loc[idx]
        cnt["n"] += 1
        abc = bool(r["cond_a"] and r["cond_b"] and r["cond_c"])
        cnt["abc"] += abc
        cnt["abcd"] += abc and bool(r["cond_d"])
        cnt["abcde"] += abc and bool(r["cond_d"]) and bool(r["cond_e"])
        cnt["final"] += bool(r["signal"])
    return cnt


def build_message(picks: pd.DataFrame, cnt: dict, year: int, month: int,
                  mode: str, as_of_bar: dt.date, now: dt.datetime) -> str:
    head = f"📅 <b>월봉 5개월선 돌파 — {year}년 {month}월</b>"
    if mode == "intraday":
        basis = (f"{as_of_bar:%m/%d}({WD[as_of_bar.weekday()]}) {now:%H:%M} 현재가 기준 <b>잠정</b>"
                 " · 종가에 따라 바뀔 수 있음")
    elif mode == "close":
        basis = f"{as_of_bar:%m/%d}({WD[as_of_bar.weekday()]}) 종가 기준"
    else:
        basis = (f"{month}월 확정 월봉 기준 (월말에 맥이 꺼져 있어 늦게 보냅니다)")
    lines = [head, basis, ""]

    if picks.empty:
        lines.append("이번 달 조건 충족 종목 <b>없음</b> — 이번 달은 매수 대상 없이 넘어가면 됩니다.")
    else:
        lines.append(f"<b>{len(picks)}종목</b> (조용한 안착 순)")
        for i, r in enumerate(picks.head(MAX_LINES).itertuples(), 1):
            mk = "코스피" if r.market == "KOSPI200" else "코스닥"
            gap = f"{r.gap_to_ma60 * 100:+.0f}%" if pd.notna(r.gap_to_ma60) else "-"
            lines.append(f"{i}. <b>{html.escape(str(r.name) or r.ticker)}</b> "
                         f"<code>{r.ticker}</code> {mk} · {r.close:,.0f}원")
            lines.append(f"    60개월선 {gap} · 3개월 평균 {r.avg_3m_ret * 100:+.1f}%")
        if len(picks) > MAX_LINES:
            lines.append(f"… 외 {len(picks) - MAX_LINES}종목")

    lines += ["",
              f"깔때기: {cnt['n']}종목 → 3개월 안착 {cnt['abc']} → 첫 돌파 {cnt['abcd']}"
              f" → 60개월선 아래 {cnt['abcde']} → 디테일 필터 {cnt['final']}"]
    if not picks.empty:
        lines += ["→ 다음 달 초 3회 내외 분할 매집 · 60개월선 이격이 클수록 바닥권",
                  "→ 매도 기준은 없습니다. 직접 판단하세요."]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
def main() -> int:
    now = timeutil.now()
    force = os.environ.get("WOLBONG_FORCE") == "1"
    dry = os.environ.get("WOLBONG_DRY") == "1" or "--dry-run" in sys.argv
    warm = os.environ.get("WOLBONG_WARM") == "1"

    state = load_state()
    if warm:
        target = (now.year, now.month, "warm")
    else:
        target = decide(now, state, force)
        if target is None:
            return 0
    year, month, mode = target

    end = month_end(year, month)
    start = (pd.Timestamp(end) - pd.DateOffset(years=YEARS)).strftime("%Y-%m-%d")
    print(f"[wolbong] 대상 {year}-{month:02d} · 모드 {mode} · 조회 {start} ~ {end}", flush=True)

    scfg = ScreenConfig()
    prep = prepare(MARKETS, source="auto", start=start, end=end.isoformat(),
                   workers=4, scfg=scfg, as_of=end.isoformat())
    if warm:
        print(f"[wolbong] 캐시 데우기 완료: {len(prep.daily)}종목")
        return 0
    if len(prep.daily) < 200:
        msg = f"⚠️ 월봉 5개월선: 시세를 {len(prep.daily)}종목밖에 못 받아 이번 달 결과를 보내지 못했습니다."
        print(msg, file=sys.stderr)
        if not dry:
            telegram.send(msg)
        return 1

    picks = screen_at(prep.signals, as_of=end.isoformat(), names=prep.names,
                      markets=prep.markets, rank_by="quiet")
    cnt = _funnel(prep.signals, (year, month))
    last_bar = max(df.index.max() for df in prep.daily.values()).date()

    # 장중 실행인데 오늘 봉이 없으면 휴장일이다(달력이 놓친 날). 어제가 진짜 마지막 거래일이었다.
    if mode == "intraday" and last_bar != now.date() and not force:
        print(f"[wolbong] 오늘 봉이 없습니다(마지막 {last_bar}) — 휴장으로 보고 {last_bar} 종가로 보냅니다.")
        mode = "close"

    msg = build_message(picks, cnt, year, month, mode, last_bar, now)
    print(f"[wolbong] {len(picks)}종목 · 메시지 {len(msg)}자\n")
    print(msg)
    if dry:
        return 0
    if not telegram.send(msg):
        return 1
    if not force:
        state.setdefault("sent", {})[f"{year}-{month:02d}"] = f"{now:%Y-%m-%d %H:%M} {mode}"
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
