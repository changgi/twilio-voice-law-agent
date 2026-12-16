#!/usr/bin/env python3
"""Fetch the test call's recording from Twilio (metadata + audio file).

    TWILIO_ACCOUNT_SID="$TWILIO_ACCOUNT_SID" TWILIO_AUTH_TOKEN="$TWILIO_AUTH_TOKEN" \
        python3 scripts/fetch_recording.py --out ~/recordings

    # a specific call (the CallSid is in the /recording-status event on /stats)
    python3 scripts/fetch_recording.py --call-sid CAxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

What it does:

1. lists the most recent recordings (or the recordings of one call) through the
   Recordings resource;
2. prints SID, status, duration, channel count and creation time;
3. downloads the newest completed recording as ``.mp3`` (or ``.wav`` with
   ``--format wav``) to ``--out`` and checks the file size against the
   ``Content-Length`` Twilio reported.

The audio is the user's own test call; the auth token is read from the
environment only and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List

import httpx

API = "https://api.twilio.com/2010-04-01"


def _auth() -> tuple[str, str]:
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    if not sid or not token:
        sys.exit("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN must be set in the environment")
    if not sid.startswith("AC") or len(sid) != 34:
        sys.exit("TWILIO_ACCOUNT_SID does not look like an Account SID (AC + 32 hex)")
    return sid, token


def list_recordings(client: httpx.Client, sid: str, call_sid: str | None) -> List[Dict[str, Any]]:
    if call_sid:
        url = f"{API}/Accounts/{sid}/Calls/{call_sid}/Recordings.json"
    else:
        url = f"{API}/Accounts/{sid}/Recordings.json"
    resp = client.get(url, params={"PageSize": 20})
    resp.raise_for_status()
    return resp.json().get("recordings", [])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--call-sid", default=None, help="only this call's recordings")
    parser.add_argument("--out", default="recordings", help="directory for the audio file")
    parser.add_argument("--format", choices=["mp3", "wav"], default="mp3")
    parser.add_argument("--no-download", action="store_true", help="metadata only")
    args = parser.parse_args()

    sid, token = _auth()
    auth = (sid, token)

    with httpx.Client(auth=auth, timeout=60.0, follow_redirects=True) as client:
        recordings = list_recordings(client, sid, args.call_sid)
        if not recordings:
            print(json.dumps({"ok": False, "reason": "no recordings on this account/call",
                              "call_sid": args.call_sid}, ensure_ascii=False))
            return 2

        rows = [{
            "sid": r.get("sid"),
            "call_sid": r.get("call_sid"),
            "status": r.get("status"),
            "duration_s": r.get("duration"),
            "channels": r.get("channels"),
            "source": r.get("source"),
            "date_created": r.get("date_created"),
            "uri": r.get("uri"),
        } for r in recordings]
        print(json.dumps({"ok": True, "count": len(rows), "recordings": rows},
                         ensure_ascii=False, indent=2))

        completed = [r for r in recordings if r.get("status") == "completed"]
        if args.no_download or not completed:
            return 0 if completed else 2

        newest = sorted(completed, key=lambda r: r.get("date_created") or "", reverse=True)[0]
        media_uri = str(newest.get("uri", "")).replace(".json", f".{args.format}")
        if not media_uri:
            print("recording has no media uri", file=sys.stderr)
            return 2
        os.makedirs(args.out, exist_ok=True)
        target_dir = args.out
        target = os.path.join(target_dir, f"call-{newest.get('call_sid')}-{newest.get('sid')}.{args.format}")

        with client.stream("GET", f"https://api.twilio.com{media_uri}") as resp:
            resp.raise_for_status()
            expected = int(resp.headers.get("content-length") or 0)
            written = 0
            with open(target, "wb") as fh:
                for chunk in resp.iter_bytes():
                    fh.write(chunk)
                    written += len(chunk)

        ok = expected == 0 or written == expected
        print(json.dumps({
            "ok": ok,
            "saved": target,
            "bytes": written,
            "expected_bytes": expected,
            "duration_s": newest.get("duration"),
            "channels": newest.get("channels"),
        }, ensure_ascii=False))
        return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
