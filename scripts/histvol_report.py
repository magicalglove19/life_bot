# -*- coding: utf-8 -*-
"""금요일 13:00 KST — 역사적 거래량 매수 타점 (장중 잠정).

바닥권에서 '근 수년~10년 만의 최대 거래량'이 터진 시총 상위 우량주를 찾고,
그 뒤 차트에서 오늘 매수 타점(★150~200일선 눌림 등 5종)이 떴는지 보낸다.
판정 로직은 scripts/histvol/ 패키지 (원본: ~/Desktop/코딩/2026 200일선의 법칙).

■ 왜 주 1회인가
  신호가 주봉·월봉에서 나오고 손절도 주봉 종가 기준이라 판단 주기가 주 단위다.
  과거 검증(2010~, 1,616건): 매일 확인 평균 +6.0% vs 금요일만 확인 +5.5%.
  핵심 눌림 타점은 평균 9거래일 지속돼서 금요일 한 번으로 93%를 잡는다.

■ 왜 13:00(장중)인가
  종가(15:30) 전에 받아야 그날 분할매수를 넣을 수 있다. 대신 금요일 봉이
  미완성이라 종가 판정과 달라질 수 있다 — 메시지에 '장중 잠정'을 박아 둔다.
  (2026-12-17 실측: yfinance 가 한국 종목 당일 봉을 장중에 준다.)

■ 거래량 조건은 장중에 덜 잡히는 쪽으로 틀린다
  당일 거래량이 하루치의 일부뿐이라 '1년 중앙값의 3배' 같은 조건이 까다롭게
  걸린다. 과대 추천이 아니라 과소 추천 방향이므로 그대로 쓴다.

트리거: repository_dispatch "histvol" — 맥 launchd 가 금요일 12:55 에 찌른다.
  설치:  ./scripts/local/install-trigger.sh histvol 12:55 --days=5
GitHub 예약 실행은 이 레포 실측 1.5~5시간 밀려서 백업 예약을 두지 않는다.
"""
import os
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import telegram, timeutil
from histvol import pipeline, setups
from histvol.config import Config

# 발송 창 (KST). 늦게 도착한 실행이 장 마감 후 "오늘 매수"를 보내지 않게 한다.
WINDOW_START = (12, 30)
WINDOW_END = (15, 20)

MAX_SETUP = 12          # 타점 종목 최대 표시
MAX_WAIT = 8            # 눌림 대기 종목 최대 표시


def in_window(now) -> bool:
    cur = (now.hour, now.minute)
    return WINDOW_START <= cur <= WINDOW_END


def _won(x: float) -> str:
    return f"{x:,.0f}"


def _pct(x: float) -> str:
    return f"{x:+.1%}"


def build_message(table: pd.DataFrame, n_universe: int, as_of: str, intraday: bool) -> str:
    hit = table[table["setup"] != ""] if not table.empty else table
    head = [
        f"📊 <b>역사적 거래량</b> · {timeutil.stamp()} {timeutil.stamp('%H:%M')} KST",
        f"<i>시총 1조↑ {n_universe}종목(바이오 제외) · 기준 {as_of}"
        + (" · 장중 잠정" if intraday else " · 종가 확정") + "</i>",
        "",
    ]

    if hit.empty:
        head.append("━━━ 🎯 매수 타점 ━━━")
        head.append("오늘 조건을 만족한 타점이 <b>없습니다</b>. 쉬는 것도 매매입니다.")
    else:
        head.append(f"━━━ 🎯 매수 타점 {len(hit)} ━━━")
        for key, grp in hit.groupby("setup_key", sort=False):
            meta = setups.SETUPS[key]
            head.append(f"\n<b>{meta['name']}</b> <i>(위험 {meta['risk']})</i>")
            for i, r in enumerate(grp.head(MAX_SETUP).itertuples(), 1):
                tgt = ("추세추종" if pd.isna(r.setup_target)
                       else f"{_won(r.setup_target)} ({_pct(r.setup_target / r.close - 1)})")
                rr = "-" if pd.isna(r.setup_rr) else f"{r.setup_rr:.1f}"
                gap = " ⚠️데이터" if r.price_gap else ""
                head.append(
                    f"{i}. <b>{r.name}</b> <code>{r.code}</code>  {_won(r.close)}원{gap}\n"
                    f"   손절 {_won(r.setup_stop)} ({_pct(r.setup_stop / r.close - 1)})"
                    f" · 목표 {tgt} · 손익비 <b>{rr}</b>\n"
                    f"   <i>{r.signal} ({r.signal_date}, {r.months_since:.0f}개월 전)</i>"
                )

    wait = table[(table["setup"] == "") & (table["stage"] == "PULLBACK")] if not table.empty \
        else table
    if not wait.empty:
        head.append(f"\n━━━ 👀 눌림 대기 {len(wait)} ━━━")
        head.append("<i>이평선 구간에 있지만 아직 타점 조건에 못 미침</i>")
        for r in wait.head(MAX_WAIT).itertuples():
            # 150일선·200일선 중 가까운 쪽을 보여준다(타점 판정도 둘 중 하나만 들면 된다)
            ma, d = ("200일선", r.dist200) if abs(r.dist200) <= abs(r.dist150) else ("150일선", r.dist150)
            head.append(f"· <b>{r.name}</b> <code>{r.code}</code> {_won(r.close)}원"
                        f" · {ma} {_pct(d)}")

    tail = [
        "",
        "<b>💰 한 번에 사지 말고 2~3회 분할</b> · 손절은 주봉 종가 기준",
        "<i>⚠️ 과거 검증 승률 39%(핵심 눌림), 자주 지고 크게 버는 구조입니다. "
        "시총 상위 생존 종목만 검증해 실제 기대수익은 더 낮습니다. 매수 추천 아님.</i>",
    ]
    if intraday:
        tail.insert(1, "<i>장중 거래량이 덜 쌓여 종가 판정과 달라질 수 있습니다.</i>")
    return "\n".join(head + tail)


def main() -> int:
    dry = "--dry-run" in sys.argv
    force = "--force" in sys.argv or os.environ.get("HISTVOL_FORCE") == "1"
    # 캐시 데우기 전용 실행(토요일 예약): 시세만 받아두고 발송하지 않는다.
    warm = "--warm" in sys.argv or os.environ.get("HISTVOL_WARM") == "1"
    now = timeutil.now()

    if not (dry or force or warm):
        if now.weekday() != 4:
            print(f"[histvol] 금요일이 아님({now:%m/%d %a}) — 건너뜁니다.")
            return 0
        if not in_window(now):
            print(f"[histvol] {now:%H:%M} KST 는 발송 창 밖 — 건너뜁니다.")
            return 0

    cfg = Config()
    t0 = time.time()
    scan = pipeline.run(cfg, verbose=True)
    print(f"[histvol] 분석 완료 ({time.time() - t0:.0f}초)", flush=True)

    if warm:
        print(f"[histvol] 캐시 데우기 전용 실행 — {len(scan.daily)}종목 시세 저장, 발송 안 함")
        return 0

    table = pipeline.status_table(scan, stages=None)
    if table.empty:
        print("[histvol] 살아있는 신호 없음")
        as_of, intraday = now.strftime("%Y-%m-%d"), False
    else:
        as_of = table["as_of"].max()
        intraday = as_of == now.strftime("%Y-%m-%d")

    # 휴장일이면 당일 봉이 없다. 장중 실행인데 기준일이 오늘이 아니면 전일 종가 기준이다.
    if not intraday:
        print(f"[histvol] 당일 봉 없음(기준 {as_of}) — 전일 종가 기준으로 보냅니다.")

    msg = build_message(table, len(scan.universe), as_of, intraday)
    n_hit = int((table["setup"] != "").sum()) if not table.empty else 0
    print(f"[histvol] 타점 {n_hit}종목 · 메시지 {len(msg)}자", flush=True)

    if dry:
        print("\n" + msg)
        return 0
    if not telegram.send(msg):
        return 1
    print("[histvol] 전송 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
