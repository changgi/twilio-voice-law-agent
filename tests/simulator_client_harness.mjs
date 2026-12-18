// Client-side behaviour check for app/static/simulator.html.
//
// The browser simulator is one HTML file whose voice loop lives in an inline
// <script>.  The bug it had ("after the first spoken turn every turn after is
// deaf") was entirely in that script, so pytest alone cannot see it.  This
// harness runs the real script in a Node VM with a tiny DOM, a fake clock, a
// fake WebSocket and fake Web Speech objects, then drives three turns exactly
// the way a phone would: mic -> final transcript -> answer tokens -> TTS end ->
// next mic session, including the failure modes that happen on iPhone.
//
// Run: node tests/simulator_client_harness.mjs   (exit 0 = every scenario ok)

import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const html = fs.readFileSync(process.env.SIMULATOR_HTML || path.join(here, '..', 'app', 'static', 'simulator.html'), 'utf8');
const match = html.match(/<script>([\s\S]*?)<\/script>/);
assert.ok(match, 'simulator.html has an inline script');
const SCRIPT = match[1];

// ---------------------------------------------------------------------------
// minimal DOM
// ---------------------------------------------------------------------------
class ClassList {
  constructor() { this.set = new Set(); }
  add(...c) { c.forEach(x => this.set.add(x)); }
  remove(...c) { c.forEach(x => this.set.delete(x)); }
  contains(c) { return this.set.has(c); }
  toggle(c, force) {
    if (force === undefined) { this.set.has(c) ? this.set.delete(c) : this.set.add(c); }
    else if (force) this.set.add(c); else this.set.delete(c);
    return this.set.has(c);
  }
}

class El {
  constructor(tag, id) {
    this.tagName = (tag || 'div').toUpperCase();
    this.id = id || '';
    this.children = [];
    this.textContent = '';
    this._innerHTML = '';
    this.className = '';
    this.classList = new ClassList();
    this.dataset = {};
    this.attrs = {};
    this.listeners = {};
    this.value = '';
    this.title = '';
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 0;
  }
  appendChild(c) { this.children.push(c); return c; }
  set innerHTML(v) { this._innerHTML = String(v); this.children = []; }
  get innerHTML() { return this._innerHTML; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  closest() { return this; }
  click() {
    if (this.disabled) return;
    if (typeof this.onclick === 'function') this.onclick.call(this, { target: this });
    else (this.listeners.click || []).forEach(f => f({ target: this }));
  }
}

// ---------------------------------------------------------------------------
// environment
// ---------------------------------------------------------------------------
function makeEnv(opts = {}) {
  const errors = [];
  let now = 0, nextId = 1;
  const timers = new Map();
  const env = {};             // filled below

  const schedule = (ms, fn) => {
    const id = nextId++;
    timers.set(id, { at: now + Math.max(0, ms || 0), fn, every: null });
    return id;
  };
  const scheduleEvery = (ms, fn) => {
    const id = nextId++;
    timers.set(id, { at: now + Math.max(1, ms || 0), fn, every: Math.max(1, ms || 0) });
    return id;
  };
  const cancel = id => { timers.delete(id); };
  const advance = ms => {
    const end = now + ms;
    let guard = 0;
    for (;;) {
      let best = null;
      for (const [id, t] of timers) {
        if (t.at <= end && (!best || t.at < best.t.at)) best = { id, t };
      }
      if (!best) break;
      if (++guard > 5000) throw new Error('timer runaway');
      now = best.t.at;
      if (best.t.every) best.t.at = now + best.t.every;
      else timers.delete(best.id);
      try { best.t.fn(); } catch (e) { errors.push(e); }
    }
    now = end;
  };

  const ids = {};
  const mk = (id, tag) => (ids[id] = new El(tag || 'div', id));
  ['transcript', 'status', 'dot', 'verdicts', 'facts', 'masked', 'cites',
   'start', 'mic', 'hangup', 'text', 'send', 'quick'].forEach(id => mk(id));
  ids.start.textContent = '통화 시작';
  ids.mic.textContent = '🎙 말하기';
  ids.mic.disabled = true;

  const document = {
    querySelector(sel) {
      if (sel.startsWith('#')) return ids[sel.slice(1)] || null;
      return null;
    },
    querySelectorAll() { return []; },
    createElement(tag) { return new El(tag); },
  };

  // --- Web Speech: synthesis ------------------------------------------------
  env.tts = opts.tts || 'auto';        // auto | no-end | never-start | manual
  env.spoken = [];                     // texts actually sent to the synthesizer
  env.cancels = 0;
  env.activeUtterance = null;
  env.utterances = [];

  class FakeUtterance {
    constructor(text) {
      this.text = text; this.lang = ''; this.rate = 1; this.pitch = 1;
      this.voice = null; this.volume = 1;
      this.onstart = null; this.onend = null; this.onerror = null;
    }
  }
  const speechSynthesis = {
    speaking: false,
    getVoices() { return [{ lang: 'ko-KR', name: 'ko' }, { lang: 'en-US', name: 'en' }]; },
    cancel() {
      env.cancels++;
      const u = env.activeUtterance;
      env.activeUtterance = null;
      this.speaking = false;
      if (u && typeof u.onend === 'function') {
        schedule(0, () => { try { u.onend({}); } catch (e) { errors.push(e); } });
      }
    },
    speak(u) {
      env.utterances.push(u);
      if (u.volume === 0) { schedule(5, () => { if (u.onend) u.onend({}); }); return; }
      env.spoken.push(u.text);
      env.activeUtterance = u;
      this.speaking = true;
      const mode = env.tts;
      if (mode === 'never-start') return;                     // iOS blocked synth
      if (mode === 'manual') return;
      schedule(15, () => {
        if (env.activeUtterance !== u) return;
        if (u.onstart) u.onstart({});
        if (mode === 'no-end') return;                        // onstart but onend never fires
        schedule(400, () => {
          if (env.activeUtterance !== u) return;
          env.activeUtterance = null;
          this.speaking = false;
          if (u.onend) u.onend({});
        });
      });
    },
  };

  // --- Web Speech: recognition ---------------------------------------------
  env.recs = [];
  env.recBehaviors = [];               // consumed per start(): {throw, name, autoStart}
  class FakeSpeechRecognition {
    constructor() {
      this.lang = ''; this.interimResults = false; this.continuous = false;
      this.maxAlternatives = 1;
      this.started = false; this.aborted = false; this.stopped = false;
      this.onstart = this.onresult = this.onerror = this.onend = this.onnomatch = null;
      env.recs.push(this);
    }
    start() {
      const b = env.recBehaviors.shift() || {};
      if (b.throw) {
        const err = new Error(b.name || 'InvalidStateError');
        err.name = b.name || 'InvalidStateError';
        throw err;
      }
      this.started = true;
      if (b.autoStart !== false) {
        schedule(10, () => { if (typeof this.onstart === 'function') this.onstart({}); });
      }
    }
    abort() { this.aborted = true; }
    stop() { this.stopped = true; }
  }

  // --- WebSocket ------------------------------------------------------------
  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.sent = [];
      this.onopen = this.onmessage = this.onclose = this.onerror = null;
      env.ws = this;
    }
    send(data) { this.sent.push(JSON.parse(data)); }
    close() { this.readyState = 3; if (this.onclose) this.onclose({}); }
    push(msg) {
      if (this.readyState !== 1) throw new Error('socket closed');
      if (this.onmessage) this.onmessage({ data: JSON.stringify(msg) });
    }
    sentOfType(type) { return this.sent.filter(m => m.type === type); }
  }

  const sandbox = {
    console: { log() {}, warn() {}, error(...a) { errors.push(new Error(a.join(' '))); } },
    document,
    location: { protocol: 'https:', host: 'sim.example.test' },
    WebSocket: FakeWebSocket,
    speechSynthesis,
    SpeechSynthesisUtterance: FakeUtterance,
    webkitSpeechRecognition: FakeSpeechRecognition,
    setTimeout: (fn, ms) => schedule(ms, fn),
    clearTimeout: cancel,
    setInterval: (fn, ms) => scheduleEvery(ms, fn),
    clearInterval: cancel,
    JSON, Math, Array, Object, String, Number, Boolean, Error, Date,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  if (opts.noSR) { delete sandbox.webkitSpeechRecognition; }
  vm.createContext(sandbox);
  vm.runInContext(SCRIPT, sandbox, { filename: 'simulator.html <script>' });

  env.window = sandbox;
  env.ids = ids;
  env.errors = errors;
  env.advance = advance;
  env.now = () => now;
  env.click = id => {
    try { ids[id].click(); } catch (e) { errors.push(e); }
  };
  env.fireResult = (rec, text, isFinal) => {
    const r = [{ transcript: text }];
    r.isFinal = !!isFinal;
    const results = [r];
    results.length = 1;
    rec.onresult && rec.onresult({ results });
  };
  env.fireError = (rec, code) => { rec.onerror && rec.onerror({ error: code }); };
  env.fireEnd = rec => { rec.onend && rec.onend({}); };
  env.state = () => sandbox.__simState();
  env.reply = (chunks) => {
    env.ws.push({ kind: 'user', text: '[masked]', masked: [] });
    env.ws.push({ kind: 'turn', intent: 'case', verdicts: [], facts: {}, citations: [] });
    chunks.forEach((c, i) => env.ws.push({ kind: 'token', token: c, last: i === chunks.length - 1 }));
  };
  env.startCall = () => {
    env.click('start');
    env.ws.onopen && env.ws.onopen({});
    env.ws.push({ kind: 'greeting', text: '안녕하세요, 통화 감독관입니다. 무엇을 도와드릴까요?' });
  };
  return env;
}

function noErrors(env, label) {
  assert.deepEqual(env.errors.map(e => String(e && e.stack || e)), [], `${label}: uncaught errors`);
}

// ---------------------------------------------------------------------------
// scenarios
// ---------------------------------------------------------------------------
const scenarios = {};

scenarios['three voice turns in a row re-arm the microphone automatically'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  // greeting spoken once, whole; mic waits for the caller's first tap
  assert.equal(env.spoken.length, 1);
  assert.equal(env.state().listening, false);
  assert.equal(env.state().speaking, false);
  assert.equal(env.ids.mic.disabled, false);

  const turns = [
    ['현금 구백만 원씩 세 번 나눠서 넣었어요', ['현금 900만 원씩 세 번이면 총 2,700만 원입니다. ', '특정금융정보법 제4조의2에 따라 보고 대상입니다.']],
    ['그럼 보고는 언제까지 해야 하나요?', ['거래일부터 30일 이내에 보고하세요.']],
    ['가상자산 거래소 이상거래는 어디에 보고하나요?', ['FIU에 보고합니다. ', '근거는 특정금융정보법 제9조입니다.']],
  ];

  env.click('mic');
  assert.equal(env.recs.length, 1, 'first mic tap opens a recognition session');
  env.advance(20);
  assert.equal(env.state().listening, true);
  assert.equal(env.ids.mic.classList.contains('rec'), true);

  turns.forEach(([said, chunks], i) => {
    const rec = env.recs[env.recs.length - 1];
    assert.equal(rec.started, true, `turn ${i + 1} recognizer started`);
    env.fireResult(rec, said.slice(0, 6), false);        // interim
    assert.equal(env.ids.text.value, said.slice(0, 6));
    env.fireResult(rec, said, true);                      // final
    assert.equal(env.ws.sentOfType('user').length, i + 1, `turn ${i + 1} text sent`);
    assert.equal(env.ws.sentOfType('user')[i].text, said);
    assert.equal(rec.aborted, true, `turn ${i + 1}: recognizer aborted before TTS`);
    assert.equal(env.state().listening, false);

    const spokenBefore = env.spoken.length;
    env.reply(chunks);
    // the whole answer is spoken once — not just the first token frame
    assert.equal(env.spoken.length, spokenBefore + 1, `turn ${i + 1}: one utterance per answer`);
    assert.equal(env.spoken[env.spoken.length - 1], chunks.join('').trim());
    const lastBubble = env.ids.transcript.lastElementChild;
    assert.equal(lastBubble.textContent, chunks.join('').trim());
    assert.equal(env.state().speaking, true);

    env.advance(600);                                     // TTS ends
    assert.equal(env.state().speaking, false);
    env.advance(300);                                     // + 220 ms re-arm delay
    assert.equal(env.recs.length, i + 2, `turn ${i + 1}: next recognizer auto-started`);
    assert.equal(env.recs[i + 1].started, true);
    env.advance(20);
    assert.equal(env.state().listening, true, `turn ${i + 1}: listening again`);
    assert.equal(env.ids.mic.textContent, '⏹ 인식 중');
  });

  assert.equal(env.ws.sentOfType('user').length, 3);
  assert.ok(env.cancels <= 8, 'a cancel per speak, not a cancel storm');
  noErrors(env, 'three turns');
};

scenarios['token frames that lost their trailing space are still separated'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  env.fireResult(env.recs[0], '현금 900만 원 나눠 넣었어요', true);
  // a frame without the protocol's trailing space: the page must not glue
  // two sentences together into "…대상입니다.현금 등…"
  env.reply(['보고 대상입니다.', '현금 등 1천만 원 이상입니다.']);
  assert.equal(env.ids.transcript.lastElementChild.textContent,
               '보고 대상입니다. 현금 등 1천만 원 이상입니다.');
  assert.equal(env.spoken[env.spoken.length - 1],
               '보고 대상입니다. 현금 등 1천만 원 이상입니다.');
  noErrors(env, 'token spacing');
};

scenarios['a TTS onend that never fires still re-arms the mic (fallback timer)'] = () => {
  const env = makeEnv({ tts: 'no-end' });
  env.startCall();
  env.advance(500);
  env.click('mic');
  env.advance(20);
  const rec1 = env.recs[0];
  env.fireResult(rec1, '현금 천만 원 들어왔어요', true);
  env.reply(['현금 천만 원은 고액현금거래 보고 대상입니다.']);
  assert.equal(env.state().speaking, true);
  // onstart fired, onend never will; the fallback is 23 chars * 190 ms + 1500 ms
  env.advance(6500);
  assert.equal(env.state().speaking, false, 'fallback timer released the speaker');
  assert.ok(env.recs.length >= 2, 'next recognition session opened');
  env.advance(20);
  assert.equal(env.state().listening, true);
  noErrors(env, 'onend missing');
};

scenarios['a blocked synthesizer (never starts) does not hold the microphone hostage'] = () => {
  const env = makeEnv({ tts: 'never-start' });
  env.startCall();
  env.advance(2500);                                      // greeting start-watchdog fires
  assert.equal(env.state().speaking, false);
  assert.equal(env.state().status.includes('마이크를 누르고'), true);
  env.click('mic');
  env.advance(20);
  env.fireResult(env.recs[0], '가상자산 이상거래 신고는요?', true);
  env.reply(['가상자산 거래소는 FIU에 보고합니다.']);
  env.advance(1900);                                      // TTS_START_TIMEOUT 1800 + re-arm
  assert.equal(env.state().speaking, false);
  env.advance(400);
  assert.equal(env.recs.length, 2, 're-armed even though TTS never started');
  env.advance(20);
  assert.equal(env.state().listening, true);
  noErrors(env, 'never-start');
};

scenarios['InvalidStateError from start() is retried instead of swallowed'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.recBehaviors.push({ throw: true, name: 'InvalidStateError' });
  env.click('mic');
  assert.equal(env.recs.length, 1);
  assert.equal(env.recs[0].started, false);
  assert.equal(env.state().error, 'InvalidStateError');
  env.advance(360);                                       // retry after 350 ms
  assert.equal(env.recs.length, 2, 'a fresh recognizer was created for the retry');
  assert.equal(env.recs[1].started, true);
  env.advance(20);
  assert.equal(env.state().listening, true);
  noErrors(env, 'InvalidStateError retry');
};

scenarios['a stale recognizer event cannot reset the new session'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  const first = env.recs[0];
  // the page detaches the old instance when it aborts it
  env.fireResult(first, '현금 900만 원', true);
  assert.equal(first.onend, null);
  assert.equal(first.onresult, null);
  env.reply(['현금 900만 원은 보고 대상이 아닙니다.']);
  env.advance(900);
  assert.equal(env.recs.length, 2);
  env.advance(20);
  // late events from the aborted instance must be ignored
  const late = { onend: null };
  env.fireEnd(late);
  assert.equal(env.state().listening, true);
  noErrors(env, 'stale events');
};

scenarios['tapping the mic over the answer (barge-in) stops TTS and listens at once'] = () => {
  const env = makeEnv({ tts: 'manual' });
  env.startCall();
  env.advance(20);
  // finish the greeting manually
  const greet = env.activeUtterance;
  assert.ok(greet, 'greeting utterance queued');
  greet.onstart && greet.onstart({});
  env.activeUtterance = null;
  greet.onend && greet.onend({});
  env.advance(300);
  assert.equal(env.state().listening, false);

  env.click('mic');
  env.advance(20);
  env.fireResult(env.recs[0], '신규 계좌로 오천만 원이 들어왔어요', true);
  env.reply(['신규 계좌로 오천만 원 입금은 전형적인 대포통장 의심 거래입니다.']);
  assert.equal(env.state().speaking, true);
  const cancels = env.cancels;
  env.click('mic');                                       // caller interrupts
  assert.equal(env.cancels > cancels, true);
  assert.equal(env.state().speaking, false);
  assert.equal(env.recs.length, 2);
  env.advance(20);
  assert.equal(env.state().listening, true, 'listening right after barge-in');
  noErrors(env, 'barge-in');
};

scenarios['no-speech resets the button and keeps continuous listening'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  const rec = env.recs[0];
  env.fireError(rec, 'no-speech');
  assert.equal(env.state().listening, false);
  assert.equal(env.ids.mic.classList.contains('rec'), false);
  assert.equal(env.ids.mic.textContent, '🎙 말하기');
  env.advance(520);                                       // 500 ms + onstart
  assert.equal(env.recs.length, 2, 'auto-listen kept going after a silent attempt');
  env.advance(10);
  assert.equal(env.state().listening, true);
  noErrors(env, 'no-speech');
};

scenarios['a microphone permission refusal stops auto listening with a message'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  env.fireError(env.recs[0], 'not-allowed');
  assert.equal(env.state().autoListen, false);
  assert.equal(env.ids.mic.classList.contains('rec'), false);
  assert.ok(env.ids.transcript.lastElementChild.textContent.includes('마이크'));
  env.advance(3000);
  assert.equal(env.recs.length, 1, 'no retry loop after a refusal');
  noErrors(env, 'not-allowed');
};

scenarios['a recognizer that opens but never hears a word is released (deaf session watchdog)'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  const rec = env.recs[0];
  assert.equal(env.state().listening, true);
  env.advance(8100);                                      // silence watchdog 8000 ms
  assert.equal(rec.aborted, true);
  assert.equal(env.state().listening, false);
  assert.equal(env.state().autoListen, false);
  assert.ok(env.ids.transcript.lastElementChild.textContent.includes('응답하지 않았어요'));
  noErrors(env, 'deaf session');
};

scenarios['a session that never reaches onstart is released too'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.recBehaviors.push({ autoStart: false });
  env.click('mic');
  env.advance(3100);                                      // REC_START_TIMEOUT 3000 ms
  assert.equal(env.recs[0].aborted, true);
  assert.equal(env.state().listening, false);
  assert.equal(env.state().autoListen, false);
  noErrors(env, 'no onstart');
};

scenarios['interim text survives an early onend so the caller can send it by hand'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  const rec = env.recs[0];
  env.fireResult(rec, '현금 천만 원 들어왔는데', false);
  env.fireEnd(rec);
  assert.equal(env.ids.text.value, '현금 천만 원 들어왔는데');
  assert.equal(env.ws.sentOfType('user').length, 0);
  assert.ok(env.state().status.includes('보내기'));
  // manual send still works
  env.click('send');
  assert.equal(env.ws.sentOfType('user').length, 1);
  noErrors(env, 'interim kept');
};

scenarios['agent speech while the mic is open aborts recognition first'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  const rec = env.recs[0];
  assert.equal(env.state().listening, true);
  // e.g. a server-side prompt arrives while the caller is still thinking
  env.reply(['계속 계시나요?']);
  assert.equal(rec.aborted, true, 'mic released before the synthesizer starts');
  assert.equal(env.state().listening, false);
  assert.equal(env.state().speaking, true);
  env.advance(900);
  env.advance(20);
  assert.equal(env.state().listening, true, 'listens again after the prompt');
  noErrors(env, 'agent over mic');
};

scenarios['closing the call tears down mic and synthesizer, and a new call starts clean'] = () => {
  const env = makeEnv({ tts: 'auto' });
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  env.ws.push({ kind: 'end', handoff: '' });
  assert.equal(env.recs[0].aborted, true);
  assert.equal(env.state().speaking, false);
  assert.equal(env.state().listening, false);
  assert.equal(env.ids.mic.disabled, true);
  assert.equal(env.ids.start.disabled, false);
  // second call on the same page
  env.startCall();
  env.advance(1000);
  env.click('mic');
  env.advance(20);
  assert.equal(env.recs.length, 2);
  assert.equal(env.state().listening, true);
  noErrors(env, 'reconnect');
};

let failed = 0;
for (const [name, fn] of Object.entries(scenarios)) {
  try {
    fn();
    console.log('ok - ' + name);
  } catch (e) {
    failed++;
    console.error('FAIL - ' + name + '\n' + (e && e.stack || e));
  }
}
if (failed) {
  console.error(`\n${failed} scenario(s) failed`);
  process.exit(1);
}
console.log(`\n${Object.keys(scenarios).length} client scenarios passed`);
