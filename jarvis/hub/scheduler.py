"""Background scheduler polling SQLite reminders and running cognitive sleep consolidation."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from jarvis.hub.memory import MemoryStore
from jarvis.logging_setup import get_logger

log = get_logger("jarvis.scheduler")


class ReminderScheduler:
    """Polls due reminders and periodically triggers cognitive sleep consolidation."""

    def __init__(
        self,
        memory: MemoryStore,
        on_due: Callable[[Dict[str, Any]], Awaitable[None]],
        *,
        on_sleep_cycle: Optional[Callable[[], Awaitable[Any]]] = None,
        poll_interval: float = 10.0,
        sleep_interval: float = 1800.0,
    ):
        self.memory = memory
        self.on_due = on_due
        self.on_sleep_cycle = on_sleep_cycle
        self.poll_interval = poll_interval
        self.sleep_interval = sleep_interval
        self._last_sleep = time.monotonic()
        self._task: asyncio.Task | None = None
        self._running = False

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._loop(), name="jarvis-reminder-scheduler")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def check_once(self) -> int:
        due = self.memory.get_due_reminders()
        for rem in due:
            try:
                await self.on_due(rem)
                self.memory.mark_reminder_notified(int(rem["id"]))
            except Exception as exc:
                log.warning("Failed dispatching reminder #%s: %s", rem.get("id"), exc)
        return len(due)

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.check_once()
                if self.on_sleep_cycle and (time.monotonic() - self._last_sleep) >= self.sleep_interval:
                    self._last_sleep = time.monotonic()
                    await self.on_sleep_cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Scheduler error: %s", exc)
            await asyncio.sleep(self.poll_interval)
