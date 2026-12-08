"""
Tests for local_storage_squared/events.py (A8 — new SSE-shaped events).

A6's FileCopied/FileFailed must keep working (imported by the copier and its
tests). A8 adds Progress, Paused, Resumed, SourceSwitched, Finished and
StateChanged, whose fields mirror the api-contract SSE payloads.
"""

from __future__ import annotations

import dataclasses

from local_storage_squared import events


def test_a6_events_unchanged():
    # Field names the copier depends on must survive.
    fc = events.FileCopied(
        source_path="/DCIM/IMG_0001.HEIC",
        dest_path="Phone/2024/2024-01/IMG_0001.HEIC",
        content_hash="abc",
        size=10,
        outcome="copied",
    )
    assert fc.source_path == "/DCIM/IMG_0001.HEIC"
    ff = events.FileFailed(source_path="/DCIM/x", reason="verify", attempts=3)
    assert ff.reason == "verify"


def test_progress_fields_match_contract():
    p = events.Progress(
        total_files=412,
        done_files=120,
        failed_files=1,
        total_bytes=1830000000,
        done_bytes=540000000,
        bytes_per_sec=36000000,
        eta_seconds=36,
        current_files=["/DCIM/115APPLE/IMG_5899.MOV"],
    )
    names = {f.name for f in dataclasses.fields(p)}
    assert names == {
        "total_files",
        "done_files",
        "failed_files",
        "total_bytes",
        "done_bytes",
        "bytes_per_sec",
        "eta_seconds",
        "current_files",
    }


def test_paused_and_resumed():
    pz = events.Paused(reason="phone_disconnected", message="Reconnect and unlock.")
    assert pz.reason == "phone_disconnected"
    assert events.Resumed()  # empty payload, still truthy as an object


def test_source_switched_uses_from_and_to():
    ss = events.SourceSwitched(from_source="afc", to="wpd", reason="connect failed")
    names = {f.name for f in dataclasses.fields(ss)}
    assert names == {"from_source", "to", "reason"}


def test_state_changed_carries_a_state():
    sc = events.StateChanged(state="copying")
    assert sc.state == "copying"


def test_finished_carries_report():
    fin = events.Finished(report={"outcome": "completed"})
    assert fin.report["outcome"] == "completed"
