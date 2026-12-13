"""同一Python进程内的可重复通信链路仿真。"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Generic, TypeVar

from .contracts_communication import CommunicationMetrics

Payload = TypeVar('Payload')


@dataclass
class _QueuedMessage(Generic[Payload]):
    sender: str
    receiver: str
    payload: Payload
    sent_iteration: int


class SimulatedCommunicationChannel(Generic[Payload]):
    def __init__(self) -> None:
        self.metrics = CommunicationMetrics()
        self._queue: list[_QueuedMessage[Payload]] = []

    def send(self, sender: str, receiver: str, payload: Payload, iteration: int) -> None:
        self.metrics.sent += 1
        self._queue.append(_QueuedMessage(sender, receiver, copy.deepcopy(payload), iteration))

    def receive(self, receiver: str, iteration: int) -> list[_QueuedMessage[Payload]]:
        ready = [
            item for item in self._queue
            if item.receiver == receiver and item.sent_iteration <= iteration
        ]
        if ready:
            ready_ids = {id(item) for item in ready}
            self._queue = [item for item in self._queue if id(item) not in ready_ids]
            self.metrics.delivered += len(ready)
        return sorted(ready, key=lambda item: item.sent_iteration)
