"""One live phone call.

Responsibilities that judges actually hear:

* stream TTS tokens instead of one blob (lower time-to-first-audio);
* stop talking the moment the caller interrupts (`interrupt` message);
* ask "are you still there?" when the caller goes quiet (silence timer, since
  ConversationRelay sends no prompt when nobody speaks);
* keep the case alive across a WebSocket drop (`applicationReconnect`);
* take DTMF input for the summary / human handoff / hang-up menu;
* mask every word the caller says and every word the agent says.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import privacy, protocol, recording, speech
from .agent import CallState, ComplianceAgent, Turn
from .config import Settings

Sender = Callable[[Dict[str, object]], Awaitable[None]]


@dataclass
class Stats:
    calls: int = 0
    turns: int = 0
    abstains: int = 0
    interrupts: int = 0
    handoffs: int = 0
    model_turns: int = 0
    first_token_ms: List[float] = field(default_factory=list)

    def add_latency(self, ms: float) -> None:
        self.first_token_ms.append(round(ms, 1))
        del self.first_token_ms[:-200]

    def as_dict(self) -> Dict[str, object]:
        lat = sorted(self.first_token_ms)
        p50 = lat[len(lat) // 2] if lat else None
        p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else None
        return {
            "calls": self.calls,
            "turns": self.turns,
            "abstains": self.abstains,
            "interrupts": self.interrupts,
            "handoffs": self.handoffs,
            "model_turns": self.model_turns,
            "turns_measured": len(lat),
            "first_token_ms_p50": p50,
            "first_token_ms_p95": p95,
        }


class CallSession:
    def __init__(self, call_sid: str, send: Sender, agent: ComplianceAgent,
                 settings: Settings, stats: Stats) -> None:
        self.call_sid = call_sid
        self.send = send
        self.agent = agent
        self.settings = settings
        self.stats = stats
        self.state = CallState(call_sid=call_sid, language=settings.language)
        self.ledger = privacy.PrivacyLedger()
        self.closed = False
        self._speech: Optional[asyncio.Task] = None
        self._silence: Optional[asyncio.Task] = None
        self._stop_speaking = asyncio.Event()
        self._last_spoken: List[str] = []
        self._silence_prompts = 0
        self.custom_parameters: Dict[str, str] = {}
        self.started_at = time.time()
        self.on_turn: Optional[Callable[[Turn], Awaitable[None]]] = None
        # Optional observer for the live judgement desk.  Receives masked text
        # only; nothing is persisted (see app/live.py).
        self.on_event: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        # Per-turn delivery facts for the simulator / desk panels.
        self._turn_first_token_ms: Optional[float] = None
        self._turn_llm_ttft_ms: Optional[float] = None
        self._turn_model_used: bool = False
        self._turn_llm_sentences: int = 0
        self.last_delivery: Dict[str, Any] = {}

    async def _emit(self, kind: str, **data: Any) -> None:
        if self.on_event is None:
            return
        event: Dict[str, Any] = {"kind": kind,
                                 "t": round(time.time() - self.started_at, 3),
                                 "call_sid": self.call_sid,
                                 "language": self.state.language}
        event.update(data)
        try:
            await self.on_event(event)
        except Exception:
            # A dashboard must never be able to break a phone call.
            pass

    # -- lifecycle -------------------------------------------------------
    async def on_setup(self, msg: Dict[str, object]) -> None:
        self.custom_parameters = dict(msg.get("customParameters") or {})
        tenant = self.custom_parameters.get("tenant")
        if tenant:
            # The tenant id is not personal data and lets one deployment serve
            # several institutions; it is never spoken back.
            self.state.history_masked.append(f"[tenant:{tenant}]")
        self.stats.calls += 1
        # Put the recording state on the call itself, so the TwiML that announced
        # a recording and the answer to "이거 남나요?" can never disagree.
        self.state.recording = recording.active(self.settings.test_recording_enabled)
        await self._emit("call_started", tenant=tenant or "default",
                         channel=self.custom_parameters.get("channel", "pstn"),
                         recording=self.state.recording,
                         llm=self.agent.llm.info() if hasattr(self.agent.llm, "info") else {})

    async def handle(self, msg: Dict[str, object]) -> None:
        kind = msg.get("type")
        if kind == "prompt":
            await self._on_prompt(msg)
        elif kind == "dtmf":
            await self._on_dtmf(str(msg.get("digit")))
        elif kind == "interrupt":
            await self._on_interrupt(msg)
        elif kind == "error":
            # Provider errors (64111/64112) are transient: acknowledge, stay on
            # the call, and let the caller continue.
            self._cancel_silence()
        elif kind == "info":
            pass

    # -- inbound speech --------------------------------------------------
    async def _on_prompt(self, msg: Dict[str, object]) -> None:
        self._cancel_silence()
        if self.closed:
            return
        raw = str(msg.get("voicePrompt") or "")
        masked = privacy.mask(raw)
        self.ledger.record_raw(raw)
        self.ledger.record(masked)
        self.stats.turns += 1

        notice = ""
        if masked.findings:
            notice = masked.spoken_notice()

        await self._emit("caller", text=masked.text,
                         masked=[f.kind for f in masked.findings],
                         patterns=privacy.mask_previews(masked.findings),
                         chars=len(masked.text))
        self._turn_first_token_ms = None
        self._turn_llm_ttft_ms = None
        self._turn_model_used = False
        self._turn_llm_sentences = 0

        started = time.perf_counter()
        turn = await self.agent.respond(self.state, masked.text)
        answer_ms = round((time.perf_counter() - started) * 1000, 1)
        facts = turn.facts or {}
        amount_words = []
        for amount in (facts.get("amounts") or []):
            try:
                amount_words.append(speech.won_words(int(amount)))
            except (TypeError, ValueError):
                continue
        citation_detail = []
        for citation in (turn.citations or []):
            article = self.agent.index.get(citation) if hasattr(self.agent, "index") else None
            citation_detail.append({"citation": citation,
                                    "title": article.title if article is not None else ""})
        await self._emit(
            "verdict",
            intent=turn.intent,
            answer_ms=answer_ms,
            verdicts=[v if isinstance(v, dict) else v.as_dict() for v in turn.verdicts],
            citations=list(turn.citations or []),
            citation_detail=citation_detail,
            facts=facts,
            amount_words=amount_words,
            handoff=bool(turn.handoff),
            close=bool(turn.close),
            model=turn.stream_meta.get("model") if turn.stream is not None else None,
            mode="hybrid" if turn.stream is not None else "rule",
        )
        if turn.intent == "unknown":
            self.stats.abstains += 1
        if turn.model_used:
            self.stats.model_turns += 1
        if turn.handoff:
            self.stats.handoffs += 1
        if self.on_turn is not None:
            try:
                await self.on_turn(turn)
            except Exception:
                pass

        if turn.language:
            await self.send(protocol.language(tts_language=turn.language,
                                              transcription_language=turn.language))
        if notice:
            turn.segments = [notice] + turn.segments
            if turn.stream is not None:
                turn.stream = _with_prefix(notice, turn.stream)
        if turn.summary:
            # keep the summary for the DTMF menu but never speak it in full here
            self.state.summary_requested = False

        await self._speak(turn, started)
        if turn.handoff:
            await self._wait_for_playback(self._last_spoken)
            await self._emit("handoff", reason="human_handoff")
            await self.send(protocol.end(handoff=turn.handoff))
            self.closed = True
        elif turn.close:
            await self._wait_for_playback(self._last_spoken)
            await self._emit("ended", reason="caller_goodbye")
            await self.send(protocol.end())
            self.closed = True

    async def _on_interrupt(self, msg: Dict[str, object]) -> None:
        self.stats.interrupts += 1
        await self._emit("interrupt")
        self._stop_speaking.set()
        if self._speech and not self._speech.done():
            self._speech.cancel()
        partial = str(msg.get("utteranceUntilInterrupt") or "")
        if partial:
            self.state.history_masked.append(f"[interrupted at {len(privacy.mask(partial).text)} chars]")

    async def _on_dtmf(self, digit: str) -> None:
        await self._emit("dtmf", digit=digit)
        if digit == "1":
            turn = self.agent._summary_turn(self.state)
            await self._speak(turn, time.perf_counter())
        elif digit == "2":
            turn = self.agent._handoff(self.state)
            await self._speak(turn, time.perf_counter())
            await self._wait_for_playback(self._last_spoken)
            await self._emit("handoff", reason="dtmf")
            await self.send(protocol.end(handoff=turn.handoff or {"reason": "human_handoff"}))
            self.closed = True
        elif digit == "3":
            turn = self.agent._goodbye(self.state)
            await self._speak(turn, time.perf_counter())
            await self._wait_for_playback(self._last_spoken)
            await self._emit("ended", reason="dtmf")
            await self.send(protocol.end())
            self.closed = True
        elif digit == "0":
            await self._speak(Turn(["무엇을 도와드릴까요? 의심 거래 내용을 말씀해 주세요."], intent="menu"),
                              time.perf_counter())

    # -- outbound speech -------------------------------------------------
    async def _speak(self, turn: Turn, started: float, *, restart_silence: bool = True) -> None:
        self._stop_speaking.clear()
        self._turn_first_token_ms = None
        self._turn_llm_ttft_ms = None
        self._turn_model_used = False
        self._turn_llm_sentences = 0
        if turn.stream is not None:
            # Hybrid streaming: the model's validated sentences are spoken as
            # they arrive; the deterministic template stays the fallback.
            self._speech = asyncio.create_task(self._stream_llm(turn, started))
            try:
                await self._speech
            except asyncio.CancelledError:
                if self._stop_speaking.is_set():
                    return
                raise
            self.last_delivery = {
                "intent": turn.intent,
                "model_used": self._turn_model_used,
                "mode": "hybrid" if self._turn_model_used else "rule",
                "first_token_ms": self._turn_first_token_ms,
                "llm_first_token_ms": self._turn_llm_ttft_ms,
                "sentences": self._turn_llm_sentences,
                "model": turn.stream_meta.get("model") if self._turn_model_used else None,
            }
            if self._turn_model_used:
                self.stats.model_turns += 1
            if restart_silence and not self.closed:
                self._start_silence()
            return
        await self._speak_deterministic(turn, started)
        self.last_delivery = {
            "intent": turn.intent,
            "model_used": False,
            "mode": "rule",
            "first_token_ms": self._turn_first_token_ms,
            "llm_first_token_ms": None,
            "sentences": 0,
            "model": None,
        }
        if restart_silence and not self.closed:
            self._start_silence()

    async def _speak_deterministic(self, turn: Turn, started: float,
                                   segments: Optional[List[str]] = None) -> None:
        # Everything spoken leaves through here, so this is where display text
        # becomes speech text: "2,700만 원" -> "이천칠백만 원".  A TTS engine
        # reads the digit groups (and the comma) wrong often enough that a
        # caller heard the threshold 1천만원 come back as "10,000만원".
        raw_segments = list(turn.segments if segments is None else segments)
        segments = [speech.normalize_for_speech(s) for s in raw_segments if s and s.strip()]
        if not segments:
            self._last_spoken = []
            return
        # The answer never leaves the line as an unfinished clause: the last
        # sentence the caller hears is closed here, not left to the template.
        segments[-1] = speech.close_sentence(segments[-1])
        # And it leaves the line vertically: a pause after each clause, so the
        # caller can weigh a figure before the next sentence arrives.
        if self.settings.vertical_speech:
            ssml = speech.supports_ssml(self.settings.tts_provider)
            segments = [speech.verticalize(s, ssml=ssml,
                                           breath_ms=self.settings.vertical_breath_ms)
                        for s in segments]
        self._last_spoken = segments
        await self._emit("speech", segments=[speech.strip_breaks(s) for s in segments],
                         intent=turn.intent,
                         chars=sum(speech.spoken_chars(s) for s in segments),
                         breaths=sum(speech.breath_count(s) for s in segments),
                         model_used=False, first_token_ms=None,
                         llm_first_token_ms=None, mode="rule")
        self._speech = asyncio.create_task(self._stream(segments, started, turn.intent))
        try:
            await self._speech
        except asyncio.CancelledError:
            # Barge-in cancels only the speech task (the stop flag is set); when
            # the calling task itself is cancelled (a replaced silence watcher),
            # the cancellation has to keep going.
            if self._stop_speaking.is_set():
                return
            raise

    async def _stream_llm(self, turn: Turn, started: float) -> None:
        """Speak the LLM sentence stream frame by frame as it arrives."""
        spoken: List[str] = []
        model_sentences = 0
        llm_announced = False
        ssml = speech.supports_ssml(self.settings.tts_provider)

        async def deliver(text: str, *, last: bool) -> bool:
            seg = speech.normalize_for_speech((text or "").strip())
            if not seg:
                return True
            seg = speech.close_sentence(seg)
            if self.settings.vertical_speech:
                seg = speech.verticalize(seg, ssml=ssml,
                                         breath_ms=self.settings.vertical_breath_ms)
            spoken.append(seg)
            await self._emit("speech_delta", text=speech.strip_breaks(seg),
                             intent=turn.intent, index=len(spoken) - 1,
                             model_used=self._turn_model_used)
            chunks = _chunks(seg)
            for ci, chunk in enumerate(chunks):
                if self._stop_speaking.is_set():
                    return False
                safe, blocked = self.ledger.scrub_outbound(chunk)
                if blocked:
                    # Nothing personal may be spoken back, even if a template
                    # once contained it.
                    safe = "개인정보는 가려서 안내합니다."
                is_last = last and ci == len(chunks) - 1
                try:
                    await self.send(protocol.text(safe + " ", last=is_last))
                except Exception:
                    return False
                if self._turn_first_token_ms is None:
                    ms = round((time.perf_counter() - started) * 1000, 1)
                    self._turn_first_token_ms = ms
                    self.stats.add_latency(ms)
                    await self._emit("latency", first_token_ms=ms, intent=turn.intent,
                                     llm_first_token_ms=self._turn_llm_ttft_ms,
                                     model_used=self._turn_model_used)
                # A tiny gap keeps TTS natural without adding audible latency
                # after the first token.
                await asyncio.sleep(0.01)
            return True

        try:
            async for sentence in turn.stream:
                if self._stop_speaking.is_set():
                    break
                if not sentence or not sentence.strip():
                    continue
                meta = turn.stream_meta or {}
                if not llm_announced and meta.get("llm_first_token_ms") is not None:
                    llm_announced = True
                    self._turn_model_used = True
                    turn.model_used = True
                    self._turn_llm_ttft_ms = float(meta["llm_first_token_ms"])
                    await self._emit("llm", model=meta.get("model"),
                                     provider=meta.get("provider"), streaming=True,
                                     intent=turn.intent,
                                     llm_first_token_ms=self._turn_llm_ttft_ms,
                                     mode="hybrid")
                if llm_announced:
                    model_sentences += 1
                if not await deliver(sentence, last=False):
                    break
        except Exception:
            pass

        self._turn_llm_sentences = model_sentences
        if not self._turn_model_used:
            # No usable model sentence arrived before the first frame: speak
            # the deterministic answer (minus any prefix already delivered).
            remaining = list(turn.segments)
            if spoken and remaining and speech.strip_breaks(remaining[0]) == speech.strip_breaks(spoken[0]):
                remaining = remaining[1:]
            await self._speak_deterministic(turn, started, segments=remaining)
            return

        tail = [t for t in (turn.stream_tail or []) if t and t.strip()]
        if tail:
            for i, t in enumerate(tail):
                if self._stop_speaking.is_set():
                    break
                if not await deliver(t, last=(i == len(tail) - 1)):
                    break
        elif not self._stop_speaking.is_set():
            # Close the ConversationRelay turn (last=true) when the model
            # answer had no deterministic tail.
            try:
                await self.send(protocol.text(" ", last=True))
            except Exception:
                pass

        self._last_spoken = spoken
        if not self._stop_speaking.is_set():
            await self._emit("speech",
                             segments=[speech.strip_breaks(s) for s in spoken],
                             intent=turn.intent,
                             chars=sum(speech.spoken_chars(s) for s in spoken),
                             breaths=sum(speech.breath_count(s) for s in spoken),
                             model_used=self._turn_model_used,
                             first_token_ms=self._turn_first_token_ms,
                             llm_first_token_ms=self._turn_llm_ttft_ms,
                             mode="hybrid")

    async def _wait_for_playback(self, segments: List[str]) -> None:
        """Let the audio queued behind the last token finish before ``end``.

        ConversationRelay speaks the tokens asynchronously, so an ``end`` frame
        sent the moment the last token goes out truncates the final words — the
        third live call lost the end of its closing line exactly that way.
        Waiting the turn's speaking time keeps the last sentence whole; an
        interrupt (the caller talking over the goodbye) ends the wait early.
        """
        if not self.settings.playout_tail or not segments:
            return
        chars = sum(speech.spoken_chars(s) for s in segments)
        breaths = sum(speech.breath_seconds(s) for s in segments)
        delay = min(12.0, self.settings.playout_pad_s + chars * self.settings.playout_sec_per_char
                    + breaths)
        deadline = time.perf_counter() + max(0.0, delay)
        while time.perf_counter() < deadline:
            if self._stop_speaking.is_set():
                return
            await asyncio.sleep(0.1)

    async def _stream(self, segments: List[str], started: float, intent: str = "") -> None:
        first = True
        for si, segment in enumerate(segments):
            chunks = _chunks(segment)
            for ci, chunk in enumerate(chunks):
                if self._stop_speaking.is_set():
                    return
                safe, blocked = self.ledger.scrub_outbound(chunk)
                if blocked:
                    # Nothing personal may be spoken back, even if a template
                    # once contained it.
                    safe = "개인정보는 가려서 안내합니다."
                is_last = si == len(segments) - 1 and ci == len(chunks) - 1
                try:
                    await self.send(protocol.text(safe + " ", last=is_last))
                except Exception:
                    return
                if first:
                    ms = round((time.perf_counter() - started) * 1000, 1)
                    self._turn_first_token_ms = ms
                    self.stats.add_latency(ms)
                    first = False
                    await self._emit("latency", first_token_ms=ms, intent=intent,
                                     llm_first_token_ms=None, model_used=False)
                # A tiny gap keeps TTS natural without adding audible latency
                # after the first token.
                await asyncio.sleep(0.02)

    # -- silence ---------------------------------------------------------
    def _start_silence(self) -> None:
        self._cancel_silence()
        self._silence = asyncio.create_task(self._silence_watch())

    def touch_silence(self) -> None:
        """Caller-side activity: restart the silence countdown.

        The browser simulator pings while the microphone is open or the answer is
        still playing, so the "계속 계시나요?" prompt only arrives after a real
        pause.  It does not seed a countdown that was not running (for example
        mid-answer); ``_speak`` starts that one when the tokens are out.
        """
        if self.closed or self._silence is None:
            return
        self._start_silence()

    def _cancel_silence(self) -> None:
        if self._silence and not self._silence.done():
            self._silence.cancel()
        self._silence = None

    async def _silence_watch(self) -> None:
        try:
            await asyncio.sleep(self.settings.silence_timeout_s)
        except asyncio.CancelledError:
            return
        if self.closed:
            return
        # Two "are you still there?" prompts, then a goodbye: the fourth live
        # call kept prompting every eight seconds for a minute after the caller
        # had gone quiet, which sounds broken and wastes the line.
        self._silence_prompts += 1
        if self._silence_prompts > 2:
            turn = self.agent._goodbye(self.state)
            await self._speak(turn, time.perf_counter(), restart_silence=False)
            await self._wait_for_playback(self._last_spoken)
            await self._emit("ended", reason="silence")
            await self.send(protocol.end())
            self.closed = True
            return
        prompt = "계속 계시나요? 거래 금액이나 방법을 말씀해 주시면 바로 판단해 드리겠습니다."
        if self.state.language.startswith("en"):
            prompt = "Are you still there? Tell me the amount and how it was paid."
        await self._speak(Turn([prompt], intent="silence"), time.perf_counter(), restart_silence=False)
        # The next round is this watcher's successor; arm it only while this
        # watcher is still the live one (touch_silence replaces it).
        if not self.closed and asyncio.current_task() is self._silence:
            self._silence = asyncio.create_task(self._silence_watch())


def _with_prefix(prefix: str, stream):
    """Yield a deterministic sentence (the masking notice) before a stream."""
    async def _gen():
        yield prefix
        async for item in stream:
            yield item
    return _gen()


def _chunks(segment: str) -> List[str]:
    """One TTS frame per sentence.

    The first frames used to be cut to 60 characters, so a single answer reached
    Twilio as a string of tiny utterances.  Each frame boundary is a breath in
    the phone audio, and a caller who hears one short phrase back decides the
    agent has finished and starts talking — which cuts the rest off through
    ``interruptible``.  Whole sentences keep the prosody and make the answer
    sound like one person speaking, while the first frame is still short enough
    to start the audio quickly.

    The limit counts *spoken* characters.  A pause tag is about 23 characters
    that the caller never hears, and counting them split a 110-character answer
    into three frames that each opened on a ``<break/>``.
    """
    text = speech.strip_leading_breaks(segment.strip())
    if not text:
        return []
    if speech.spoken_chars(text) <= 180:
        return [text]
    parts: List[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        sentence = speech.strip_leading_breaks(sentence.strip())
        if not sentence:
            continue
        if speech.spoken_chars(sentence) <= 180:
            parts.append(sentence)
            continue
        buf = ""
        for piece in re.split(r"(?<=,)\s*", sentence):
            if speech.spoken_chars(buf) + speech.spoken_chars(piece) > 180 and buf:
                parts.append(buf.strip())
                buf = piece
            else:
                buf += piece
        if buf.strip():
            parts.append(buf.strip())
    return parts or [text]


class SessionStore:
    """Keeps call state across a reconnect (``applicationReconnect=true``)."""

    def __init__(self) -> None:
        self._by_sid: Dict[str, CallSession] = {}

    def put(self, session: CallSession) -> None:
        self._by_sid[session.call_sid] = session
        if len(self._by_sid) > 500:
            for key in list(self._by_sid)[:100]:
                self._by_sid.pop(key, None)

    def get(self, call_sid: str) -> Optional[CallSession]:
        return self._by_sid.get(call_sid)

    def drop(self, call_sid: str) -> None:
        self._by_sid.pop(call_sid, None)

    def schedule_drop(self, call_sid: str, delay: float = 20.0) -> None:
        """Keep the case for a moment after a drop so a reconnect can resume it.

        Twilio's ``applicationReconnect`` replays buffered events into a *new*
        socket for the same callSid; dropping the state the instant the socket
        closes would lose the caller's facts.
        """
        async def _later() -> None:
            await asyncio.sleep(delay)
            self._by_sid.pop(call_sid, None)

        try:
            asyncio.get_running_loop().create_task(_later())
        except RuntimeError:
            self._by_sid.pop(call_sid, None)

    def __len__(self) -> int:
        return len(self._by_sid)
