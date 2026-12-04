"""Deadline-aware FIFO queues for divisible batches of critical and normal bits."""
from __future__ import annotations

from collections import deque
from math import inf

from paph.execution.handover import time_reached
from paph.simulation.types import QueueBatch


class BitQueue:
    __slots__ = ("deadline_s", "capacity_bits", "bits", "generated_bits", "delivered_bits", "dropped_bits", "_batches")

    def __init__(self, deadline_s: float, capacity_bits: float = inf) -> None:
        self.deadline_s = deadline_s
        self.capacity_bits = capacity_bits
        self.bits = self.generated_bits = self.delivered_bits = self.dropped_bits = 0.0
        self._batches: deque[QueueBatch] = deque()

    @property
    def next_expiry(self) -> float | None:
        return self._batches[0].expires_s if self._batches else None

    def snapshot(self) -> tuple[QueueBatch, ...]:
        return tuple(self._batches)

    def enqueue(self, bits: float, at_s: float) -> float:
        if bits <= 0:
            return 0.0
        self.expire(at_s)
        kept = min(bits, max(0.0, self.capacity_bits - self.bits))
        self.generated_bits += bits
        if kept:
            self._batches.append(QueueBatch(at_s, at_s + self.deadline_s, kept))
            self.bits += kept
        overflow = bits - kept
        self.dropped_bits += overflow
        return overflow

    def expire(self, now: float) -> float:
        dropped = 0.0
        while self._batches and time_reached(now, self._batches[0].expires_s):
            dropped += self._batches.popleft().bits
        if dropped:
            self.bits = max(0.0, self.bits - dropped) if self._batches else 0.0
            self.dropped_bits += dropped
        return dropped

    def serve(self, bits: float, at_s: float) -> tuple[QueueBatch, ...]:
        """Remove up to bits, returning original arrival/expiry and actual volume in order."""
        self.expire(at_s)
        consumed: list[QueueBatch] = []
        delivered = 0.0
        while bits > 0 and self._batches:
            batch = self._batches[0]
            if bits < batch.bits:
                self._batches[0] = QueueBatch(batch.arrived_s, batch.expires_s, batch.bits - bits)
                consumed.append(QueueBatch(batch.arrived_s, batch.expires_s, bits))
                delivered += bits
                break
            self._batches.popleft()
            consumed.append(batch)
            delivered += batch.bits
            bits -= batch.bits
        if delivered:
            self.bits = max(0.0, self.bits - delivered) if self._batches else 0.0
            self.delivered_bits += delivered
        return tuple(consumed)


class TrafficQueues:
    __slots__ = ("critical", "normal", "critical_bps")

    def __init__(self, normal_capacity_bits: float) -> None:
        self.critical = BitQueue(0.5)
        self.normal = BitQueue(2.0, normal_capacity_bits)
        self.critical_bps = 0.0

    def enqueue(self, now: float, dt: float, critical_bps: float, normal_bps: float) -> None:
        self.critical_bps = critical_bps
        self.critical.enqueue(dt * critical_bps, now)
        self.normal.enqueue(dt * normal_bps, now)

    def expire(self, now: float) -> tuple[float, float]:
        return self.critical.expire(now), self.normal.expire(now)
