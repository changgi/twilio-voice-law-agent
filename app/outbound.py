"""Outbound-call trigger ("hosted link" requirement).

Judges can either dial the project phone number or press a hosted button that
makes the agent call them.  The button is password protected (the hackathon
rules allow a login wall as long as credentials are supplied), and the Twilio
credentials stay on the server.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import httpx

TWILIO_API = "https://api.twilio.com/2010-04-01"


@dataclass
class CallResult:
    ok: bool
    sid: Optional[str] = None
    status: Optional[str] = None
    detail: str = ""


async def place_outbound_call(*, account_sid: str, auth_token: str, from_number: str,
                              to_number: str, twiml_url: str,
                              client: Optional[httpx.AsyncClient] = None,
                              timeout: float = 12.0) -> CallResult:
    if not (account_sid and auth_token and from_number):
        return CallResult(False, detail="twilio_credentials_missing")
    if not to_number.startswith("+"):
        return CallResult(False, detail="to_number_must_be_e164")
    payload = {
        "To": to_number,
        "From": from_number,
        "Url": twiml_url,
        "Method": "POST",
        "Timeout": "25",
    }
    owns = client is None
    client = client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await client.post(
            f"{TWILIO_API}/Accounts/{account_sid}/Calls.json",
            auth=(account_sid, auth_token),
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    except httpx.HTTPError as exc:
        return CallResult(False, detail=f"network_error:{type(exc).__name__}")
    finally:
        if owns:
            await client.aclose()

    if response.status_code >= 400:
        detail: Any = response.text[:300]
        return CallResult(False, detail=f"twilio_error:{response.status_code}:{detail}")
    data = response.json()
    return CallResult(True, sid=data.get("sid"), status=data.get("status"),
                      detail="queued")


def twiml_url_for(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/twiml"
