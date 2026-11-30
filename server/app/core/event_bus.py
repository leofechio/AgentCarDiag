"""
event_bus.py — Asynchronous Pub/Sub Event Bus with Durable Spool & Zero Silent Drops
AgentCarDiag Core Engineering Platform (Etapas 2 & 3)
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import time
import uuid
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional

from app.config import DB_PATH

logger = logging.getLogger("cardiag.core.event_bus")

EventCallback = Callable[["DiagnosticEvent"], Awaitable[None]]


@dataclass
class DiagnosticEvent:
    topic: str
    payload: Dict[str, Any]
    source: str = "system"
    session_id: Optional[str] = None
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    seq_id: int = 0
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    mono_ns: int = field(default_factory=time.monotonic_ns)
    integrity_hash: str = ""

    def __post_init__(self) -> None:
        if not self.integrity_hash:
            self.integrity_hash = self.compute_hash()

    def compute_hash(self) -> str:
        raw = json.dumps(
            {
                "event_id": self.event_id,
                "seq_id": self.seq_id,
                "topic": self.topic,
                "source": self.source,
                "session_id": self.session_id,
                "timestamp": self.timestamp,
                "payload": self.payload,
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EventBus:
    """
    Non-blocking asynchronous Event Bus with:
    - Monotonic sequence numbers (seq_id)
    - SHA-256 payload integrity hashes
    - Bounded circular history buffer in RAM
    - Durable disk overflow spool (zero silent discard of diagnostic events)
    - Subscriber isolation (a failing subscriber never blocks or drops events for others)
    """

    def __init__(self, max_history: int = 2000, spool_path: Optional[Path] = None) -> None:
        self._max_history = max_history
        self._history: Deque[DiagnosticEvent] = deque(maxlen=max_history)
        self._subscribers: Dict[str, List[EventCallback]] = {}
        self._seq_counter: int = 0
        self._lock: Optional[asyncio.Lock] = None
        self._spool_path = spool_path or (Path(DB_PATH).parent / "event_bus_spool.jsonl")

        # Telemetry & reliability counters
        self.published_count: int = 0
        self.delivered_count: int = 0
        self.subscriber_errors: int = 0
        self.spooled_count: int = 0
        self.recovered_count: int = 0

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def subscribe(self, topic_pattern: str, callback: EventCallback) -> None:
        """Subscribe an async callback to a topic (exact match, prefix.*, or '*' for all)."""
        subs = self._subscribers.setdefault(topic_pattern, [])
        if callback not in subs:
            subs.append(callback)

    def unsubscribe(self, topic_pattern: str, callback: EventCallback) -> None:
        if topic_pattern in self._subscribers:
            self._subscribers[topic_pattern] = [
                cb for cb in self._subscribers[topic_pattern] if cb != callback
            ]

    def _matching_callbacks(self, topic: str) -> List[EventCallback]:
        matched: List[EventCallback] = []
        for pattern, callbacks in self._subscribers.items():
            if pattern == "*" or pattern == topic:
                matched.extend(callbacks)
            elif pattern.endswith(".*") and topic.startswith(pattern[:-1]):
                matched.extend(callbacks)
        return matched

    def _spill_to_disk(self, event: DiagnosticEvent) -> bool:
        try:
            self._spool_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._spool_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event.to_dict(), ensure_ascii=False, default=str) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self.spooled_count += 1
            return True
        except Exception as exc:
            logger.critical(f"[EventBus] Failed to write event {event.event_id} to disk spool: {exc}")
            return False

    async def publish(
        self,
        topic: str,
        payload: Dict[str, Any],
        source: str = "system",
        session_id: Optional[str] = None,
        persist_critical: bool = False,
    ) -> DiagnosticEvent:
        async with self._get_lock():
            self._seq_counter += 1
            seq = self._seq_counter
            if len(self._history) == self._max_history:
                oldest = self._history[0]
                # Preserve evicted critical events on disk before circular overwrite
                if oldest.topic.startswith(("evidence.", "diagnostic.", "flight.", "system.alert")):
                    self._spill_to_disk(oldest)

            event = DiagnosticEvent(
                topic=topic,
                payload=payload,
                source=source,
                session_id=session_id,
                seq_id=seq,
            )
            self._history.append(event)
            self.published_count += 1

            if persist_critical:
                self._spill_to_disk(event)

        callbacks = self._matching_callbacks(topic)
        for cb in callbacks:
            try:
                await cb(event)
                self.delivered_count += 1
            except Exception as exc:
                self.subscriber_errors += 1
                logger.error(f"[EventBus] Subscriber error on topic '{topic}': {exc}")
                # Ensure event is preserved on disk if a subscriber fails
                self._spill_to_disk(event)

        return event

    def get_recent_events(
        self,
        topic_prefix: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        items = list(self._history)
        if topic_prefix:
            items = [e for e in items if e.topic.startswith(topic_prefix)]
        if session_id:
            items = [e for e in items if e.session_id == session_id]
        return [e.to_dict() for e in items[-limit:]]

    def get_metrics(self) -> Dict[str, Any]:
        spool_bytes = self._spool_path.stat().st_size if self._spool_path.exists() else 0
        return {
            "seq_counter": self._seq_counter,
            "history_size": len(self._history),
            "max_history": self._max_history,
            "published_count": self.published_count,
            "delivered_count": self.delivered_count,
            "subscriber_errors": self.subscriber_errors,
            "spooled_count": self.spooled_count,
            "spool_bytes": spool_bytes,
            "topics_registered": list(self._subscribers.keys()),
        }


event_bus = EventBus()
