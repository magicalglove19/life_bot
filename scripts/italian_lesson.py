"""매일 07:00 KST — 듀오링고 단어 10개(초급5·중급4·고급1) + 난이도별 문장 3개 + 단어마다 퀴즈 1개(총 10문제).

보내는 순서: 초급 단어·문장 → 초급 퀴즈 → 중급 단어·문장 → 중급 퀴즈 → 고급 단어·문장 → 고급 퀴즈.

단어는 AI 가 고르지 않는다. data/italian_pool.json (듀오링고 이탈리아어 코스 단어를 기본형만
추린 목록, 2023-08 기준)에서 아직 안 배운 것을 뽑고, AI 는 뜻·발음·예문만 채운다.
퀴즈의 보기와 정답도 코드가 만든다 — AI 에게 맡기면 정답 번호가 틀리는 일이 생긴다.
"""
import html
import json
import os
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import groq_client, telegram, timeutil

ROOT = Path(__file__).resolve().parent.parent
HISTORY_FILE = ROOT / "data" / "italian_history.json"
POOL_FILE = ROOT / "data" / "italian_pool.json"
MAX_HISTORY = 3000  # 단어 목록(약 1,500개)보다 커야 한 바퀴 돌기 전에 겹치지 않는다

# 단어 난이도 배분 (합계 10)
WORD_MIX = {"초급": 5, "중급": 4, "고급": 1}
LEVELS = list(WORD_MIX)  # 표시 순서
LEVEL_ICON = {"초급": "🟢", "중급": "🟡", "고급": "🔴"}
POS_KO = {"n": "명사", "v": "동사", "a": "형용사", "adv": "부사", "etc": "기타"}
ARTICLES = ["il", "lo", "la", "l'"]
ATTEMPTS = 3


# ── 단어 고르기 ──────────────────────────────────────────────

def bare(w: str) -> str:
    """관사를 뗀 소문자 형태 (예전 기록에는 관사가 붙은 것도 있다)."""
    w = str(w).strip().lower().replace("’", "'")
    return re.sub(r"^(?:(?:il|lo|la|i|gli|le)\s+|l')", "", w)


def load_history() -> list[str]:
    if not HISTORY_FILE.exists():
        return []
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_history(words: list[str]) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(
        json.dumps(words[-MAX_HISTORY:], ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_pool() -> list[dict]:
    return json.loads(POOL_FILE.read_text(encoding="utf-8"))


def pick_words(pool: list[dict], history: list[str]) -> list[dict]:
    """난이도 배분대로 안 배운 단어를 뽑는다. 다 배운 난이도는 가장 오래전에 배운 것부터 다시 낸다."""
    last = {bare(w): i for i, w in enumerate(history)}
    out = []
    for lv, n in WORD_MIX.items():
        words = [w for w in pool if w["lv"] == lv]
        random.shuffle(words)
        words.sort(key=lambda w: last.get(w["it"], -1))
        out += [dict(w) for w in words[:n]]
    return out


def article(w: dict) -> str:
    """정관사. 성별을 모르거나 명사가 아니면 빈 문자열."""
    it, g = w["it"], w.get("g")
    if w["pos"] != "n" or not g:
        return ""
    vowel = it[0] in "aeiouàèéìòù"
    hard = bool(re.match(r"z|x|y|gn|ps|pn|s[^aeiouàèéìòù]", it))
    if g == "mp":
        return "gli" if vowel or hard else "i"
    if vowel:
        return "l'"
    if g == "f":
        return "la"
    return "lo" if hard else "il"


def with_article(w: dict) -> str:
    a = article(w)
    return w["it"] if not a else a + w["it"] if a.endswith("'") else f"{a} {w['it']}"


# ── AI: 뜻·발음·예문 ─────────────────────────────────────────

SYSTEM = """당신은 이탈리아어 교사입니다. 한국인 학습자를 위해 주어진 단어의 뜻·발음·예문과 문장 3개를 만듭니다.
반드시 다음 JSON 포맷으로만 답하세요 (다른 텍스트 금지):

{
  "words": [
    {"it": "casa", "ko": "집", "pron": "까사", "ex": "La mia casa è piccola.", "ex_ko": "내 집은 작다."}
  ],
  "sentences": [
    {"level": "초급", "it": "Dov'è il bagno?", "ko": "화장실이 어디에 있나요?", "pron": "도베 일 바뇨"}
  ]
}

- 위 예시는 형식만 보여준 것입니다. 생략 기호(...)나 주석을 절대 쓰지 말고, 완결된 JSON만 출력하세요

[words — 주어진 단어를 빠짐없이, 주어진 철자 그대로]
- it: 주어진 단어를 그대로 복사 (관사를 붙이거나 활용하지 말 것)
- ko: 가장 대표적인 한국어 뜻 하나 (필요하면 쉼표로 둘까지). 품사에 맞게 — 동사는 "~하다", 형용사는 "~한"
- pron: 한글 발음
- ex: 그 단어가 주어진 형태 그대로 들어간 짧고 자연스러운 예문 (4~9단어).
  동사는 원형 그대로 (예: "Voglio mangiare la pizza."), 형용사는 남성 단수 그대로, 명사는 주어진 수 그대로
- ex_ko: 예문의 한국어 번역

[sentences — 정확히 3개, 난이도 하나씩]
- 초급 1개: 4~6단어, 현재형, 여행/일상에서 바로 쓰는 짧은 문장
- 중급 1개: 8~12단어, 과거형(passato prossimo)이나 재귀동사·접속사(perché, quando 등) 사용
- 고급 1개: 12~18단어, 조건법(condizionale)이나 접속법(congiuntivo)이 들어간 복문
- 가능하면 주어진 단어를 활용하고, pron 은 문장 전체의 한글 발음"""


REVIEW = """당신은 이탈리아어 원어민 교정자입니다. 한국인 학습자용 자료(JSON)를 받아 틀린 곳만 고쳐 같은 구조의 JSON 전체를 돌려줍니다.
다른 텍스트 금지, 항목을 빼거나 더하지 말 것. 맞는 것은 그대로 두세요.

- it, level 값은 절대 바꾸지 마세요 (단, sentences 의 it 은 문법이 틀렸으면 고칩니다)
- ex 와 문장: 관사·명사의 성수 일치, 동사 활용, 전치사, 이중부정(문두의 nessuno 뒤에는 non 을 쓰지 않음)을 확인. 어색하면 더 쉬운 문장으로 교체
- ex 에는 it 단어가 철자 그대로 들어 있어야 합니다
- ex_ko, ko: 이탈리아어와 뜻이 정확히 맞는 자연스러운 한국어인지 확인
- pron: 철자대로 한글 발음인지 확인 (예: simbolo 심볼로, regione 레조네, nessuno 네수노, gli 리)"""


def review(data: dict) -> dict:
    """한 번 더 교정받는다. 교정이 실패하면 원본을 그대로 쓴다."""
    try:
        fixed = groq_client.chat_json(
            REVIEW, json.dumps(data, ensure_ascii=False), temperature=0.1, max_tokens=4000
        )
        if len(fixed.get("words") or []) == len(data.get("words") or []) and fixed.get("sentences"):
            return fixed
        print("[italian] 교정본의 항목 수가 달라 원본 사용", file=sys.stderr)
    except Exception as e:
        print(f"[italian] 교정 실패, 원본 사용: {e}", file=sys.stderr)
    return data


def build_user_prompt(words: list[dict]) -> str:
    g_ko = {"m": " 남성", "f": " 여성", "mp": " 남성 복수"}
    rows = "\n".join(
        f"- {w['it']} ({POS_KO[w['pos']]}{g_ko.get(w.get('g'), '')})" for w in words
    )
    return f"단어 {len(words)}개:\n{rows}\n\n이 단어들과 초급·중급·고급 문장 각 1개를 JSON으로."


def _norm_level(v) -> str:
    s = str(v or "").strip().lower()
    if s in ("초급", "beginner", "a1", "a2", "basic", "elementary"):
        return "초급"
    if s in ("중급", "intermediate", "b1"):
        return "중급"
    if s in ("고급", "advanced", "b2", "c1", "c2"):
        return "고급"
    return ""


def _word_re(it: str) -> re.Pattern:
    return re.compile(rf"(?<!\w){re.escape(it)}(?!\w)", re.IGNORECASE)


def _text(d: dict, key: str) -> str:
    return str(d.get(key) or "").strip()


def generate(words: list[dict]) -> tuple[list[dict], list[dict]]:
    """뜻·발음·예문을 채운 단어와 문장. 빠진 단어만 다시 물어 최대 3번에 걸쳐 모은다."""
    sents: dict[str, dict] = {}
    err: Exception | None = None
    for i in range(ATTEMPTS):
        todo = [w for w in words if not w.get("ko") or not w.get("ex")]
        if not todo and len(sents) == len(LEVELS):
            break
        try:
            data = groq_client.chat_json(
                SYSTEM, build_user_prompt(todo or words), temperature=0.4, max_tokens=4000
            )
            data = review(data)
        except Exception as e:
            err = e
            print(f"[italian] 생성 실패 ({i+1}/{ATTEMPTS}): {e}", file=sys.stderr)
            continue
        got = {bare(d.get("it", "")): d for d in data.get("words") or [] if isinstance(d, dict)}
        for w in todo:
            d = got.get(w["it"])
            if not d or not _text(d, "ko"):
                continue
            if not w.get("ko"):
                w["ko"], w["pron"] = _text(d, "ko"), _text(d, "pron")
            # 단어가 그대로 안 들어간 예문은 빈칸 문제를 만들 수 없다
            if _text(d, "ex_ko") and _word_re(w["it"]).search(_text(d, "ex")):
                w["ex"], w["ex_ko"] = _text(d, "ex"), _text(d, "ex_ko")
        for s in data.get("sentences") or []:
            if isinstance(s, dict) and _text(s, "it") and _text(s, "ko"):
                lv = _norm_level(s.get("level"))
                if lv:
                    sents.setdefault(lv, s)
        miss = [w["it"] for w in words if not w.get("ex")]
        if miss:
            print(f"[italian] 예문 부족 ({i+1}/{ATTEMPTS}): {', '.join(miss)}", file=sys.stderr)

    no_ko = [w["it"] for w in words if not w.get("ko")]
    if no_ko:
        raise RuntimeError(f"뜻을 못 받은 단어: {', '.join(no_ko)}" + (f" ({err})" if err else ""))
    return words, [dict(sents[lv], level=lv) for lv in LEVELS if lv in sents]


# ── 퀴즈: 단어마다 1문제 ─────────────────────────────────────

def _others(w: dict, cands: list[dict], key: str, n: int = 3) -> list[str]:
    """오답 보기 n개. 품사·성별이 같은 단어를 먼저 쓴다. 정답과 같은 글자는 뺀다."""
    cands = [c for c in cands if c["it"] != w["it"]]
    random.shuffle(cands)
    cands.sort(key=lambda c: (c["pos"] != w["pos"], c.get("g") != w.get("g"), c["lv"] != w["lv"]))
    out: list[str] = []
    for c in cands:
        if c[key] != w[key] and c[key] not in out:
            out.append(c[key])
        if len(out) == n:
            break
    return out


def make_question(w: dict, kind: str, today: list[dict], pool: list[dict]) -> dict:
    full = with_article(w)
    explain = f"{full} = {w['ko']}"
    if kind == "article":
        q, right = f"'{w['it']}'({w['ko']}) 앞에 올 정관사는?", article(w)
        opts = list(ARTICLES)
    elif kind == "blank":
        q = f"빈칸에 들어갈 말은?\n{_word_re(w['it']).sub('___', w['ex'])}\n({w['ex_ko']})"
        right, opts = w["it"], [w["it"]] + _others(w, pool, "it")
        explain += f" · {w['ex']}"
    elif kind == "ko2it":
        q = f"'{w['ko']}'에 해당하는 이탈리아어는?"
        right, opts = w["it"], [w["it"]] + _others(w, pool, "it")
    else:
        q = f"'{full}'의 뜻은?"
        right, opts = w["ko"], [w["ko"]] + _others(w, today, "ko")
    if kind != "article":
        random.shuffle(opts)
    return {"q": q, "options": opts, "answer": opts.index(right), "explain": explain, "lv": w["lv"]}


def build_quiz(words: list[dict], pool: list[dict]) -> list[dict]:
    """단어마다 정확히 1문제. 유형은 관사 최대 2, 빈칸 최대 4, 나머지는 뜻 고르기 양방향."""
    order = random.sample(words, len(words))
    kinds: dict[str, str] = {}
    for w in [w for w in order if article(w) in ARTICLES][:2]:
        kinds[w["it"]] = "article"
    for w in [w for w in order if w.get("ex") and w["it"] not in kinds][:4]:
        kinds[w["it"]] = "blank"
    for i, w in enumerate([w for w in order if w["it"] not in kinds]):
        kinds[w["it"]] = "ko2it" if i % 2 else "it2ko"
    # 난이도별로 묶는다 (같은 난이도 안에서는 무작위 순서 유지)
    order.sort(key=lambda w: LEVELS.index(w["lv"]))
    return [make_question(w, kinds[w["it"]], words, pool) for w in order]


# ── 메시지 ───────────────────────────────────────────────────

def format_level(lv: str, words: list[dict], sents: list[dict], first: int = 1, header: bool = False) -> str:
    """한 난이도의 단어와 문장. header=True 면 맨 위에 오늘의 학습 제목을 붙인다."""
    lines = []
    if header:
        lines += [f"🇮🇹 <b>이탈리아어 오늘의 학습</b> · {timeutil.stamp()}", ""]
    lw = [w for w in words if w["lv"] == lv]
    lines.append(f"{LEVEL_ICON[lv]} <b>{lv}</b> — 듀오링고 단어 {len(lw)}개")
    for n, w in enumerate(lw, first):
        pron = f" [{_esc(w['pron'])}]" if w.get("pron") else ""
        lines.append(f"{n:2d}. <b>{_esc(with_article(w))}</b>{pron} — {_esc(w['ko'])}")
    for s in [s for s in sents if s["level"] == lv]:
        lines += ["", f"<b>💬 {lv} 문장</b>", f"<b>{_esc(_text(s, 'it'))}</b>"]
        if _text(s, "pron"):
            lines.append(f"[{_esc(_text(s, 'pron'))}]")
        lines.append(f"→ {_esc(_text(s, 'ko'))}")
    return "\n".join(lines)


def _esc(t: str) -> str:
    return html.escape(t, quote=False)


def format_quiz_text(quiz: list[dict], start: int = 1, title: str = "🧩 퀴즈") -> str:
    """퀴즈 투표를 못 보냈을 때의 대체본 — 정답은 스포일러로 가린다."""
    lines = [f"<b>{title}</b> (정답은 가려진 부분을 눌러서 확인)", ""]
    for i, q in enumerate(quiz, start):
        lines.append(f"<b>Q{i}. {_esc(q['q'])}</b>")
        for j, o in enumerate(q["options"]):
            lines.append(f"   {'ABCD'[j]}. {_esc(o)}")
        ans = f"{'ABCD'[q['answer']]}. {q['options'][q['answer']]}"
        if q["explain"]:
            ans += f" — {q['explain']}"
        lines.append(f"   정답: <tg-spoiler>{_esc(ans)}</tg-spoiler>")
        lines.append("")
    return "\n".join(lines).rstrip()


def send_quiz(quiz: list[dict], lv: str, start: int = 1) -> None:
    """한 난이도의 퀴즈를 투표로 전송. 투표가 실패하면 그 문항부터 텍스트 퀴즈로 대체한다.

    (중간에 실패하면 이미 간 투표와 중복되지 않게 남은 문항만 텍스트로 보낸다.)
    """
    if not quiz:
        return
    title = f"🧩 {LEVEL_ICON[lv]} {lv} 퀴즈 {len(quiz)}문제"
    telegram.send(f"<b>{title}</b> — 보기를 눌러 풀어보세요!")
    for i, q in enumerate(quiz):
        n = start + i
        if not telegram.send_quiz(f"Q{n}. {q['q']}", q["options"], q["answer"], q["explain"]):
            print(f"[italian] {lv} 퀴즈 투표 실패 → Q{n}부터 텍스트로 대체", file=sys.stderr)
            telegram.send(format_quiz_text(quiz[i:], start=n, title=title))
            return


def main() -> int:
    history = load_history()
    pool = load_pool()
    try:
        words, sents = generate(pick_words(pool, history))
        quiz = build_quiz(words, pool)
    except Exception as e:
        print(f"[italian] 생성 실패: {e}", file=sys.stderr)
        if not os.environ.get("DRY_RUN"):
            telegram.send(f"⚠️ 이탈리아어 생성 실패: {_esc(str(e))}")
        return 1

    # 초급 단어·문장 → 초급 퀴즈 → 중급 … 순서로 보낸다. 번호는 단어·퀴즈 모두 이어서 센다.
    dry = bool(os.environ.get("DRY_RUN"))
    n = 1
    for lv in LEVELS:
        lq = [q for q in quiz if q["lv"] == lv]
        msg = format_level(lv, words, sents, first=n, header=(lv == LEVELS[0]))
        if dry:
            print(msg, end="\n\n")
            print(format_quiz_text(lq, start=n, title=f"🧩 {LEVEL_ICON[lv]} {lv} 퀴즈 {len(lq)}문제"), end="\n\n")
        else:
            if not telegram.send(msg):
                return 1
            send_quiz(lq, lv, start=n)
        n += sum(1 for w in words if w["lv"] == lv)
    if dry:
        return 0

    save_history(history + [w["it"] for w in words])
    print(f"[italian] 완료, 누적 {len(history) + len(words)}개 단어")
    return 0


if __name__ == "__main__":
    sys.exit(main())
