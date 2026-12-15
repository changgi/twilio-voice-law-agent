"""Twilio ConversationRelay WebSocket message protocol.

Reference: https://www.twilio.com/docs/voice/conversationrelay/websocket-messages

Inbound (from Twilio)  : setup, prompt, dtmf, interrupt, info, error
Outbound (to Twilio)   : text, play, sendDigits, language, config, hints, end

Everything that leaves this module is validated the way ConversationRelay
validates it, so an unknown field can never be sent silently: Twilio answers
an unknown field with error 64107 and drops the message.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

INBOUND_TYPES = {"setup", "prompt", "dtmf", "interrupt", "info", "error"}
OUTBOUND_TYPES = {"text", "play", "sendDigits", "language", "config", "hints", "end"}

_DIGITS_RE = re.compile(r"^[0-9w#*]+$")
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


class ProtocolError(ValueError):
    """A message that ConversationRelay would reject (error 64107/64101)."""


# --------------------------------------------------------------------------
# Inbound
# --------------------------------------------------------------------------

def parse_inbound(raw: Any) -> Dict[str, Any]:
    """Parse and validate one inbound message from Twilio."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        raise ProtocolError("inbound message must be a JSON string")
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(msg, dict):
        raise ProtocolError("inbound message must be a JSON object")

    kind = msg.get("type")
    if kind not in INBOUND_TYPES:
        raise ProtocolError(f"unsupported inbound type: {kind!r}")

    if kind == "setup":
        if not isinstance(msg.get("sessionId"), str) or not msg.get("sessionId"):
            raise ProtocolError("setup message requires sessionId")
        msg.setdefault("customParameters", {})
        if not isinstance(msg["customParameters"], dict):
            raise ProtocolError("setup.customParameters must be an object")
    elif kind == "prompt":
        if not isinstance(msg.get("voicePrompt"), str):
            raise ProtocolError("prompt message requires voicePrompt string")
        if not isinstance(msg.get("last"), bool):
            # Twilio always sends a boolean; accept "true"/"false" defensively.
            if str(msg.get("last", "")).lower() in {"true", "false"}:
                msg["last"] = str(msg["last"]).lower() == "true"
            else:
                raise ProtocolError("prompt message requires boolean last")
    elif kind == "dtmf":
        if not isinstance(msg.get("digit"), str) or len(msg["digit"]) != 1 \
                or _DIGITS_RE.match(msg["digit"]) is None:
            raise ProtocolError("dtmf message requires a single 0-9w#* digit")
    elif kind == "interrupt":
        if msg.get("utteranceUntilInterrupt") is None:
            msg["utteranceUntilInterrupt"] = ""
    elif kind == "info":
        if not isinstance(msg.get("name"), str):
            raise ProtocolError("info message requires name")
    elif kind == "error":
        if not isinstance(msg.get("description"), str):
            raise ProtocolError("error message requires description")
    return msg


# --------------------------------------------------------------------------
# Outbound builders
# --------------------------------------------------------------------------

def _bool(value: Optional[bool]) -> Optional[bool]:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ProtocolError("boolean field expected")
    return value


def _drop_none(msg: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in msg.items() if v is not None}


def text(token: str, last: bool = False, *, lang: Optional[str] = None,
         interruptible: Optional[bool] = None,
         preemptible: Optional[bool] = None) -> Dict[str, Any]:
    """A text token; ConversationRelay speaks it with its TTS provider."""
    if token is None:
        raise ProtocolError("text token cannot be None")
    if not isinstance(token, str):
        raise ProtocolError("text token must be a string")
    if lang is not None and _LANG_RE.match(lang) is None:
        raise ProtocolError(f"invalid BCP-47 language tag: {lang!r}")
    return _drop_none({
        "type": "text",
        "token": token,
        "last": bool(last),
        "lang": lang,
        "interruptible": _bool(interruptible),
        "preemptible": _bool(preemptible),
    })


def play(source: str, *, loop: Optional[int] = None, preemptible: Optional[bool] = None,
         interruptible: Optional[bool] = None) -> Dict[str, Any]:
    if not isinstance(source, str) or not source.startswith(("http://", "https://")):
        raise ProtocolError("play.source must be an absolute http(s) URL")
    if loop is not None and (not isinstance(loop, int) or loop < 0):
        raise ProtocolError("play.loop must be a non-negative integer")
    return _drop_none({
        "type": "play", "source": source, "loop": loop,
        "preemptible": _bool(preemptible), "interruptible": _bool(interruptible),
    })


def send_digits(digits: str) -> Dict[str, Any]:
    if not isinstance(digits, str) or not digits:
        raise ProtocolError("sendDigits.digits cannot be empty")
    if _DIGITS_RE.match(digits) is None:
        raise ProtocolError("sendDigits.digits allows only 0-9 w # *")
    return {"type": "sendDigits", "digits": digits}


def language(*, tts_language: Optional[str] = None,
             transcription_language: Optional[str] = None,
             hints: Optional[str] = None) -> Dict[str, Any]:
    if tts_language is None and transcription_language is None:
        raise ProtocolError("language message needs ttsLanguage or transcriptionLanguage")
    for tag in (tts_language, transcription_language):
        if tag is not None and _LANG_RE.match(tag) is None:
            raise ProtocolError(f"invalid language tag: {tag!r}")
    if hints is not None and transcription_language is None:
        raise ProtocolError("hints requires transcriptionLanguage")
    return _drop_none({
        "type": "language",
        "ttsLanguage": tts_language,
        "transcriptionLanguage": transcription_language,
        "hints": hints,
    })


def hints(value: str) -> Dict[str, Any]:
    if not isinstance(value, str):
        raise ProtocolError("hints must be a string")
    return {"type": "hints", "hints": value}


def config(*, session: Optional[Dict[str, Any]] = None,
           language_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not session and not language_cfg:
        raise ProtocolError("config message needs a session or language setting")
    return _drop_none({"type": "config", "session": session, "language": language_cfg})


def end(handoff: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """End the ConversationRelay session; ``handoff`` goes back to the action URL.

    handoffData must be a *string*; we JSON-encode it here. Never put PCI or
    personal data in it — Twilio does not treat that field as sensitive.
    """
    msg: Dict[str, Any] = {"type": "end"}
    if handoff is not None:
        if not isinstance(handoff, dict):
            raise ProtocolError("handoff must be a mapping")
        msg["handoffData"] = json.dumps(handoff, ensure_ascii=False)
    return msg


ALLOWED_FIELDS = {
    "text": {"type", "token", "last", "lang", "interruptible", "preemptible"},
    "play": {"type", "source", "loop", "preemptible", "interruptible"},
    "sendDigits": {"type", "digits"},
    "language": {"type", "ttsLanguage", "transcriptionLanguage", "hints",
                 "ttsProvider", "voice", "transcriptionProvider", "speechModel"},
    "config": {"type", "session", "language"},
    "hints": {"type", "hints"},
    "end": {"type", "handoffData"},
}


def validate_outbound(msg: Dict[str, Any]) -> Dict[str, Any]:
    """Mirror ConversationRelay's validation so nothing invalid is sent."""
    if not isinstance(msg, dict):
        raise ProtocolError("outbound message must be an object")
    kind = msg.get("type")
    if kind not in OUTBOUND_TYPES:
        raise ProtocolError(f"unsupported outbound type: {kind!r}")
    unknown = set(msg) - ALLOWED_FIELDS[kind]
    if unknown:
        raise ProtocolError(f"unexpected fields for {kind}: {sorted(unknown)}")
    if kind == "text":
        if msg.get("token") is None:
            raise ProtocolError("text.token is required")
        if not isinstance(msg.get("last", False), bool):
            raise ProtocolError("text.last must be a boolean")
        for key in ("interruptible", "preemptible"):
            if key in msg and not isinstance(msg[key], bool):
                raise ProtocolError(f"text.{key} must be a boolean")
        if "lang" in msg and _LANG_RE.match(str(msg["lang"])) is None:
            raise ProtocolError("invalid lang tag")
    elif kind == "play":
        if not str(msg.get("source", "")).startswith(("http://", "https://")):
            raise ProtocolError("play.source must be an http(s) URL")
    elif kind == "sendDigits":
        if _DIGITS_RE.match(str(msg.get("digits", ""))) is None:
            raise ProtocolError("invalid digits")
    elif kind == "language":
        if not msg.get("ttsLanguage") and not msg.get("transcriptionLanguage"):
            raise ProtocolError("language needs a language tag")
    elif kind == "config":
        if not msg.get("session") and not msg.get("language"):
            raise ProtocolError("config needs session or language")
    elif kind == "end":
        if "handoffData" in msg and not isinstance(msg["handoffData"], str):
            raise ProtocolError("handoffData must be a JSON-encoded string")
    return msg


def dumps(msg: Dict[str, Any]) -> str:
    return json.dumps(validate_outbound(msg), ensure_ascii=False)
