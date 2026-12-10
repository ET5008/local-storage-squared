"""
report: the run Report object, a printed summary, and the per-run log file.

The :class:`Report` dataclass mirrors docs/api-contract.md's *Report object*
exactly, so the server can return ``report.to_dict()`` straight down the wire
and the ``finished`` SSE event can carry the same shape. :meth:`Report.summary`
is the human-readable feature-8 line the CLI prints; :meth:`Report.write_log`
writes ``logs/YYYY-MM-DD_HHMM.log`` under the BackupRoot's logs dir.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from local_storage_squared.drive import BackupRoot

Outcome = Literal["completed", "cancelled", "stopped"]
StopReason = Literal["drive_removed", "drive_full"]


def _human_bytes(n: int) -> str:
    """Render *n* bytes as a short human string (e.g. ``1.7 GB``)."""
    step = 1024.0
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < step or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= step
    return f"{n} B"  # unreachable


@dataclasses.dataclass
class Report:
    """A completed (or stopped/cancelled) backup run.

    Field names and value domains match the api-contract *Report object*.
    ``outcome`` is ``completed`` / ``cancelled`` / ``stopped``; ``stop_reason``
    is ``drive_removed`` / ``drive_full`` / ``None``.
    """

    run_id: int
    outcome: Outcome
    started_at: str
    ended_at: str
    duration_seconds: float
    copied: int
    skipped: int
    duplicates: int
    failed: int
    bytes: int
    failed_files: list[dict[str, str]]
    stop_reason: StopReason | None
    remaining_count: int
    remaining_bytes: int
    warnings: list[dict[str, Any]]
    log_path: str | None
    source: str

    # ------------------------------------------------------------------
    # Serialisation (contract shape)
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Return the contract's report JSON (plain dict, snake_case keys)."""
        return dataclasses.asdict(self)

    # ------------------------------------------------------------------
    # Feature 8: printed summary
    # ------------------------------------------------------------------

    def summary(self) -> str:
        """A short multi-line summary (feature 8: copied/skipped/failed/bytes/duration)."""
        lines = [
            f"Outcome:  {self.outcome}",
            f"Copied:   {self.copied}",
            f"Skipped:  {self.skipped}",
            f"Duplicates: {self.duplicates}",
            f"Failed:   {self.failed}",
            f"Bytes:    {self.bytes} ({_human_bytes(self.bytes)})",
            f"Duration: {self.duration_seconds:.1f} s",
        ]
        if self.stop_reason:
            lines.append(
                f"Stopped:  {self.stop_reason} "
                f"({self.remaining_count} files, "
                f"{_human_bytes(self.remaining_bytes)} remaining)"
            )
        if self.failed_files:
            lines.append("Failed files:")
            for ff in self.failed_files:
                lines.append(f"  - {ff['path']}: {ff['reason']}")
        if self.log_path:
            lines.append(f"Log:      {self.log_path}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Log file (feature 8: write a log to the drive)
    # ------------------------------------------------------------------

    def log_filename(self) -> str:
        """Return ``YYYY-MM-DD_HHMM.log`` derived from ``started_at``."""
        try:
            dt = datetime.fromisoformat(self.started_at)
        except ValueError:
            dt = datetime.now(timezone.utc)
        return dt.strftime("%Y-%m-%d_%H%M") + ".log"

    def write_log(self, backup_root: BackupRoot) -> Path:
        """Write the run log under ``backup_root.logs_dir`` and return its path.

        Also sets ``self.log_path`` to the written path (string) so the report
        dict carries it. The logs directory is created if missing.
        """
        backup_root.logs_dir.mkdir(parents=True, exist_ok=True)
        path = backup_root.logs_dir / self.log_filename()
        body = self._log_body()
        path.write_text(body, encoding="utf-8")
        self.log_path = str(path)
        return path

    def _log_body(self) -> str:
        parts = [
            "local-storage-squared backup log",
            f"run_id:   {self.run_id}",
            f"source:   {self.source}",
            f"started:  {self.started_at}",
            f"ended:    {self.ended_at}",
            "",
            self.summary(),
            "",
        ]
        if self.warnings:
            parts.append("Warnings:")
            for w in self.warnings:
                parts.append(f"  - [{w.get('code')}] {w.get('message')}")
        return "\n".join(parts) + "\n"
