"""A file-backed spend ledger that caps the total cost of many Harbor trials.

A benchmark job runs many trials, often in parallel processes, and each trial
only knows its own ``max_cost_usd``. The ledger adds a hard cap across trials
and across jobs: every live trial reserves its per-trial cap before the first
model call, and settles the reservation with its real cost when it ends.

The file is locked with ``fcntl.flock`` for each read-modify-write, so
concurrent trials on one host never grant more than the cap. A trial that
crashes before settling keeps its full reservation, which errs on the side of
spending less.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

MIN_GRANT_USD = 0.005
"""Smallest per-trial budget worth starting a trial for."""


class SpendCapReachedError(RuntimeError):
    """Raised when the ledger has no budget left for another trial."""


@dataclass(frozen=True)
class Reservation:
    """Budget granted to one trial."""

    entry_id: str
    granted_usd: float


class SpendLedger:
    """Cap the total spend of every trial that shares one ledger file.

    Args:
        path: JSON ledger file. Created on first use.
        cap_usd: Total cap. Fixed when the file is created; a later caller
            may pass the same or a lower cap, never a higher one.
    """

    def __init__(self, path: str | Path, cap_usd: float) -> None:
        if cap_usd <= 0:
            msg = "The spend cap must be positive."
            raise ValueError(msg)
        self.path = Path(path).expanduser()
        self.cap_usd = float(cap_usd)

    @contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                raw = fh.read()
                data: dict[str, Any] = (
                    json.loads(raw) if raw.strip() else {"cap_usd": self.cap_usd, "entries": []}
                )
                if self.cap_usd > float(data["cap_usd"]) + 1e-9:
                    msg = (
                        f"Ledger {self.path} was created with a ${data['cap_usd']:.2f} cap; "
                        f"refusing to raise it to ${self.cap_usd:.2f}."
                    )
                    raise ValueError(msg)
                data["cap_usd"] = min(float(data["cap_usd"]), self.cap_usd)
                yield data
                fh.seek(0)
                fh.truncate()
                fh.write(json.dumps(data, indent=2))
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _committed(data: dict[str, Any]) -> float:
        total = 0.0
        for entry in data["entries"]:
            if entry["status"] == "open":
                total += float(entry["reserved_usd"])
            else:
                total += float(entry["actual_usd"])
        return total

    def reserve(self, requested_usd: float, *, label: str = "") -> Reservation:
        """Reserve up to *requested_usd* for one trial.

        Returns:
            The reservation. Its ``granted_usd`` may be lower than requested
            when little budget is left; use it as the trial's cost cap.

        Raises:
            SpendCapReachedError: Less than :data:`MIN_GRANT_USD` is left.
        """
        if requested_usd <= 0:
            msg = "A trial on a spend ledger needs a positive max_cost_usd."
            raise ValueError(msg)
        with self._locked() as data:
            remaining = float(data["cap_usd"]) - self._committed(data)
            granted = round(min(requested_usd, remaining), 6)
            if granted < MIN_GRANT_USD:
                msg = (
                    f"Spend cap reached: ${self._committed(data):.4f} of "
                    f"${data['cap_usd']:.2f} is spent or reserved in {self.path}."
                )
                raise SpendCapReachedError(msg)
            entry_id = uuid.uuid4().hex
            data["entries"].append(
                {
                    "id": entry_id,
                    "label": label,
                    "status": "open",
                    "reserved_usd": granted,
                    "actual_usd": None,
                    "opened_at": time.time(),
                }
            )
        return Reservation(entry_id=entry_id, granted_usd=granted)

    def settle(self, reservation: Reservation, actual_usd: float) -> None:
        """Replace a reservation with the trial's real cost."""
        with self._locked() as data:
            for entry in data["entries"]:
                if entry["id"] == reservation.entry_id:
                    entry["status"] = "settled"
                    entry["actual_usd"] = round(float(actual_usd), 6)
                    entry["settled_at"] = time.time()
                    return
        msg = f"Unknown reservation {reservation.entry_id} in {self.path}."
        raise KeyError(msg)

    def committed_usd(self) -> float:
        """Return settled cost plus open reservations."""
        with self._locked() as data:
            return self._committed(data)


__all__ = ["MIN_GRANT_USD", "Reservation", "SpendCapReachedError", "SpendLedger"]
