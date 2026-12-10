"""events: dataclass event types for backup progress and state changes.

This module defines the *minimal* events-callback contract that the copier
(A6) emits and that A8 will extend with the richer SSE-shaped events
(``Progress``, ``Paused``, ``Resumed``, ``SourceSwitched``, ``Finished``,
``StateChanged``) described in the overnight task list.

Contract (what A6 commits to, what A8 may extend)
-------------------------------------------------
An *events callback* is any callable ``(event) -> None`` (see
:data:`EventCallback`). The copier calls it with event objects to report
per-file outcomes. The callback must be cheap and must not raise; the copier
guards each call so a misbehaving callback cannot abort a backup, but callers
should still keep handlers fast and thread-safe (the worker pool invokes the
callback from multiple threads).

The copier emits exactly these two event types today:

    FileCopied   – one source file reached a terminal *success* outcome:
                   ``copied`` (freshly written + verified), ``duplicate``
                   (content already on the drive; a manifest row was written
                   pointing at the existing dest), or ``adopted`` (an existing
                   same-hash file at the target name was adopted, decision 2).
    FileFailed   – one source file reached a terminal *failure* outcome after
                   exhausting retries: ``verify`` (hash mismatch 3×) or
                   ``short_read`` (fewer bytes than ``source_size``).

A8 is free to add new dataclasses here (``Progress`` etc.) and to make the
copier emit them; these two must keep their field names so existing handlers
keep working. ``EventCallback`` stays ``Callable[[object], None]`` so A8 can
widen the event union without breaking A6's call sites.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Literal

__all__ = [
    "EventCallback",
    "FileCopied",
    "FileFailed",
    "CopyOutcome",
    "FailReason",
    "Progress",
    "Paused",
    "Resumed",
    "SourceSwitched",
    "Finished",
    "StateChanged",
    "PauseReason",
    "BackupState",
]

# An events callback receives one event object per call. Typed as ``object``
# so A8 can extend the event union without changing A6's signatures.
EventCallback = Callable[[object], None]

CopyOutcome = Literal["copied", "duplicate", "adopted"]
FailReason = Literal["verify", "short_read"]


@dataclasses.dataclass(frozen=True)
class FileCopied:
    """A source file reached a terminal success outcome.

    ``outcome`` distinguishes a fresh copy from a dedup/adopt:
      - ``"copied"``    – streamed, verified and renamed into place.
      - ``"duplicate"`` – content hash already on the drive; a manifest row
                          was written pointing at the existing ``dest_path``.
      - ``"adopted"``   – an existing same-hash file at the chosen target name
                          was adopted rather than overwritten (decision 2).
    """

    source_path: str
    dest_path: str
    content_hash: str
    size: int
    outcome: CopyOutcome


@dataclasses.dataclass(frozen=True)
class FileFailed:
    """A source file failed verification/read and was recorded as ``failed``.

    ``reason`` is ``"verify"`` (hash mismatch after 3 attempts) or
    ``"short_read"`` (the stream delivered fewer bytes than ``source_size``).
    """

    source_path: str
    reason: FailReason
    attempts: int
    detail: str = ""


# ---------------------------------------------------------------------------
# A8: richer SSE-shaped events
#
# These mirror the api-contract SSE payloads so S1's broadcaster can forward
# them with a near-identical ``data:`` JSON body. Field names here match the
# contract's JSON keys, except ``SourceSwitched.from_source`` which maps to the
# contract's ``from`` key (``from`` is a Python keyword and cannot be a field
# name); the broadcaster renames it when serialising.
# ---------------------------------------------------------------------------

# status snapshot ``state`` values (api-contract GET /api/backup).
BackupState = Literal[
    "idle",
    "preparing",
    "copying",
    "paused",
    "finishing",
    "done",
    "cancelled",
    "stopped",
    "failed",
]

# ``paused`` event reason values.
PauseReason = Literal["phone_disconnected", "phone_locked"]


@dataclasses.dataclass(frozen=True)
class Progress:
    """Mirrors the contract's ``progress`` object (SSE ``progress`` event).

    Emitted during copying. Byte/file counters are cumulative; ``current_files``
    lists the files workers are actively copying right now.
    """

    total_files: int
    done_files: int
    failed_files: int
    total_bytes: int
    done_bytes: int
    bytes_per_sec: int
    eta_seconds: int | None
    current_files: list[str]


@dataclasses.dataclass(frozen=True)
class Paused:
    """SSE ``paused`` event: ``{"reason": ..., "message": ...}``."""

    reason: PauseReason
    message: str


@dataclasses.dataclass(frozen=True)
class Resumed:
    """SSE ``resumed`` event: an empty ``{}`` payload."""


@dataclasses.dataclass(frozen=True)
class SourceSwitched:
    """SSE ``source_switched`` event: ``{"from": ..., "to": ..., "reason": ...}``.

    ``from_source`` carries the contract's ``from`` value (``from`` is a Python
    keyword); the broadcaster emits it under the key ``from``.
    """

    from_source: str
    to: str
    reason: str


@dataclasses.dataclass(frozen=True)
class StateChanged:
    """A change of the backup state machine (drives the SSE ``status`` event).

    ``state`` is one of :data:`BackupState`.
    """

    state: BackupState


@dataclasses.dataclass(frozen=True)
class Finished:
    """SSE ``finished`` event: carries the full report (as a dict)."""

    report: dict[str, Any]
