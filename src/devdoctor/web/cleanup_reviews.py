"""Short-lived, local references to entries proposed for cleanup review."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from devdoctor.types import Entry, Report, Risk, cleanup_action_argv

REVIEW_TTL_SECONDS = 15 * 60
MAX_REVIEWS = 64
MAX_ENTRIES_PER_PROVIDER = 2


@dataclass(frozen=True)
class CleanupReview:
    providers: tuple[str, ...]
    report: Report
    expires_at: float

    def permits(self, ids: list[str]) -> bool:
        reviewable = {entry.id for entry in self.report.entries if _reviewable(entry)}
        return set(ids) <= reviewable

    def matches(self, current: list[Entry]) -> bool:
        proposed = {entry.id: entry for entry in self.report.entries}
        return all(_review_state(entry) == _review_state(proposed[entry.id]) for entry in current)


def _reviewable(entry: Entry) -> bool:
    return entry.risk is not Risk.DANGEROUS and any(
        cleanup_action_argv(action) for action in entry.cleanup_actions()
    )


def _review_state(entry: Entry) -> tuple[object, ...]:
    # Ignore access/ownership display metadata. A changed estimate, target, or
    # operation should be seen in a new review before starting a job.
    return (
        entry.provider,
        entry.path,
        entry.risk,
        entry.mtime,
        entry.footprint_bytes,
        entry.reclaimable_bytes,
        entry.cleanup_actions(),
        entry.covers,
    )


class CleanupReviews:
    """Owned by the app's event loop. Nothing is stored on disk."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._reviews: dict[str, CleanupReview] = {}

    def create(self, providers: tuple[str, ...], report: Report) -> str:
        now = self._clock()
        self._reviews = {
            token: review for token, review in self._reviews.items() if review.expires_at > now
        }
        if len(self._reviews) == MAX_REVIEWS:
            del self._reviews[next(iter(self._reviews))]
        # A provider recommendation names the largest findings, not every
        # cache or worktree the provider happens to return.
        by_provider = report.by_provider()
        report.entries = [
            entry
            for provider in providers
            for entry in by_provider.get(provider, [])[:MAX_ENTRIES_PER_PROVIDER]
        ]
        token = secrets.token_urlsafe(24)
        self._reviews[token] = CleanupReview(providers, report, now + REVIEW_TTL_SECONDS)
        return token

    def get(self, token: str) -> CleanupReview | None:
        review = self._reviews.get(token)
        if review is not None and self._clock() >= review.expires_at:
            del self._reviews[token]
            return None
        return review
