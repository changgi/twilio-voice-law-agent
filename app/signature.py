"""Twilio request signature validation.

Twilio signs the webhook (and the WebSocket handshake) with
``X-Twilio-Signature``: base64(HMAC-SHA1(auth_token, url + sorted form fields)).
An unsigned or wrongly signed request must not be able to make the agent talk
(and, for the outbound trigger, must not be able to place calls).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Mapping, Optional


def expected_signature(auth_token: str, url: str,
                       params: Optional[Mapping[str, str]] = None) -> str:
    data = url
    if params:
        for key in sorted(params):
            value = params[key]
            data += key + (value if isinstance(value, str) else str(value))
    digest = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("utf-8")


def validate(auth_token: str, url: str, params: Optional[Mapping[str, str]],
             signature: Optional[str]) -> bool:
    if not auth_token:
        return False
    if not signature:
        return False
    return hmac.compare_digest(expected_signature(auth_token, url, params), signature)
