"""TwiML for the inbound leg.

``<Connect><ConversationRelay>`` hands the audio to Twilio (STT/TTS/turn-taking)
and opens a WebSocket to this service.  Attributes are set so the call survives
an argument: reconnect on, DTMF on, Korean hints for the domain vocabulary.
"""

from __future__ import annotations

from typing import Mapping, Optional, Sequence
from xml.sax.saxutils import escape, quoteattr

DEFAULT_HINTS = (
    "의심거래보고,고액현금거래,고객확인,강화된고객확인,특정금융정보법,"
    "가상자산,대포통장,지급정지,해외송금,분할,제한대상자,CTR,STR,CDD"
)


def build_twiml(
    *,
    wss_url: str,
    welcome_greeting: str,
    language: str = "ko-KR",
    tts_provider: str = "Google",
    voice: Optional[str] = None,
    transcription_provider: str = "Deepgram",
    speech_model: Optional[str] = None,
    speech_timeout_ms: int = 900,
    dtmf_detection: bool = True,
    interruptible: str = "any",
    hints: str = DEFAULT_HINTS,
    reconnect: bool = True,
    parameters: Optional[Mapping[str, str]] = None,
    events: Sequence[str] = (),
) -> str:
    if not wss_url.startswith("wss://"):
        raise ValueError("ConversationRelay url must start with wss://")

    attrs = [
        ("url", wss_url),
        ("language", language),
        ("ttsProvider", tts_provider),
        ("transcriptionProvider", transcription_provider),
        ("speechTimeout", str(int(speech_timeout_ms))),
        ("interruptible", interruptible),
        ("dtmfDetection", "true" if dtmf_detection else "false"),
        ("hints", hints),
        ("welcomeGreeting", welcome_greeting),
        ("welcomeGreetingInterruptible", "any"),
    ]
    if voice:
        attrs.append(("voice", voice))
    if speech_model:
        attrs.append(("speechModel", speech_model))
    if reconnect:
        attrs.append(("applicationReconnect", "true"))
    if events:
        attrs.append(("events", ",".join(events)))

    rendered = " ".join(f"{name}={quoteattr(str(value))}" for name, value in attrs)
    children = ""
    if parameters:
        inner = "".join(
            f"<Parameter name={quoteattr(str(k))} value={quoteattr(str(v))}/>"
            for k, v in parameters.items()
        )
        children = inner

    body = f"<ConversationRelay {rendered}>{children}</ConversationRelay>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Connect>{body}</Connect></Response>"
    )


def build_outbound_greeting(*, greeting: str, language: str = "ko-KR") -> str:
    """Simple outbound TwiML used when the trigger cannot build the full one."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Say language={quoteattr(language)}>{escape(greeting)}</Say></Response>'
    )
