"""Run the DEMO_SCRIPT conversation against a running instance (browser simulator channel).

Usage: python3 -u scripts/demo_transcript_check.py [ws://127.0.0.1:8000/simulator/ws]

Frame order per turn on /simulator/ws: user (echo+masked), turn (intent/citations/facts),
then token frames until last=True (or an end frame). Prints the full spoken reply per line.
"""
import asyncio
import json
import sys

import websockets

LINES = [
    "손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데, 보고해야 하나요?",
    "잠깐만요, 의심거래보고는 금액 기준이 있나요?",
    "계좌번호가 110-123-456789이고 고객 연락처는 010-1234-5678인데, 이거 남나요?",
    "그리고 오늘 점심 뭐 먹을까요?",
]


async def turn(ws, payload, label):
    await ws.send(json.dumps(payload))
    echo, meta, reply, ended = None, {}, [], False
    while True:
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
        kind = msg.get("kind")
        if kind == "user":
            echo = msg
        elif kind == "turn":
            meta = msg
        elif kind == "token":
            reply.append(msg.get("token", ""))
            if msg.get("last") and meta:
                break
        elif kind == "end":
            ended = True
            break
        elif kind == "language":
            meta.setdefault("language", msg.get("tts"))
    print(label)
    if echo:
        print("  heard:", echo.get("text"))
        if echo.get("masked"):
            print("  MASKED:", [(m.get("kind"), m.get("value") or m.get("masked")) for m in echo["masked"]])
    print("  AGENT>", "".join(reply).strip())
    print("  intent:", meta.get("intent"), "| citations:", meta.get("citations"), "| ended:", ended)
    print()
    return ended


async def main(url):
    async with websockets.connect(url) as ws:
        greeting = json.loads(await ws.recv())
        print("AGENT>", greeting.get("text"))
        print()
        for line in LINES:
            if await turn(ws, {"type": "user", "text": line}, "CALLER> " + line):
                break
        await turn(ws, {"type": "dtmf", "digit": "1"}, "CALLER> [DTMF 1]")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:8123/simulator/ws"))
