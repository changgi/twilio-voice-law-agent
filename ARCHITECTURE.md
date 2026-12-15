# Architecture

![architecture](docs/architecture.png)

## 1. Request flow

### Inbound call

1. Caller dials the Twilio number. Twilio fetches `POST https://<host>/twiml`.
2. `app/twiml.py` returns:

```xml
<Response><Connect><ConversationRelay
  url="wss://<host>/ws" language="ko-KR" ttsProvider="Google" voice="ko-KR-Wavenet-A"
  transcriptionProvider="Deepgram" speechModel="nova-3-general"
  speechTimeout="900" interruptible="any" dtmfDetection="true"
  applicationReconnect="true" hints="의심거래보고,고액현금거래,...">
  <Parameter name="tenant" value="bank-a"/>
</ConversationRelay></Connect></Response>
```

3. Twilio opens `wss://<host>/ws` and sends `setup` (call metadata + `customParameters`).
4. Twilio sends `prompt` when the caller finishes a turn:

```json
{"type":"prompt","voicePrompt":"현금 구백만원씩 세 번 넣었어요","last":true,"lang":"ko-KR"}
```

5. `privacy.mask()` strips personal data → `agent.respond()` decides the reply →
   `session._stream()` sends `text` tokens (`last:false` … `last:true`).
6. On a barge-in, Twilio sends `interrupt`; `session` cancels the in-flight token
   stream immediately so the caller is never talked over.
7. `end` (with `handoffData`) returns control to Twilio for the human handoff.

### Outbound (judge trigger)

`POST /api/call {"to":"+82…"}` → `outbound.place_outbound_call()` → Twilio REST
`Calls.json` with `Url=https://<host>/twiml`, so the same conversation starts on
the judge's phone. Password-protected (`X-Trigger-Password`).

### Browser simulator

`/simulator/ws` reuses the same `CallSession`/`ComplianceAgent` with a tiny JSON
protocol (`user` / `token` / `turn` / `dtmf` / `end`). It exists so the demo can
be recorded and reviewed **without** a phone number, and so the same code path
can be exercised in CI.

## 2. Message protocol

`app/protocol.py` implements both directions of the Twilio contract.

| Direction | Types |
|---|---|
| from Twilio | `setup`, `prompt`, `dtmf`, `interrupt`, `info`, `error` |
| to Twilio | `text`, `play`, `sendDigits`, `language`, `config`, `hints`, `end` |

Every outbound message is validated against ConversationRelay's rules before it
is sent (unknown field → error 64107; bad `interruptible` → 64101; `handoffData`
must be a JSON string). That validation is unit-tested, so a future change
cannot silently start sending invalid frames.

## 3. Session state machine

```
            setup(callSid)                      prompt(last=true)
   ──────────────────────────►  LISTEN  ──────────────────────────►  THINK
         (resume if reconnect)     ▲                                   │
                                   │ silence timer fires               ▼
                                   └──────────────  SPEAK  ◄─── stream text tokens
                                                      │
                              interrupt ──────────────┘ (cancel stream, back to LISTEN)
                              dtmf 1/2/3        → summary / handoff / end
```

* **Silence** — ConversationRelay sends no `prompt` when nobody speaks, so the
  session runs its own timer (`SILENCE_TIMEOUT_S`, default 8s) and asks
  "계속 계시나요?" instead of leaving the caller in a void.
* **Reconnect** — `applicationReconnect="true"` makes Twilio replay buffered
  events into a fresh socket for the same `callSid`. `SessionStore` keeps the
  call state for a 20-second grace window (`schedule_drop`) so the facts the
  caller already gave survive the drop. Tested (`test_reconnect_resumes_the_case`).
* **Interrupt** — `_stop_speaking` event plus task cancellation; the pending
  tokens are never sent, so the agent stops mid-sentence like a person would.
* **DTMF** — 1 summary, 2 human handoff, 3 end, 0 repeat menu.

## 4. Where the latency budget goes

Audio path: Twilio STT → `prompt` → our reply → Twilio TTS.

* No network hop to an LLM by default: the rule engine and BM25 index answer in
  **~1ms** on this machine (see `scripts/demo_call.py` output).
* Tokens are streamed as soon as they are computed; `/stats` reports
  `first_token_ms_p50/p95` measured inside the session.
* With `LLM_ENABLED=true`, the model call is bounded (`LLM_TIMEOUT_S`, default 6s)
  and falls back to the template on timeout — a slow model can never silence the
  agent.

## 5. Judgment boundaries

* `rules.evaluate()` — deterministic, no model. Thresholds come from the statute
  text (`CTR_THRESHOLD = 10,000,000` with the delegation note).
* `retrieval.best(query, threshold)` — returns `None` below threshold; the agent
  then says it does not know. Off-topic questions are in the test suite.
* `llm.polish()` — receives **facts + draft + allowed citations**; rejects output
  that contains a citation not in the allowed set, that is too long, or that is
  empty. Rejection is recorded (`model_used=false`) and the draft is spoken.
* `privacy.PrivacyLedger` — counts masked items by kind, counts blocked outbound
  leaks, and asserts `raw_chars_stored == 0`.

## 6. Data

`data/kofiu_legal_db.json` — 7 statutes, 45 articles, sourced from the National
Law Information Center (국가법령정보센터), with `quote: true/false` marking verbatim
vs. summarised text. The file is read-only at runtime; the index is built once
per process (`get_index()`).
