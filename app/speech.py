"""Money as a Korean TTS engine should hear it.

The rule engine writes amounts the way a contract reads them — ``2,700만 원``,
``27,000,000원``.  That is fine on screen, but a speech engine gets those digit
groups wrong often enough to be heard as a different number: on the live line a
caller heard the CTR threshold ``1천만원`` come back as "10,000만원", and the
comma inside ``2,700만 원`` is read as a separator rather than a thousand mark.

So everything that is *spoken* passes through :func:`normalize_for_speech`
first, which rewrites every Korean amount expression into Hangul numerals
(``2,700만 원`` -> ``이천칠백만 원``, ``1,000만 원`` -> ``천만 원``,
``27,000,000원`` -> ``이천칠백만 원``).  Digits that are *not* money — article
numbers (``제4조의2``), day counts (``30일``), dates — are left alone, because
Korean TTS already reads those correctly and rewriting them would corrupt
citations.

The display text is untouched: the transcript, the simulator's metadata and the
HTTP responses keep the compact numeric form.

Two more shaping steps run on everything that is spoken, in this order:

1. :func:`normalize_for_speech` — digits to Hangul numerals (above).
2. :func:`verticalize` — the vertical ("세로") breath: a short pause after every
   clause comma.  Korean speech read without those gaps flows sideways: a
   caller hears one stream and has no time to weigh a figure before the next
   arrives.  The rule comes from the way an announcer teaches it — speak
   vertically, press each word down, leave a little air between the phrases —
   and it is applied where the ear can hear it: after a clause, around a
   figure, and between sentences.
"""

from __future__ import annotations

import re
from typing import Optional

# ---------------------------------------------------------------------------
# Numbers -> Hangul
# ---------------------------------------------------------------------------

_DIGITS = ("영", "일", "이", "삼", "사", "오", "육", "칠", "팔", "구")
_SMALL_UNITS = ((1000, "천"), (100, "백"), (10, "십"))
_BIG_UNITS = ((10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만"))


def sino(n: int) -> str:
    """1 .. 9999 as a Korean speaker reads it (1500 -> 천오백)."""
    if n <= 0 or n > 9999:
        raise ValueError(f"sino() takes 1..9999, got {n}")
    out = []
    for value, name in _SMALL_UNITS:
        q, n = divmod(n, value)
        if q:
            out.append((_DIGITS[q] if q > 1 else "") + name)
    if n:
        out.append(_DIGITS[n])
    return "".join(out)


def sino_number(n: int) -> str:
    """Any non-negative integer as Hangul (27_000_000 -> 이천칠백만)."""
    if n < 0:
        raise ValueError("amounts are not negative")
    if n == 0:
        return _DIGITS[0]
    parts = []
    for value, name in _BIG_UNITS:
        q, n = divmod(n, value)
        if not q:
            continue
        # "만 원" is said without 일, "일억" keeps it.
        if name == "만" and q == 1 and not parts:
            parts.append("만")
        else:
            parts.append(sino(q) + name)
    if n:
        parts.append(sino(n))
    return " ".join(parts)


def won_words(n: int) -> str:
    """An amount in won, as Hangul numerals (10_000_000 -> 천만 원)."""
    return sino_number(n) + " 원"


# ---------------------------------------------------------------------------
# Normalisation of a sentence
# ---------------------------------------------------------------------------

_UNIT_CHARS = "십백천만억조"
_MULT = {"십": 10, "백": 100, "천": 1000, "만": 10 ** 4, "억": 10 ** 8, "조": 10 ** 12}

# A Korean amount expression built from digits and unit words: 1,000만 / 1억2천만
# / 27,000,000.  It only counts when a 원 follows, so article numbers
# ("제4조의2") and day counts ("30일") are never rewritten.
_AMOUNT_BEFORE_WON = re.compile(
    r"(?<![\d,])(?P<expr>\d[\d,]*(?:\s*[십백천만억조])*(?:\s*\d+(?:\s*[십백천만억조])*)*)"
    r"(?=\s*원)"
)
# Any other comma-grouped number is a display amount that slipped through.
_COMMA_NUMBER = re.compile(r"(?<![\d,])(?P<num>\d{1,3}(?:,\d{3})+)(?![\d,])(?!\s*[A-Za-z])")

_HANGUL = re.compile(r"[가-힣]")


def _parse_expr(expr: str) -> Optional[int]:
    """'1억2천만' -> 120000000.  None when it is not a clean expression."""
    total = section = 0
    cur: Optional[int] = None
    for ch in expr.replace(",", "").replace(" ", ""):
        if ch.isdigit():
            cur = (cur or 0) * 10 + int(ch)
        elif ch in _MULT:
            mult = _MULT[ch]
            if mult >= 10 ** 4:          # 만 / 억 / 조
                section += cur or 0
                total += (section or 1) * mult
                section = 0
            else:                        # 십 / 백 / 천
                section += (1 if cur is None else cur) * mult
            cur = None
        else:
            return None
    return total + section + (cur or 0)


def _rewrite_amount(match: "re.Match[str]") -> str:
    expr = match.group("expr")
    value = _parse_expr(expr)
    if value is None:
        return expr
    return sino_number(value)


def _rewrite_number(match: "re.Match[str]") -> str:
    return sino_number(int(match.group("num").replace(",", "")))


def normalize_for_speech(text: str) -> str:
    """Rewrite every money expression in *text* into Hangul numerals.

    English sentences are returned untouched — an English TTS reads
    ``27,000,000 won`` correctly and Hangul numerals would derail it.
    """
    if not text or not _HANGUL.search(text):
        return text
    out = _AMOUNT_BEFORE_WON.sub(_rewrite_amount, text)
    out = _COMMA_NUMBER.sub(_rewrite_number, out)
    return out


# ---------------------------------------------------------------------------
# The vertical breath ("세로 발화")
# ---------------------------------------------------------------------------
#
# Speaking in a straight line is what makes a phone agent sound like a machine
# reading a paragraph: the caller gets one long ribbon of sound and has to hold
# a figure, a deadline and an article number in their head at the same time.
# The announcer's rule is the opposite — press each phrase down, leave a short
# gap, let the words land one at a time.
#
# On this line that gap has to be asked for explicitly.  Korean TTS gives a
# comma about 150 ms, which is not enough to separate two duties in a report
# answer, so a clause comma is followed by an SSML ``<break/>`` and the pause
# doubles.  ConversationRelay passes SSML inside a ``text`` token through to the
# TTS provider (Twilio documents this; Google and Amazon support ``<break>``,
# ElevenLabs v3/v4 do not), so the depth of the pause depends on the provider:
# with a provider that has no SSML the text is left exactly as it was and only
# the sentence-per-frame gap remains.
#
# What is *not* touched: a comma that is a thousands separator (``1,025권``), the
# inside of a citation (``특정금융정보법 제4조의2``), an amount already rewritten
# to Hangul (``이천칠백만 원``), and English, where the punctuation already reads
# as a pause.  Those are the strings a caller checks the answer against, so a
# pause may never split them.

BREATH_MS = 240        # after a clause comma: the ear catches up

#: Providers that accept SSML inside a ``text`` token.
_SSML_PROVIDERS = {"google", "amazon"}

_BREAK_TAG = re.compile(r"<break\b[^>]*>")


def supports_ssml(provider: str) -> bool:
    """Whether this TTS provider reads SSML passed inside a token."""
    return (provider or "").strip().lower() in _SSML_PROVIDERS


def _breath_points(text: str) -> list:
    """Indexes where the speaker takes air — a comma or full stop between words.

    Three things are never a breath point: a thousands separator (``1,025``),
    punctuation inside a word (``제4조의2``, ``3.5``), and the closing stop at the
    end of the sentence (the frame boundary already ends the answer there).
    """
    marks = []
    for i, ch in enumerate(text):
        if ch not in ",，。.!?":
            continue
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if prev.isdigit() and nxt.isdigit():
            continue          # 1,025 / 27,000,000: a thousands mark, not a stop
        if nxt not in (" ", "\t", "\n"):
            continue          # 제4조의2 / 3.5: punctuation inside a word
        if not text[i + 1:].strip():
            continue          # nothing after it but spaces: the frame already ends here
        marks.append(i)
    return marks


def verticalize(text: str, *, ssml: bool = True,
                breath_ms: int = BREATH_MS) -> str:
    """Speak it vertically: a pause after each clause, not one long ribbon.

    Returns *text* unchanged when there is nothing to breathe (no clause comma,
    no Hangul) or when the caller's provider has no SSML — every branch is
    idempotent, so calling it twice never doubles a pause.
    """
    if not text or not _HANGUL.search(text):
        return text
    if not ssml or _BREAK_TAG.search(text):
        return text
    marks = _breath_points(text)
    if not marks:
        return text
    tag = f'<break time="{int(breath_ms)}ms"/>'
    out = []
    last = 0
    for i in marks:
        out.append(text[last:i + 1])     # keep the comma: the TTS gives it its own fall
        out.append(" " + tag)            # the gap sits where the comma already is
        last = i + 1
    out.append(text[last:])
    return "".join(out)


def strip_breaks(text: str) -> str:
    """The same sentence without the pause tags — for screens and the browser."""
    return re.sub(r"[ \t]{2,}", " ", _BREAK_TAG.sub("", text or "")).strip()


def strip_leading_breaks(text: str) -> str:
    """A frame that starts on a pause would open with silence; drop that tag."""
    return re.sub(r"^(\s*<break\b[^>]*>\s*)+", "", text or "")


def spoken_chars(text: str) -> int:
    """Characters the TTS actually reads (pause tags do not take time to say)."""
    return len(re.sub(r"\s+", "", strip_breaks(text)))


def breath_count(text: str) -> int:
    """How many pauses a token asks for."""
    return len(_BREAK_TAG.findall(text or ""))


def breath_seconds(text: str) -> float:
    """How long the pauses inside *text* add to the audio."""
    total = 0.0
    for tag in _BREAK_TAG.findall(text or ""):
        m = re.search(r'time="(\d+)ms"', tag)
        total += int(m.group(1)) / 1000 if m else BREATH_MS / 1000
    return total


# ---------------------------------------------------------------------------
# The last line of every answer
# ---------------------------------------------------------------------------

_TERMINAL = ".!?。"
_DANGLING = " ,·—-:;/"


def close_sentence(text: str) -> str:
    """Make the last thing the caller hears a finished sentence.

    An answer that stops in the middle of a clause is heard as the line
    dropping rather than as the end of the answer: on the third live call the
    closing menu arrived as "지금까지 내용이 필요하시면".  Templates already end on a
    full stop, so this is the guard that keeps a comma, a dash or a trailing
    ``…`` from being spoken as the end of the call.
    """
    t = (text or "").rstrip()
    if not t:
        return t
    if t.endswith("…"):
        t = t[:-1].rstrip(" ,·—-:;/") + "."
        return t
    if t[-1] in _TERMINAL:
        return t
    core = t.rstrip(_DANGLING)
    if not core:
        return t
    if core[-1] in _TERMINAL:
        return core
    return core + "."
