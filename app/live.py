"""In-memory live feed for the judgement desk (``/desk``).

Why this exists
---------------
A judge can hear the agent on the phone, but they cannot see *why* it said what
it said.  The desk page shows the same turn the caller is hearing: the masked
sentence that arrived, the verdicts, the articles cited, the facts the case is
built from, and the privacy counters.

Privacy contract (unchanged by this module)
------------------------------------------
* Every text kept here has already passed through ``privacy.mask``; the raw
  prompt is never put in an event.
* Events live only in this process's memory.  They are bounded, replaced on the
  next call, and never written to disk or a database, so
  ``raw_chars_stored`` stays 0.
* A dashboard is optional: with no subscriber the publishing path costs one
  dictionary append.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

MAX_EVENTS = 400


class LiveBus:
    """Fan-out of call events to any number of dashboards (SSE)."""

    def __init__(self) -> None:
        self._subscribers: List[asyncio.Queue] = []
        self._events: List[Dict[str, Any]] = []
        self._call: Optional[Dict[str, Any]] = None
        self._started = time.time()

    # -- publishing -------------------------------------------------------
    async def publish(self, event: Dict[str, Any]) -> None:
        if event.get("kind") == "call_started":
            # A new call starts a new transcript; the previous one is gone.
            self._events = []
            self._call = {"call_sid": event.get("call_sid", ""),
                          "started_at": time.time(),
                          "tenant": event.get("tenant", "")}
            event = {**event, "at": time.time()}
        else:
            event = {**event, "at": time.time()}
        self._events.append(event)
        del self._events[:-MAX_EVENTS]
        if event["kind"] in ("ended", "handoff"):
            if self._call is not None:
                self._call["ended_at"] = event["at"]
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A slow browser tab must never slow a phone call down.
                pass

    # -- subscribers ------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        try:
            self._subscribers.remove(queue)
        except ValueError:
            pass

    def snapshot(self) -> Dict[str, Any]:
        return {"events": list(self._events), "call": self._call,
                "subscribers": len(self._subscribers), "uptime_s": round(time.time() - self._started, 1)}
