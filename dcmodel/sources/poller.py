"""Polling a source in a background thread, handing readings over through a queue."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Sequence

from ..entities import Rack, Server
from ..telemetry import SensorReading, TelemetryStore
from .base import TelemetrySource

log = logging.getLogger(__name__)


class Poller:
    """Calls ``source.poll()`` every ``interval_s`` seconds on its own thread.

    The readings go to ``self.queue``; the UI thread calls drain() (e.g. once per frame) to
    move them into the store, so the store and the scene are only changed on that thread.
    """

    def __init__(
        self,
        source: TelemetrySource,
        devices: Sequence[Server | Rack] | Callable[[], Sequence[Server | Rack]],
        interval_s: float = 5.0,
    ) -> None:
        self.source = source
        self._devices = devices
        self.interval_s = interval_s
        self.queue: queue.Queue[list[SensorReading]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _device_list(self) -> Sequence[Server | Rack]:
        return self._devices() if callable(self._devices) else self._devices

    def poll_once(self) -> None:
        try:
            self.queue.put(self.source.poll(self._device_list()))
        except Exception:  # a source should not raise, but keep the thread alive if it does
            log.exception("polling %s failed", getattr(self.source, "name", self.source))

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.interval_s)

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="telemetry-poller", daemon=True)
            self._thread.start()

    def stop(self, timeout: float | None = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def drain(self, store: TelemetryStore) -> set[str]:
        """Move everything queued into the store; returns the ids of servers that changed."""
        changed: set[str] = set()
        while True:
            try:
                batch = self.queue.get_nowait()
            except queue.Empty:
                return changed
            changed |= store.ingest(batch)
