"""M0 spike (throwaway): measure AFC and WPD read paths. Never writes to the phone.

Run from the project root:  uv run python spike/m0_benchmark.py <command>
Commands: probe, list, bench, snapshot, compare, edits. See spike/README.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import posixpath
import random
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import wpd_com  # must come first: it selects COM's threading mode

from blake3 import blake3
from pymobiledevice3 import exceptions as pmd_errors
from pymobiledevice3 import usbmux
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.afc import AfcService

RESULTS = Path(__file__).parent / "results"
MEDIA = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".mov", ".mp4", ".dng", ".gif"}
GB = 1000**3
MB = 1000**2
AFC_CHUNK = 4 * 1024 * 1024
WORKER_COUNTS = [1, 2, 3, 4, 6]

DRIVER_HELP = (
    "Apple's device service isn't reachable. Install 'Apple Devices' from the Microsoft Store "
    "(or iTunes), open it once, reconnect the phone and run this again."
)


@dataclass(frozen=True)
class Item:
    key: str  # AFC path, or WPD object ID
    path: str
    name: str
    size: int
    mtime: int | None


def die(message: str):
    raise SystemExit(f"ERROR: {message}")


def save(name: str, data) -> Path:
    RESULTS.mkdir(exist_ok=True)
    target = RESULTS / f"{name}.json"
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return target


def load(name: str):
    target = RESULTS / f"{name}.json"
    if not target.exists():
        die(f"{target} not found. Run the step that creates it first (see spike/README.md).")
    return json.loads(target.read_text(encoding="utf-8"))


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def ext_of(name: str) -> str:
    return posixpath.splitext(name)[1].lower()


def stem_of(name: str) -> str:
    return posixpath.splitext(name)[0].lower()


def summarize(items: list[Item]) -> dict:
    extensions = Counter(ext_of(i.name) or "(none)" for i in items)
    return {
        "files": len(items),
        "bytes": sum(i.size for i in items),
        "zero_size": sum(1 for i in items if i.size == 0),
        "extensions": dict(sorted(extensions.items())),
    }


# ---------------------------------------------------------------- AFC


@asynccontextmanager
async def lockdown_session():
    try:
        devices = await usbmux.list_devices()
    except (pmd_errors.ConnectionFailedToUsbmuxdError, ConnectionRefusedError):
        die(DRIVER_HELP)
    usb = [d for d in devices if d.connection_type == "USB"]
    if not usb:
        die("No iPhone found over USB. Plug it in with a data cable and unlock it.")
    if len(usb) > 1:
        die("More than one iOS device is connected. Leave only one plugged in.")
    print("Connecting. If the phone asks 'Trust This Computer?', tap Trust (waiting up to 60 s).")
    try:
        lockdown = await create_using_usbmux(serial=usb[0].serial, pair_timeout=60)
    except pmd_errors.PasswordRequiredError:
        die("The phone is locked. Unlock it, keep it on the home screen and run this again.")
    except pmd_errors.PairingDialogResponsePendingError:
        die("The phone didn't confirm trust. Unlock it, tap Trust, enter the passcode and run this again.")
    except pmd_errors.UserDeniedPairingError:
        die("'Don't Trust' was tapped. Unplug, plug back in and tap Trust.")
    try:
        yield lockdown
    finally:
        await lockdown.close()


async def afc_walk(afc: AfcService, root: str = "/DCIM", concurrency: int = 16) -> list[Item]:
    limit = asyncio.Semaphore(concurrency)
    items: list[Item] = []

    async def entry(path: str):
        async with limit:
            info = await afc.stat(path)
        if info["st_ifmt"] == "S_IFDIR":
            await folder(path)
        elif info["st_ifmt"] == "S_IFREG":
            mtime = int(info["st_mtime"].timestamp())
            items.append(Item(path, path, posixpath.basename(path), info["st_size"], mtime))

    async def folder(path: str):
        async with limit:
            names = await afc.listdir(path)
        # Batched so a large folder doesn't create thousands of tasks at once.
        for start in range(0, len(names), 256):
            async with asyncio.TaskGroup() as group:
                for name in names[start : start + 256]:
                    group.create_task(entry(posixpath.join(path, name)))

    await folder(root)
    return sorted(items, key=lambda i: i.path)


async def afc_read(afc: AfcService, path: str, sink, chunk_size: int = AFC_CHUNK) -> int:
    handle = await afc.fopen(path, "r")
    total = 0
    try:
        while chunk := await afc.fread(handle, chunk_size):
            total += len(chunk)
            await sink(chunk)
    finally:
        await afc.fclose(handle)
    return total


class DriveSink:
    """Hashes a stream and, with a folder given, also writes it to the USB drive."""

    def __init__(self, folder: Path | None, index: int):
        self.hasher = blake3()
        self.path = folder / f"{index}.bin" if folder else None
        self.file = open(self.path, "xb") if self.path else None

    def feed(self, chunk) -> None:
        self.hasher.update(chunk)
        if self.file:
            self.file.write(chunk)

    def close(self, keep_timing: bool = True) -> None:
        if not self.file:
            return
        if keep_timing:
            self.file.flush()
            os.fsync(self.file.fileno())
        self.file.close()
        self.path.unlink()  # a file this run created, in its own temp folder on the PC side


async def afc_run(lockdown, items: list[Item], workers: int, mode: str, scratch: Path | None) -> dict:
    """mode: 'shared' = one AFC connection for all workers; 'per-worker' = one each."""
    services = [AfcService(lockdown) for _ in range(workers if mode == "per-worker" else 1)]
    for service in services:
        await service.__aenter__()
    queue = list(enumerate(items))[::-1]
    result = {"bytes": 0, "errors": [], "short_reads": []}

    async def worker(afc: AfcService):
        while queue:
            index, item = queue.pop()
            sink = DriveSink(scratch, index)

            async def feed(chunk, sink=sink):
                if sink.file:
                    await asyncio.to_thread(sink.feed, chunk)
                else:
                    sink.feed(chunk)

            try:
                got = await afc_read(afc, item.key, feed)
                await asyncio.to_thread(sink.close)
                result["bytes"] += got
                if got != item.size:
                    result["short_reads"].append({"path": item.path, "expected": item.size, "got": got})
            except Exception as error:  # a spike records every failure and carries on
                with suppress(Exception):
                    sink.close(keep_timing=False)
                result["errors"].append({"path": item.path, "error": repr(error)})
                if len(result["errors"]) >= 5:
                    queue.clear()

    try:
        start = time.perf_counter()
        await asyncio.gather(*(worker(services[n % len(services)]) for n in range(workers)))
        result["seconds"] = time.perf_counter() - start
    finally:
        for service in services:
            with suppress(Exception):
                await service.__aexit__(None, None, None)
    return result


# ---------------------------------------------------------------- WPD


def wpd_device_id() -> str:
    devices = wpd_com.list_apple_devices()
    if not devices:
        die("Windows shows no Apple portable device. Plug in and unlock the phone, and allow access if asked.")
    if len(devices) > 1:
        die("More than one Apple device is connected. Leave only one plugged in.")
    return devices[0][0]


def wpd_walk(pnp_id: str) -> list[Item]:
    device = wpd_com.WpdDevice(pnp_id)
    try:
        items = [Item(f.object_id, f.path, f.name, f.size, f.mtime) for f in device.walk()]
    finally:
        device.close()
    if not items:
        die("WPD sees the phone but no files. Unlock it, tap Allow/Trust, replug and run this again.")
    return sorted(items, key=lambda i: i.path)


def wpd_run(pnp_id: str, items: list[Item], workers: int, scratch: Path | None) -> dict:
    queue = list(enumerate(items))[::-1]
    result = {"bytes": 0, "errors": [], "short_reads": []}
    lock = threading.Lock()
    ready = threading.Barrier(workers + 1)

    def worker():
        wpd_com.initialize_thread()
        device = None
        try:
            try:
                device = wpd_com.WpdDevice(pnp_id)
            except Exception as error:
                with lock:
                    result["errors"].append({"path": "(open device)", "error": repr(error)})
            ready.wait()  # keep device-open time out of the measurement
            while device:
                with lock:
                    if not queue:
                        return
                    index, item = queue.pop()
                sink = DriveSink(scratch, index)
                got = 0
                try:
                    for chunk in device.read_chunks(item.key):
                        sink.feed(chunk)
                        got += len(chunk)
                    sink.close()
                    with lock:
                        result["bytes"] += got
                        if got != item.size:
                            result["short_reads"].append({"path": item.path, "expected": item.size, "got": got})
                except Exception as error:
                    with suppress(Exception):
                        sink.close(keep_timing=False)
                    with lock:
                        result["errors"].append({"path": item.path, "error": repr(error)})
                        if len(result["errors"]) >= 5:
                            queue.clear()
        finally:
            if device:
                with suppress(Exception):
                    device.close()
            device = None
            wpd_com.uninitialize_thread()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    for thread in threads:
        thread.start()
    ready.wait()
    start = time.perf_counter()
    for thread in threads:
        thread.join()
    result["seconds"] = time.perf_counter() - start
    return result


def wpd_hash(device: wpd_com.WpdDevice, object_id: str) -> tuple[str, int]:
    hasher, total = blake3(), 0
    for chunk in device.read_chunks(object_id):
        hasher.update(chunk)
        total += len(chunk)
    return hasher.hexdigest(), total


# ---------------------------------------------------------------- pure logic


def pick_samples(items: list[Item], sizes: list[int], seed: int = 0) -> list[list[Item]]:
    """Disjoint random samples near each target size (as far as the library allows)."""
    pool = [i for i in items if ext_of(i.name) in MEDIA and i.size > 0]
    random.Random(seed).shuffle(pool)
    samples = []
    for target in sizes:
        chosen, rest, total = [], [], 0
        for item in pool:
            if total < target and total + item.size <= target * 1.1:
                chosen.append(item)
                total += item.size
            else:
                rest.append(item)
        samples.append(chosen)
        pool = rest
    return samples


def match_by_name_size(wanted: list[Item], available: list[Item]) -> tuple[list[tuple[Item, Item]], list[Item]]:
    index = defaultdict(list)
    for item in available:
        index[(item.name.lower(), item.size)].append(item)
    matched, unmatched = [], []
    for item in wanted:
        bucket = index.get((item.name.lower(), item.size))
        if bucket:
            matched.append((item, bucket.pop(0)))
        else:
            unmatched.append(item)
    return matched, unmatched


def best_run(runs: list[dict], tolerance: float = 0.03) -> dict | None:
    """Fastest clean setting by mean MB/s; within `tolerance`, prefer fewer workers."""
    speeds = defaultdict(list)
    for run in runs:
        if run["clean"]:
            speeds[(run["mode"], run["workers"])].append(run["mb_per_s"])
    if not speeds:
        return None
    means = {k: sum(v) / len(v) for k, v in speeds.items()}
    top = max(means.values())
    mode, workers = min((k for k, v in means.items() if v >= top * (1 - tolerance)), key=lambda k: (k[1], -means[k]))
    return {"mode": mode, "workers": workers, "mb_per_s": round(means[(mode, workers)], 1)}


def diff_listing(before: dict, after: dict) -> dict:
    """before/after map path -> {size, mtime}."""
    shared = before.keys() & after.keys()
    return {
        "only_before": sorted(before.keys() - after.keys()),
        "only_after": sorted(after.keys() - before.keys()),
        "size_changed": sorted(p for p in shared if before[p]["size"] != after[p]["size"]),
        "mtime_changed": sorted(p for p in shared if before[p]["mtime"] != after[p]["mtime"]),
    }


def compare_sources(afc: dict, wpd: dict) -> dict:
    """How would a WPD fallback line up with AFC? Inputs: one snapshot section each."""
    wpd_by_name = defaultdict(list)
    for path, info in wpd["listing"].items():
        wpd_by_name[posixpath.basename(path).lower()].append((path, info))
    counts, mtime_offsets = Counter(), Counter()
    for path, info in afc["listing"].items():
        candidates = wpd_by_name.get(posixpath.basename(path).lower(), [])
        same_size = [c for c in candidates if c[1]["size"] == info["size"]]
        if same_size:
            counts["name_and_size_match"] += 1
            if same_size[0][1]["mtime"] is None:
                mtime_offsets["wpd_has_no_mtime"] += 1
            else:
                mtime_offsets[str(same_size[0][1]["mtime"] - info["mtime"])] += 1
        elif candidates:
            counts["name_match_size_differs"] += 1
        else:
            counts["no_name_match"] += 1
    wpd_hashes = {h["hash"] for h in wpd["hashes"].values() if "hash" in h}
    afc_hashes = [h["hash"] for h in afc["hashes"].values() if "hash" in h]
    return {
        **counts,
        "mtime_offset_seconds_top5": dict(mtime_offsets.most_common(5)),
        "probe_files_hashed_by_afc": len(afc_hashes),
        "probe_files_with_identical_bytes_in_wpd": sum(1 for h in afc_hashes if h in wpd_hashes),
    }


# ---------------------------------------------------------------- commands


async def cmd_probe(args):
    report = {"when": stamp()}
    try:
        apple = wpd_com.list_apple_devices()
        report["wpd_apple_devices"] = [name for _, name in apple]
    except Exception as error:
        report["wpd_error"] = repr(error)
    print(f"WPD Apple devices: {report.get('wpd_apple_devices', report.get('wpd_error'))}")
    save("probe", report)  # saved early: without Apple's drivers the AFC step stops here
    started = time.perf_counter()
    async with lockdown_session() as lockdown:
        name = lockdown.all_values.get("DeviceName", "(unknown)")
        print(f"Name: {name}\niOS: {lockdown.product_version}\nUDID ends: ...{lockdown.udid[-4:]}")
        async with AfcService(lockdown) as afc:
            items = await afc_walk(afc)
    report.update(
        ios=lockdown.product_version,
        model=lockdown.product_type,
        seconds_connect_and_list=round(time.perf_counter() - started, 1),
        afc=summarize(items),
    )
    print(json.dumps(report["afc"], indent=2))
    print(f"Connect + list took {report['seconds_connect_and_list']} s (includes any wait for Trust).")
    print(f"Saved {save('probe', report)}")


async def cmd_list(args):
    report = {"when": stamp(), "afc": [], "wpd": None}
    async with lockdown_session() as lockdown:
        # The first pass may be slower because the phone hasn't cached anything yet.
        for number, level in enumerate([16, 1, 4, 16, 64]):
            async with AfcService(lockdown) as afc:
                start = time.perf_counter()
                items = await afc_walk(afc, concurrency=level)
                seconds = time.perf_counter() - start
            row = {"concurrency": level, "first_pass": number == 0, "seconds": round(seconds, 2), "files": len(items)}
            report["afc"].append(row)
            print(f"AFC  {row}")
            save("list", report)
    if not args.skip_wpd:
        pnp_id = wpd_device_id()
        start = time.perf_counter()
        items = wpd_walk(pnp_id)
        report["wpd"] = {"seconds": round(time.perf_counter() - start, 2), **summarize(items)}
        print(f"WPD  {report['wpd']['files']} files in {report['wpd']['seconds']} s")
    print(f"Saved {save('list', report)}")


def describe(run: dict) -> str:
    flag = "" if run["clean"] else f"  NOT CLEAN: {len(run['errors'])} errors, {len(run['short_reads'])} short reads"
    return (
        f"{run['phase']:7} {run['mode']:14} workers={run['workers']}  "
        f"{run['bytes'] / GB:6.2f} GB in {run['seconds']:7.1f} s = {run['mb_per_s']:6.1f} MB/s{flag}"
    )


async def cmd_bench(args):
    scratch = None
    if args.write_to:
        root = Path(args.write_to)
        if not root.is_dir():
            die(f"--write-to folder {root} doesn't exist")
        if root.drive.upper() == "C:":
            die("--write-to must point at the USB drive, not C:")
        scratch = Path(tempfile.mkdtemp(prefix="m0-tmp-", dir=root))
        print(f"Also writing to {scratch} (each file is removed after it is timed)")
    try:
        async with lockdown_session() as lockdown:
            await run_bench(args, lockdown, scratch)
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)  # only the temp folder made above


async def run_bench(args, lockdown, scratch: Path | None):
    async with AfcService(lockdown) as afc:
        print("Listing the phone over AFC...")
        everything = await afc_walk(afc)
    sweep, full = pick_samples(everything, [int(args.sweep_gb * GB), int(args.full_gb * GB)])
    if not sweep:
        die("No media files found to sample.")
    samples = {"afc": {"sweep": sweep, "full": full or sweep}}

    modes = ["afc-shared", "afc-per-worker"]
    pnp_id = None
    unmatched = {}
    if not args.skip_wpd:
        pnp_id = wpd_device_id()
        print("Listing the phone over WPD (this can take several minutes)...")
        wpd_items = wpd_walk(pnp_id)
        samples["wpd"] = {}
        for phase, wanted in samples["afc"].items():
            pairs, missing = match_by_name_size(wanted, wpd_items)
            samples["wpd"][phase] = [w for _, w in pairs]
            unmatched[phase] = [i.path for i in missing]
            if missing:
                print(f"WARNING: {len(missing)} of {len(wanted)} {phase} files have no WPD match by name and size")
        if samples["wpd"]["sweep"]:
            modes.append("wpd")
        else:
            print("WARNING: nothing matched over WPD, so WPD is not benchmarked")

    report = {
        "when": stamp(),
        "writes_to_drive": bool(scratch),
        "full_sample_overlaps_sweep": not full,
        "samples": {
            k: {p: {"files": len(v), "bytes": sum(i.size for i in v)} for p, v in s.items()} for k, s in samples.items()
        },
        "wpd_unmatched": unmatched,
        "runs": [],
        "best": {},
    }
    name = f"bench-{report['when']}"

    async def run(phase: str, mode: str, workers: int):
        source = "wpd" if mode == "wpd" else "afc"
        items = samples[source][phase]
        if not items:
            return
        if mode == "wpd":
            outcome = await asyncio.to_thread(wpd_run, pnp_id, items, workers, scratch)
        else:
            outcome = await afc_run(lockdown, items, workers, mode.removeprefix("afc-"), scratch)
        row = {
            "phase": phase,
            "mode": mode,
            "workers": workers,
            "files": len(items),
            **outcome,
            "mb_per_s": round(outcome["bytes"] / MB / outcome["seconds"], 1) if outcome["seconds"] else 0.0,
            "clean": not outcome["errors"] and not outcome["short_reads"],
        }
        report["runs"].append(row)
        print(describe(row))
        save(name, report)  # after every run, so a disconnect loses nothing

    # Interleave the modes so heat or caching doesn't favour whichever runs last.
    plan = [(mode, workers) for workers in WORKER_COUNTS for mode in modes]
    print(f"Sweep: {len(plan)} runs of about {args.sweep_gb} GB. Keep the phone unlocked.")
    for mode, workers in plan:
        await run("sweep", mode, workers)

    def of_source(source: str, phase: str):
        return [r for r in report["runs"] if r["phase"] == phase and r["mode"].startswith(source)]

    print("Repeating the best setting of each path, in reverse order...")
    for source in ("wpd", "afc"):
        if best := best_run(of_source(source, "sweep")):
            await run("sweep", best["mode"], best["workers"])
    for source in ("afc", "wpd"):
        if best := best_run(of_source(source, "sweep")):
            report["best"][source] = {"sweep": best}
            print(f"Full run for {source}: {best['mode']} with {best['workers']} workers")
            await run("full", best["mode"], best["workers"])
            if full_runs := of_source(source, "full"):
                report["best"][source]["full_mb_per_s"] = full_runs[-1]["mb_per_s"]
    print("\nBest per path:")
    print(json.dumps(report["best"], indent=2))
    print(f"Saved {save(name, report)}")


def choose_probe_set(items: list[Item], per_extension: int = 10, max_size: int = 200 * MB) -> list[str]:
    chosen = []
    for extension in sorted(MEDIA):
        pool = [i for i in items if ext_of(i.name) == extension and 0 < i.size <= max_size]
        random.Random(0).shuffle(pool)
        chosen.extend(i.path for i in pool[:per_extension])
    return sorted(chosen)


async def cmd_snapshot(args):
    snapshot = {"when": stamp(), "label": args.label}
    async with lockdown_session() as lockdown:
        async with AfcService(lockdown) as afc:
            print("AFC: listing...")
            items = await afc_walk(afc)
            if (RESULTS / "probe_set.json").exists():
                probe_set = load("probe_set")
            else:
                probe_set = choose_probe_set(items)
                save("probe_set", probe_set)
            listing = {i.path: {"size": i.size, "mtime": i.mtime} for i in items}
            hashes = {}
            print(f"AFC: hashing {len(probe_set)} probe files...")
            for path in probe_set:
                hasher = blake3()

                async def feed(chunk, hasher=hasher):
                    hasher.update(chunk)

                try:
                    got = await afc_read(afc, path, feed)
                    hashes[path] = {"hash": hasher.hexdigest(), "bytes_read": got}
                except Exception as error:
                    hashes[path] = {"error": repr(error)}
    snapshot["afc"] = {"listing": listing, "hashes": hashes}
    save(f"snapshot-{args.label}", snapshot)

    if not args.skip_wpd:
        pnp_id = wpd_device_id()
        print("WPD: listing (this can take several minutes)...")
        wpd_items = wpd_walk(pnp_id)
        # Match by base name, so a HEIC served as JPG under 'Automatic' is still caught.
        stems = {stem_of(posixpath.basename(p)) for p in probe_set}
        wanted, seen = [], Counter()
        for item in wpd_items:
            if stem_of(item.name) in stems and item.size <= 400 * MB and seen[item.name.lower()] < 3:
                seen[item.name.lower()] += 1
                wanted.append(item)
        print(f"WPD: hashing {len(wanted)} candidate files...")
        device = wpd_com.WpdDevice(pnp_id)
        hashes = {}
        try:
            for item in wanted:
                try:
                    digest, got = wpd_hash(device, item.key)
                    hashes[item.path] = {"hash": digest, "bytes_read": got}
                except Exception as error:
                    hashes[item.path] = {"error": repr(error)}
        finally:
            device.close()
        listing = {i.path: {"size": i.size, "mtime": i.mtime} for i in wpd_items}
        snapshot["wpd"] = {"listing": listing, "hashes": hashes}
    print(f"Saved {save(f'snapshot-{args.label}', snapshot)}")


async def cmd_compare(args):
    before, after = load(f"snapshot-{args.before}"), load(f"snapshot-{args.after}")
    report = {"before": args.before, "after": args.after}
    for source in ("afc", "wpd"):
        if source not in before or source not in after:
            continue
        diff = diff_listing(before[source]["listing"], after[source]["listing"])
        old, new = before[source]["hashes"], after[source]["hashes"]
        shared = [p for p in old.keys() & new.keys() if "hash" in old[p] and "hash" in new[p]]
        changed = sorted(p for p in shared if old[p]["hash"] != new[p]["hash"])
        report[source] = {
            "listing_counts": {k: len(v) for k, v in diff.items()},
            "listing_examples": {k: v[:10] for k, v in diff.items() if v},
            "hashes_compared": len(shared),
            "hashes_changed": len(changed),
            "hash_changed_examples": changed[:10],
            "read_errors": {p: h["error"] for p, h in {**old, **new}.items() if "error" in h},
        }
    for label, snapshot in ((args.before, before), (args.after, after)):
        if "wpd" in snapshot:
            report[f"afc_vs_wpd_{label}"] = compare_sources(snapshot["afc"], snapshot["wpd"])
    print(json.dumps(report, indent=2))
    print(f"Saved {save(f'compare-{args.before}-vs-{args.after}', report)}")


async def cmd_edits(args):
    report = {"when": stamp()}
    async with lockdown_session() as lockdown:
        async with AfcService(lockdown) as afc:
            dcim = await afc_walk(afc)
            names = {i.path.lower() for i in dcim}
            edited = [i.path for i in dcim if i.name.upper().startswith("IMG_E")]
            report["dcim"] = {
                "aae_files": sum(1 for i in dcim if ext_of(i.name) == ".aae"),
                "img_e_files": len(edited),
                "img_e_examples": edited[:10],
                "img_e_with_original_beside_it": sum(
                    1
                    for p in edited
                    if p.lower().replace("img_e", "img_") in names
                ),
            }
            try:
                mutations = await afc_walk(afc, "/PhotoData/Mutations")
            except Exception as error:
                report["mutations"] = {"accessible": False, "error": repr(error)}
            else:
                report["mutations"] = {"accessible": True, **summarize(mutations), "examples": [i.path for i in mutations[:15]]}
                renders = [i for i in mutations if ext_of(i.name) in MEDIA and 0 < i.size <= 50 * MB]
                if renders:

                    async def ignore(chunk):
                        pass

                    try:
                        got = await afc_read(afc, renders[0].key, ignore)
                        report["mutations"]["sample_read_complete"] = got == renders[0].size
                    except Exception as error:
                        report["mutations"]["sample_read_error"] = repr(error)
    if not args.skip_wpd:
        wpd_items = wpd_walk(wpd_device_id())
        report["wpd"] = {
            "aae_files": sum(1 for i in wpd_items if ext_of(i.name) == ".aae"),
            "img_e_files": sum(1 for i in wpd_items if i.name.upper().startswith("IMG_E")),
        }
    print(json.dumps(report, indent=2))
    print(f"Saved {save('edits', report)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="M0 spike: read-only AFC and WPD measurements.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe").set_defaults(run=cmd_probe)
    for name, handler in (("list", cmd_list), ("edits", cmd_edits)):
        sub = commands.add_parser(name)
        sub.add_argument("--skip-wpd", action="store_true")
        sub.set_defaults(run=handler)
    bench = commands.add_parser("bench")
    bench.add_argument("--sweep-gb", type=float, default=2.0)
    bench.add_argument("--full-gb", type=float, default=10.0)
    bench.add_argument("--write-to", help="existing folder on the USB drive, to include write speed")
    bench.add_argument("--skip-wpd", action="store_true")
    bench.set_defaults(run=cmd_bench)
    snapshot = commands.add_parser("snapshot")
    snapshot.add_argument("--label", required=True)
    snapshot.add_argument("--skip-wpd", action="store_true")
    snapshot.set_defaults(run=cmd_snapshot)
    compare = commands.add_parser("compare")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.set_defaults(run=cmd_compare)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")  # device names may not fit the console code page
    asyncio.run(args.run(args))


if __name__ == "__main__":
    main()
