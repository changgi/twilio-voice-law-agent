"""Voice AML Desk — FastAPI application.

Endpoints
---------
GET  /                 service card (what this is, how to call it)
GET  /simulator        browser call simulator (talk without a phone line)
WS   /ws               Twilio ConversationRelay endpoint
GET/POST /twiml        TwiML that attaches the call to ConversationRelay
POST /api/call         hosted outbound trigger (password protected)
GET  /health           liveness
GET  /stats            aggregate, non-identifying counters
"""

from __future__ import annotations

import json
import logging
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from . import privacy, protocol, recording, speech, twiml
from .agent import ComplianceAgent
from .config import profile, settings
from .live import LiveBus
from .outbound import place_outbound_call, twiml_url_for
from .session import CallSession, SessionStore, Stats

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("voice-aml")

app = FastAPI(title="Voice AML Desk", version="1.0.0",
              description="Privacy-first Korean AML compliance hotline on Twilio ConversationRelay")

agent = ComplianceAgent(settings)
stats = Stats()
store = SessionStore()
live = LiveBus()
LEDGER = privacy.PrivacyLedger()
RECORDING_EVENTS: List[Dict[str, str]] = []
STATIC = Path(__file__).resolve().parent / "static"

# The window itself lives in app/recording.py so the agent's spoken privacy
# answer reads exactly the switch that put <Start><Recording> in the TwiML.
RECORDING_WINDOW = recording._WINDOW


def recording_on() -> bool:
    """True when a test recording was asked for (env flag or an open window)."""
    return recording.active(settings.test_recording_enabled)


def operator_secret() -> str:
    """The secret the operator uses for privileged endpoints.

    ``TRIGGER_PASSWORD`` when the deployment sets one; otherwise the Twilio auth
    token the service already holds (it is mounted as a secret file).
    """
    return settings.trigger_password or settings.twilio_auth_token


def _ws_url() -> str:
    base = settings.public_base_url
    if base.startswith("https://"):
        return "wss://" + base[len("https://"):] + "/ws"
    if base.startswith("http://"):
        return "ws://" + base[len("http://"):] + "/ws"
    return base + "/ws"


def _twiml_response(parameters: Dict[str, str] | None = None) -> PlainTextResponse:
    greeting = settings.welcome_greeting
    recording_callback = None
    if recording_on():
        # Announce it inside the recording, and ask Twilio to report the
        # recording's status to us.  Metadata only; the audio stays at Twilio.
        greeting = settings.recording_notice + greeting
        recording_callback = (
            settings.public_base_url.rstrip("/") + settings.recording_status_path
        )
    xml = twiml.build_twiml(
        wss_url=_ws_url(),
        welcome_greeting=greeting,
        language=settings.language,
        tts_provider=settings.tts_provider,
        voice=settings.voice,
        transcription_provider=settings.transcription_provider,
        speech_model=settings.speech_model,
        speech_timeout_ms=settings.speech_timeout_ms,
        parameters=parameters or {},
        recording_status_callback=recording_callback,
    )
    return PlainTextResponse(xml, media_type="application/xml")


async def _form(request: Request) -> Dict[str, str]:
    if request.method == "POST":
        form = await request.form()
        return {k: str(v) for k, v in form.items()}
    return dict(request.query_params)


def _signature_ok(request: Request, params: Dict[str, str]) -> bool:
    if not settings.require_signature:
        return True
    from . import signature as sig
    url = str(request.url)
    provided = request.headers.get("X-Twilio-Signature")
    return sig.validate(settings.twilio_auth_token, url, params, provided)


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    page = STATIC / "index.html"
    return page.read_text(encoding="utf-8")


@app.get("/simulator", response_class=HTMLResponse)
async def simulator() -> str:
    return (STATIC / "simulator.html").read_text(encoding="utf-8")


@app.get("/desk", response_class=HTMLResponse)
async def desk() -> str:
    """Live judgement desk: the call as it happens, turn by turn."""
    return (STATIC / "desk.html").read_text(encoding="utf-8")


@app.get("/api/live/state")
async def live_state() -> Dict[str, Any]:
    return live.snapshot()


@app.get("/api/live")
async def live_stream(request: Request):
    """Server-sent events: one JSON line per call event (masked only)."""
    import asyncio as _asyncio
    from fastapi.responses import StreamingResponse

    queue = live.subscribe()

    async def generate():
        try:
            snapshot = live.snapshot()
            yield "data: " + json.dumps({"kind": "snapshot", **snapshot}, ensure_ascii=False) + "\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await _asyncio.wait_for(queue.get(), timeout=15.0)
                except _asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        finally:
            live.unsubscribe(queue)

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no",
                                      "Connection": "keep-alive"})


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {"ok": True, "service": "voice-aml-desk", "version": app.version,
            "ws_url": _ws_url(), "sessions": len(store)}


@app.get("/stats")
async def get_stats() -> Dict[str, Any]:
    return {"stats": stats.as_dict(), "privacy": LEDGER.as_dict(),
            "knowledge": {"statutes": 7, "articles": len(agent.index.articles),
                          "source": "국가법령정보센터 원문 (kofiu_legal_db.json)"},
            "llm_enabled": agent.llm.available,
            "llm": {**agent.llm.info(),
                    "model_turns": stats.model_turns,
                    "hybrid": agent.llm.available},
            "speech": {"vertical": settings.vertical_speech,
                       "breath_ms": settings.vertical_breath_ms,
                       "ssml": speech.supports_ssml(settings.tts_provider),
                       "tts_provider": settings.tts_provider},
            "test_recording": {"enabled": recording_on(),
                               "env_flag": settings.test_recording_enabled,
                               "window_until": (datetime.fromtimestamp(recording.window_until(), timezone.utc)
                                                .isoformat(timespec="seconds")
                                                if recording.window_until() else None),
                               "events": RECORDING_EVENTS[-5:]}}


@app.api_route("/twiml", methods=["GET", "POST"])
async def twiml_endpoint(request: Request):
    params = await _form(request)
    if not _signature_ok(request, params):
        log.warning("rejected unsigned /twiml request")
        raise HTTPException(status_code=403, detail="invalid signature")
    return _twiml_response({"tenant": params.get("tenant", "default"),
                            "channel": params.get("channel", "pstn")})


@app.api_route("/recording-status", methods=["GET", "POST"], include_in_schema=False)
async def recording_status(request: Request):
    """Recording status callback for the temporary test recording.

    Keeps *metadata only* — recording SID, status, length, channel count — so a
    test call can be confirmed from ``/stats`` without opening the Console.  No
    audio and no caller speech passes through here.
    """
    params = await _form(request)
    if not _signature_ok(request, params):
        log.warning("rejected unsigned /recording-status request")
        raise HTTPException(status_code=403, detail="invalid signature")
    event = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "call_sid": params.get("CallSid", ""),
        "recording_sid": params.get("RecordingSid", ""),
        "status": params.get("RecordingStatus", ""),
        "duration_s": params.get("RecordingDuration", ""),
        "channels": params.get("RecordingChannels", ""),
        "track": params.get("RecordingTrack", ""),
    }
    RECORDING_EVENTS.append(event)
    del RECORDING_EVENTS[:-20]
    log.info("recording %s %s (%ss, %s ch)", event["recording_sid"],
             event["status"], event["duration_s"] or "-", event["channels"] or "-")
    return PlainTextResponse("", status_code=204)


@app.post("/api/recording")
async def open_recording_window(request: Request,
                                x_trigger_password: str | None = Header(default=None),
                                x_admin_token: str | None = Header(default=None)):
    """Open a short test-recording window (demo packages only).

    The switch is deliberately awkward and self-closing: it needs the operator
    secret, it expires after ``minutes`` (default 20, max 120), and the service
    goes back to "records nothing" without anyone remembering to turn it off.
    Nothing about the caller is stored by this endpoint.
    """
    secret = operator_secret()
    presented = x_trigger_password or x_admin_token or ""
    if not secret:
        raise HTTPException(status_code=503, detail="no operator secret configured")
    if not presented or not secrets.compare_digest(presented, secret):
        raise HTTPException(status_code=401, detail="bad operator secret")
    try:
        body = await request.json()
    except Exception:
        body = {}
    minutes = float(body.get("minutes", recording.DEFAULT_MINUTES))
    until = recording.open_window(minutes)
    log.info("test recording window opened for %.0f min", minutes)
    return {"ok": True, "recording": recording_on(),
            "window_until": datetime.fromtimestamp(until, timezone.utc)
            .isoformat(timespec="seconds")}


@app.delete("/api/recording")
async def close_recording_window(x_trigger_password: str | None = Header(default=None),
                                 x_admin_token: str | None = Header(default=None)):
    """Close the window now; the next call is not recorded."""
    secret = operator_secret()
    presented = x_trigger_password or x_admin_token or ""
    if not secret:
        raise HTTPException(status_code=503, detail="no operator secret configured")
    if not presented or not secrets.compare_digest(presented, secret):
        raise HTTPException(status_code=401, detail="bad operator secret")
    recording.close_window()
    return {"ok": True, "recording": recording_on()}


@app.post("/api/call")
async def outbound_trigger(request: Request,
                           x_trigger_password: str | None = Header(default=None)):
    if not settings.trigger_password:
        raise HTTPException(status_code=503, detail="trigger disabled")
    if not x_trigger_password or not secrets.compare_digest(x_trigger_password, settings.trigger_password):
        raise HTTPException(status_code=401, detail="bad trigger password")
    body = await request.json()
    to_number = str(body.get("to", "")).strip()
    result = await place_outbound_call(
        account_sid=settings.twilio_account_sid,
        auth_token=settings.twilio_auth_token,
        from_number=settings.twilio_from_number,
        to_number=to_number,
        twiml_url=twiml_url_for(settings.public_base_url),
    )
    return JSONResponse(result.__dict__, status_code=200 if result.ok else 502)


@app.websocket("/ws")
async def conversation_relay(ws: WebSocket) -> None:
    await ws.accept()
    if settings.require_signature:
        from . import signature as sig
        provided = ws.headers.get("X-Twilio-Signature")
        if not sig.validate(settings.twilio_auth_token, _ws_url(), None, provided):
            log.warning("rejected unsigned websocket handshake")
            await ws.close(code=1008)
            return

    call_sid = "unknown"
    session: CallSession | None = None

    async def send(msg: Dict[str, Any]) -> None:
        await ws.send_text(protocol.dumps(msg))

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = protocol.parse_inbound(raw)
            except protocol.ProtocolError as exc:
                log.info("bad inbound message: %s", exc)
                continue
            if msg["type"] == "setup":
                call_sid = str(msg.get("callSid") or msg.get("sessionId") or "unknown")
                existing = store.get(call_sid) if msg.get("connectionType") == "reconnect" else None
                if existing is not None:
                    existing.send = send
                    session = existing
                    log.info("resumed session %s after reconnect", call_sid)
                else:
                    session = CallSession(call_sid, send, agent, settings, stats)
                    store.put(session)
                session.on_event = live.publish
                await session.on_setup(msg)
                continue
            if session is None:
                continue
            await session.handle(msg)
            if session.closed:
                store.drop(call_sid)
                break
    except WebSocketDisconnect:
        log.info("websocket closed for %s", call_sid)
    finally:
        if session is not None:
            LEDGER.masked_total += session.ledger.masked_total
            LEDGER.outbound_leaks_blocked += session.ledger.outbound_leaks_blocked
            LEDGER.raw_chars_received += session.ledger.raw_chars_received
            for kind, count in session.ledger.by_kind.items():
                LEDGER.by_kind[kind] = LEDGER.by_kind.get(kind, 0) + count
            # Nothing about this call is persisted; the in-memory state is held
            # briefly only so a reconnect can resume it, then it is dropped.
            if session.closed:
                store.drop(call_sid)
            else:
                store.schedule_drop(call_sid)


@app.websocket("/simulator/ws")
async def simulator_ws(ws: WebSocket) -> None:
    """Browser stand-in for a phone line: same brain, no Twilio account."""
    await ws.accept()
    sid = "SIM" + uuid.uuid4().hex[:12]
    turn_meta: Dict[str, Any] = {}

    async def send(msg: Dict[str, Any]) -> None:
        if msg.get("type") == "text":
            # The browser has no SSML: it shows and speaks the sentence itself.
            # Keep the frame's trailing space: the text protocol separates one
            # sentence frame from the next with it, and strip_breaks() trims it.
            raw = msg.get("token", "")
            token = speech.strip_breaks(raw)
            if raw and raw[-1].isspace():
                token += " "
            await ws.send_json({"kind": "token", "token": token,
                                "last": bool(msg.get("last"))})
        elif msg.get("type") == "end":
            await ws.send_json({"kind": "end",
                                "handoff": msg.get("handoffData", "")})
        elif msg.get("type") == "language":
            await ws.send_json({"kind": "language", "tts": msg.get("ttsLanguage")})

    session = CallSession(sid, send, agent, settings, stats)
    session.on_event = live.publish

    async def on_turn(turn) -> None:
        turn_meta.clear()
        turn_meta.update({
            "intent": turn.intent,
            "citations": turn.citations or list(session.state.citations),
            "verdicts": turn.verdicts or [v.as_dict() for v in session.state.verdicts],
            "facts": turn.facts or session.state.facts.as_dict(),
            "summary": turn.summary,
            "needs": turn.needs,
            "model_used": turn.model_used,
            "language": session.state.language,
            "mode": "hybrid" if agent.llm.available else "rule",
            "llm": agent.llm.info(),
        })
        await ws.send_json({"kind": "turn", **turn_meta})

    session.on_turn = on_turn
    await session.on_setup({"sessionId": sid, "customParameters": {"tenant": "simulator"}})
    await ws.send_json({"kind": "greeting", "text": settings.welcome_greeting})

    try:
        while True:
            data = await ws.receive_json()
            kind = data.get("type")
            if kind == "user":
                text = str(data.get("text", ""))
                masked = privacy.mask(text)
                await ws.send_json({"kind": "user", "text": masked.text,
                                    "masked": [f.as_dict() for f in masked.findings],
                                    "patterns": privacy.mask_previews(masked.findings)})
                await session.handle({"type": "prompt", "voicePrompt": text, "last": True})
                await ws.send_json({"kind": "delivery", **session.last_delivery,
                                    "llm": agent.llm.info()})
            elif kind == "dtmf":
                await session.handle({"type": "dtmf", "digit": str(data.get("digit", ""))})
            elif kind == "interrupt":
                await session.handle({"type": "interrupt", "utteranceUntilInterrupt": ""})
            elif kind == "ping":
                # The browser sends this while the microphone is open or the
                # answer is still being spoken.  The 8-second silence prompt is
                # an agent answer: if it fired mid-dictation it would cut the
                # caller off (and, on iOS, over an open recognizer).
                session.touch_silence()
                await ws.send_json({"kind": "pong"})
            if session.closed:
                break
    except WebSocketDisconnect:
        pass
    finally:
        store.drop(sid)
