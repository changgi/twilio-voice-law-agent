#!/usr/bin/env python3
"""Check the deployed service the way Twilio reaches it.

    TWILIO_AUTH_TOKEN="$TWILIO_AUTH_TOKEN" python3 scripts/live_ws_check.py
    python3 scripts/live_ws_check.py --base https://twilio-voice-law-agent.onrender.com

Reads the auth token from the environment only (never prints it) and:

1. ``GET /health``                     — liveness and the ws url it advertises
2. ``POST /twiml`` unsigned            — must be rejected with 403
3. ``POST /twiml`` signed              — must return the ConversationRelay TwiML
4. ``wss://…/ws`` signed handshake     — must stay connected
5. the two turns from the second live call, printed frame by frame
6. ``GET /stats``                      — aggregate counters, no caller data

With ``--no-signature`` the signature steps are skipped (a local instance with
``REQUIRE_SIGNATURE=false``).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import sys
from typing import Dict, List, Optional

import httpx
import websockets

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TURNS = [
    ("가상자산 현금화 + 해외 송금",
     "어제 가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데, "
     "이것도 특금법 보고 대상인가요?"),
    ("후속: 금액 기준 문의",
     "그럼 천만 원 기준은 어떻게 되나요?"),
]


def signature(token: str, url: str, params: Optional[Dict[str, str]] = None) -> str:
    data = url
    if params:
        for key in sorted(params):
            data += key + params[key]
    digest = hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


async def ws_turn(ws, text: str, timeout: float = 60.0) -> List[str]:
    """Send one prompt; collect the TTS frames until ``last``."""
    await ws.send(json.dumps({"type": "prompt", "last": True, "voicePrompt": text}))
    frames: List[str] = []
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "text":
            frames.append(msg.get("token", ""))
            if msg.get("last"):
                break
        elif kind == "end":
            break
    return frames


async def run(base: str, token: str) -> int:
    https = base.replace("http://", "https://") if base.startswith("https://") else base
    wss = ("wss://" if https.startswith("https://") else "ws://") + https.split("://", 1)[1] + "/ws"
    failures: List[str] = []

    async with httpx.AsyncClient(timeout=60.0) as client:
        health = await client.get(f"{https}/health")
        print(f"GET  /health                → {health.status_code} {health.text[:160]}")
        if health.status_code != 200:
            return 1

        if token:
            unsigned = await client.post(f"{https}/twiml", data={"CallSid": "CAunsigned",
                                                                 "From": "+10000000000"})
            print(f"POST /twiml  (unsigned)     → {unsigned.status_code} {unsigned.text[:80]}")
            if unsigned.status_code != 403:
                failures.append("unsigned /twiml was not rejected with 403")

            params = {"CallSid": "CAsigned", "AccountSid": "ACsigned", "From": "+10000000000",
                      "To": "+16502522401", "CallStatus": "ringing", "Direction": "inbound"}
            signed = await client.post(f"{https}/twiml", data=params,
                                       headers={"X-Twilio-Signature": signature(token, f"{https}/twiml", params)})
            print(f"POST /twiml  (signed)       → {signed.status_code} "
                  f"{'ConversationRelay' if 'ConversationRelay' in signed.text else signed.text[:120]}")
            if signed.status_code != 200 or "ConversationRelay" not in signed.text:
                failures.append("signed /twiml did not return ConversationRelay TwiML")
            for attr in ("language=\"ko-KR\"", "interruptible=", "dtmfDetection=\"true\""):
                print(f"     TwiML {attr:<28} {'ok' if attr in signed.text else 'MISSING'}")
        else:
            print("POST /twiml                 → skipped (no TWILIO_AUTH_TOKEN)")
            wss = https.replace("https://", "wss://").replace("http://", "ws://") + "/ws"

        headers = {"X-Twilio-Signature": signature(token, wss)} if token else {}
        try:
            async with websockets.connect(wss, additional_headers=headers, open_timeout=60) as ws:
                await ws.send(json.dumps({"type": "setup", "sessionId": "LIVE1", "callSid": "CA-live-1",
                                          "customParameters": {"tenant": "live-check"}}))
                for label, text in TURNS:
                    frames = await ws_turn(ws, text)
                    spoken = "".join(frames).strip()
                    print(f"\n[{label}]")
                    print(f"CALLER> {text}")
                    print(f"AGENT > ({len(frames)} frames, {len(spoken)} chars)")
                    for i, frame in enumerate(frames, 1):
                        print(f"   frame {i:>2}: {frame.strip()}")
                    if re.search(r"\d,\d{3}", spoken):
                        failures.append(f"comma digit group in answer to: {text}")
                    if "이천이백" in spoken or "2,200" in spoken:
                        failures.append(f"amount over-summed to 2,200 in answer to: {text}")
                    if len(spoken) < 200:
                        failures.append(f"answer too short ({len(spoken)} chars) for: {text}")
                # DTMF 1 -> spoken summary, proves the menu still works
                await ws.send(json.dumps({"type": "dtmf", "digit": "1"}))
                frames = []
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=60)
                    msg = json.loads(raw)
                    if msg.get("type") == "text":
                        frames.append(msg.get("token", ""))
                        if msg.get("last"):
                            break
                    elif msg.get("type") == "end":
                        break
                summary = "".join(frames).strip()
                print(f"\nCALLER> [DTMF 1]")
                print(f"AGENT > {summary}")
                if "천이백만 원" not in summary:
                    failures.append("DTMF summary lost the transaction amount")
        except Exception as exc:  # noqa: BLE001 - report what stopped the check
            failures.append(f"websocket check failed: {type(exc).__name__}: {exc}")

        stats = await client.get(f"{https}/stats")
        print(f"\nGET  /stats                 → {stats.status_code} {json.dumps(stats.json(), ensure_ascii=False)[:400]}")

    print("\n" + ("FAIL: " + "; ".join(failures) if failures else "PASS: every live check held"))
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://twilio-voice-law-agent.onrender.com")
    args = parser.parse_args()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    if token:
        print("auth token: present (read from the environment, not printed)")
    return asyncio.run(run(args.base, token))


if __name__ == "__main__":
    raise SystemExit(main())
