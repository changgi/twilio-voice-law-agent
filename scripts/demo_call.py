#!/usr/bin/env python3
"""Run a scripted call through the real agent and print the transcript.

    python3 scripts/demo_call.py                # Korean scenario
    python3 scripts/demo_call.py --english      # judge-style English call
    python3 scripts/demo_call.py --json         # machine-readable turns

No Twilio account, no API key, no network: this is the same code path the
WebSocket uses, minus TTS.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import privacy  # noqa: E402
from app.agent import CallState, ComplianceAgent  # noqa: E402
from app.config import Settings  # noqa: E402

KO_SCRIPT = [
    "여보세요? 손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?",
    "근거 조문이 뭐예요?",
    "요약해 줘",
    "상담원 연결해 주세요",
]

EN_SCRIPT = [
    "Hi, a customer deposited 27 million won in cash, split into three parts today. What do I have to report?",
    "Which article says that?",
    "Thank you, goodbye.",
]


async def run(script, english: bool) -> list[dict]:
    settings = Settings(llm_enabled=False,
                        language="en-US" if english else "ko-KR")
    agent = ComplianceAgent(settings)
    state = CallState(call_sid="DEMO", language=settings.language)
    log: list[dict] = []
    for line in script:
        masked = privacy.mask(line)
        started = time.perf_counter()
        turn = await agent.respond(state, masked.text)
        elapsed = (time.perf_counter() - started) * 1000
        log.append({
            "caller": masked.text,
            "masked": [f.as_dict() for f in masked.findings],
            "agent": turn.segments,
            "intent": turn.intent,
            "citations": turn.citations,
            "verdicts": [v["label"] for v in turn.verdicts],
            "summary": turn.summary,
            "elapsed_ms": round(elapsed, 1),
        })
    return log


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--english", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    script = EN_SCRIPT if args.english else KO_SCRIPT
    log = asyncio.run(run(script, args.english))
    if args.json:
        print(json.dumps(log, ensure_ascii=False, indent=2))
        return

    print("=" * 78)
    print(" 통화 감독관 — scripted call")
    print("=" * 78)
    for i, turn in enumerate(log, 1):
        print(f"\n[{i}] CALLER  {turn['caller']}")
        if turn["masked"]:
            print(f"     masked  {', '.join(m['kind'] for m in turn['masked'])} "
                  f"({', '.join(m['shape'] for m in turn['masked'])})")
        print(f"     AGENT   ({turn['intent']}, {turn['elapsed_ms']} ms)")
        for seg in turn["agent"]:
            print("       · " + seg.replace("\n", "\n         "))
        if turn["citations"]:
            print("     cite    " + ", ".join(turn["citations"]))
    print("\n" + "=" * 78)


if __name__ == "__main__":
    main()
