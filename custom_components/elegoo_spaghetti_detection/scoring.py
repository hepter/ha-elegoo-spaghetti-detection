"""Smoothed failure score over several snapshots.

One suspicious box is weak evidence: lighting, a purge line or a busy background
can each produce one. Following Obico's guidance, the score is an exponentially
weighted average with a span of 12 snapshots, taken about 10 seconds apart.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from .const import (
    CLEAR_SNAPSHOTS,
    CONFIRMATION_PAUSE,
    MAX_CONFIRMATION_REQUESTS,
    MAX_CONFIRMATIONS,
)

SMOOTHING_SPAN = 12
SMOOTHING_WEIGHT = 2 / (SMOOTHING_SPAN + 1)
# Obico waits for 1.75 times the alert level before it pauses a printer.
CRITICAL_FACTOR = 1.75
# So many of the last 12 snapshots must be above the failure threshold themselves. On a
# busy background the average alone can already be close to it.
DETECTED_SNAPSHOTS = 2
CRITICAL_SNAPSHOTS = 3
MAX_FRAME_SCORE = 2.0
# Longer than an outage with a few failed checks, so it does not hide a failure.
STALE_AFTER = timedelta(minutes=10)
# The average only approaches a steady score. When the latest snapshot is at the level
# itself, the average counts as reached a bit earlier.
ALMOST = 0.99


class SmoothedScore:
    """Average the snapshot scores of one print."""

    def __init__(self) -> None:
        self.value = 0.0
        self._last_score = 0.0
        self._last_added: datetime | None = None
        self._clear_snapshots = 0
        self._bad_snapshots: deque[bool] = deque(maxlen=SMOOTHING_SPAN)

    def add(
        self,
        frame_score: float,
        *,
        warning_threshold: float,
        failure_threshold: float,
        now: datetime,
    ) -> bool:
        """Add the score of one snapshot taken now.

        It is capped so that one snapshot alone stays below the failure threshold.
        Several clear snapshots in a row settle the matter, so false alarms far apart
        do not add up. Return whether older snapshots were dropped after a long gap.
        """
        stale = self._last_added is not None and now - self._last_added > STALE_AFTER
        if stale:
            self.value = 0.0
            self._bad_snapshots.clear()
        self._bad_snapshots.append(frame_score >= failure_threshold)
        self._last_added = now
        frame_score = min(
            frame_score, MAX_FRAME_SCORE, 0.95 * failure_threshold / SMOOTHING_WEIGHT
        )
        self._last_score = frame_score
        self.value += SMOOTHING_WEIGHT * (frame_score - self.value)
        if frame_score >= warning_threshold:
            self._clear_snapshots = 0
        else:
            self._clear_snapshots += 1
            if self._clear_snapshots >= CLEAR_SNAPSHOTS:
                self.value = min(self.value, frame_score)
                self._bad_snapshots.clear()
        return stale

    def reaches(self, threshold: float, bad_snapshots: int = 0) -> bool:
        """Return whether the average and enough single snapshots are that high."""
        if sum(self._bad_snapshots) < bad_snapshots:
            return False
        if self._last_score >= threshold:
            threshold *= ALMOST
        return self.value >= threshold

    def reset(self) -> None:
        """Forget all snapshots."""
        self.value = 0.0
        self._clear_snapshots = 0
        self._bad_snapshots.clear()
        self._last_added = None


class CloserLook:
    """Decide how long a suspicious picture is checked more often.

    It ends when the picture is fine again. If it stays undecided there is a break,
    so a camera with a busy background is not used all the time. Snapshots that were
    judged and requests to the camera are limited separately: a short outage must not
    use up the checks, and an unstable camera must not be asked again and again.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget the current picture."""
        self.active = False
        self._checks_left = 0
        self._requests_left = 0
        self._clear_snapshots = 0
        self._break_until: datetime | None = None

    def add(
        self, *, suspicious: bool, clear: bool, started_over: bool, now: datetime
    ) -> None:
        """Take the latest snapshot into account."""
        self._clear_snapshots = self._clear_snapshots + 1 if clear else 0
        if self.active:
            self._checks_left -= 1
            if started_over:
                # Errors have slowed the requests down during such a long gap.
                self._checks_left = MAX_CONFIRMATIONS
                self._requests_left = MAX_CONFIRMATION_REQUESTS
            if self._clear_snapshots >= CLEAR_SNAPSHOTS:
                self.active = False
            elif not self._checks_left:
                self._take_break(now)
        elif suspicious and (self._break_until is None or now >= self._break_until):
            self.active = True
            self._checks_left = MAX_CONFIRMATIONS
            self._requests_left = MAX_CONFIRMATION_REQUESTS

    def count_request(self) -> None:
        """Count a request to the camera."""
        self._requests_left -= 1

    def wants_check(self, now: datetime) -> bool:
        """Return whether another quick check should follow."""
        if self.active and self._requests_left <= 0:
            self._take_break(now)
        return self.active

    def _take_break(self, now: datetime) -> None:
        """Leave the camera alone after an undecided round."""
        self.active = False
        self._break_until = now + timedelta(seconds=CONFIRMATION_PAUSE)
