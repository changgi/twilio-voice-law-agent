"""How an answer ends: a finished sentence, and audio that is not cut."""

import asyncio
import time

import pytest

from app.agent import Turn
from app.config import Settings
from app.session import CallSession, Stats


class Recorder:
    def __init__(self) -> None:
        self.frames = []

    async def __call__(self, msg):
        self.frames.append(msg)


def make_session(**overrides):
    recorder = Recorder()
    settings = Settings(**overrides)
    session = CallSession("CA-end", recorder, _NoAgent(), settings, Stats())
    return session, recorder


class _NoAgent:
    """The speech path never asks the brain anything."""


@pytest.mark.asyncio
async def test_an_unfinished_last_line_is_spoken_as_a_finished_sentence():
    session, recorder = make_session(playout_tail=False)
    await session._speak(Turn(["지금까지 내용이 필요하시면"], intent="case"), time.perf_counter())
    last = [f for f in recorder.frames if f.get("type") == "text"][-1]
    assert last["token"].strip().endswith(".")
    assert last["token"].strip() == "지금까지 내용이 필요하시면."


@pytest.mark.asyncio
async def test_the_last_frame_carries_last_true_exactly_once():
    session, recorder = make_session(playout_tail=False)
    await session._speak(Turn(["첫 문장입니다.", "마지막 문장입니다."], intent="case"),
                         time.perf_counter())
    texts = [f for f in recorder.frames if f.get("type") == "text"]
    assert sum(1 for f in texts if f.get("last")) == 1
    assert texts[-1]["last"] is True


@pytest.mark.asyncio
async def test_the_call_waits_out_the_audio_it_has_queued():
    session, _ = make_session(playout_tail=True, playout_pad_s=0.2, playout_sec_per_char=0.01)
    started = time.perf_counter()
    await session._wait_for_playback(["가" * 30])
    elapsed = time.perf_counter() - started
    assert 0.45 <= elapsed < 2.0          # 0.2 pad + 0.3 speech


@pytest.mark.asyncio
async def test_an_interrupt_ends_the_wait_early():
    session, _ = make_session(playout_tail=True, playout_pad_s=5.0, playout_sec_per_char=0.0)
    session._stop_speaking.set()
    started = time.perf_counter()
    await session._wait_for_playback(["가" * 30])
    assert time.perf_counter() - started < 0.5


@pytest.mark.asyncio
async def test_the_playout_guard_can_be_switched_off():
    session, _ = make_session(playout_tail=False, playout_pad_s=5.0, playout_sec_per_char=0.0)
    started = time.perf_counter()
    await session._wait_for_playback(["가" * 30])
    assert time.perf_counter() - started < 0.2
