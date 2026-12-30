"""The Luminary worker: every long-running background job, run once from the
command line, then exit.

The API no longer runs any of these (apart from the duplicate search, which
still has its Manage-page button). It holds no job state of its own, so it can
be scaled horizontally. Run the worker from a shell script
(`bin/luminary-worker.sh`) or any external task manager; the process exit code
is how that caller learns what happened.

    python -m app.worker                  # the whole chain, in order
    python -m app.worker sync             # just the library sync
    python -m app.worker faces --full     # destructive full face refresh
    python -m app.worker recheck          # preview the auto tags `faces` would move or remove
    python -m app.worker pets --rescan    # rescan every photo for pets
    python -m app.worker backfill locations descriptions --rescan  # redo it all
    python -m app.worker sync trips       # several steps, in the order given
    python -m app.worker --list           # step names and what they do

The default chain is `backfill, sync, locations, trips, pets, faces,
descriptions`. A step that fails stops the chain (later steps usually depend
on it); `--keep-going` runs the rest anyway, and the exit code still reports
the failure.

Exit codes (stable; scripts may rely on them):

    0    everything ran and completed
    1    a step failed outright (the log names it)
    2    bad command line
    3    every step ran, but some files could not be processed (sync's
         `failed` count); the index is usable, the warnings name the files
    75   another worker already holds the lock -- nothing was run
    130  stopped by SIGINT   143  stopped by SIGTERM

Only one worker runs at a time, library-wide, enforced with a Postgres
advisory lock on a dedicated connection (not the API's pool, so the
"never hold session state on a pooled connection" rule doesn't apply).

Like the rest of the app, the worker never writes to the photos backend.
"""

import argparse
import logging
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import psycopg

from . import jobs
from .config import (
    get_database_host,
    get_database_name,
    get_database_password,
    get_database_port,
    get_database_user,
    get_photos_uri,
    get_worker_progress_seconds,
    redact_uri,
)
from .logging_config import configure_logging

logger = logging.getLogger("app.worker")

EXIT_OK = 0
EXIT_STEP_FAILED = 1
EXIT_USAGE = 2
EXIT_FILE_FAILURES = 3
EXIT_BUSY = 75

# Arbitrary, but fixed: every worker takes this same Postgres advisory lock.
LOCK_KEY = 0x4C554D57  # "LUMW"

POLL_SECONDS = 1.0


@dataclass
class Step:
    name: str
    summary: str
    run: Callable[["Options"], dict]
    in_default_chain: bool = True


@dataclass
class Options:
    full: bool = False
    rescan: bool = False


@dataclass
class StepResult:
    name: str
    status: str  # completed | error | cancelled
    seconds: float
    detail: dict = field(default_factory=dict)
    error: Optional[str] = None

    @property
    def file_failures(self) -> int:
        return int(self.detail.get("failed") or 0)


# --- stop request (SIGINT / SIGTERM) ----------------------------------------

_stop_signal: Optional[int] = None


def _on_signal(signum, _frame) -> None:
    """Ask the running job to stop at its next checkpoint (the same
    cooperative cancel the jobs always had); the chain then ends."""
    global _stop_signal
    _stop_signal = signum
    logger.warning("Received %s; stopping after the current unit of work", signal.Signals(signum).name)
    jobs.request_cancel()


# --- running one job module -------------------------------------------------


def _describe(snapshot: dict) -> str:
    parts = []
    for key, value in snapshot.items():
        if key in ("status", "error", "processed", "total") or value in (None, False, 0):
            continue
        parts.append(f"{key}={value}")
    return " ".join(parts)


def _duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes >= 60:
        return f"{minutes // 60}h {minutes % 60}m"
    return f"{minutes}m" if minutes else f"{int(seconds)}s"


def _progress_line(name: str, snapshot: dict, elapsed: float = 0) -> str:
    processed, total = snapshot.get("processed", 0), snapshot.get("total", 0)
    where = f"{processed}/{total}" if total else f"{processed}"
    percent = f" ({processed * 100 // total}%)" if total else ""
    extra = _describe(snapshot)
    line = f"[{name}] {where}{percent}" + (f" {extra}" if extra else "")
    # Not for sync: unchanged files take no time, so its rate predicts nothing.
    if name != "sync" and elapsed and 0 < processed < total:
        line += f" -- about {_duration(elapsed / processed * (total - processed))} left"
    return line


def _run_job(name: str, module, start: Callable[[], dict]) -> dict:
    """Start one of the job modules (`start_sync()` and friends -- each takes
    the in-process slot, runs in its own thread, and publishes progress),
    then wait for it, logging progress, and return its final snapshot."""
    start()
    progress = module.progress
    interval = get_worker_progress_seconds()
    started = last_log = time.monotonic()
    while True:
        snapshot = progress.snapshot()
        if snapshot["status"] != "running":
            break
        time.sleep(POLL_SECONDS)
        if interval and time.monotonic() - last_log >= interval:
            logger.info(_progress_line(name, progress.snapshot(), time.monotonic() - started))
            last_log = time.monotonic()
    # The status flips just before the job thread's last log lines; let it
    # finish so they are written before the process exits.
    thread = getattr(module, "_thread", None)
    if thread is not None:
        thread.join(timeout=30)
    return progress.snapshot()


def _step_backfill(options: Options) -> dict:
    from . import database, embeddings, enrich

    database.init_db()
    database.backfill_data()
    enrich.seed_fingerprints()
    embeddings.embed_all_notes(rescan=options.rescan)
    return {"status": "completed"}


def _step_sync(options: Options) -> dict:
    from . import sync

    return _run_job("sync", sync, sync.start_sync)


def _step_locations(options: Options) -> dict:
    from . import database, geocode

    database.init_db()  # the step may be run on its own, right after an upgrade
    return _run_job("locations", geocode, lambda: geocode.start_refresh(rescan=options.rescan))


def _step_trips(options: Options) -> dict:
    from . import trips

    return _run_job("trips", trips, trips.start_refresh)


def _step_pets(options: Options) -> dict:
    from . import pets

    return _run_job("pets", pets, lambda: pets.start_refresh(rescan=options.rescan))


def _step_faces(options: Options) -> dict:
    from . import database, recognition

    database.init_db()
    return _run_job("faces", recognition, lambda: recognition.start_refresh(full=options.full))


def _step_recheck(options: Options) -> dict:
    from . import database, face_recheck

    database.init_db()
    return _run_job("recheck", face_recheck, lambda: face_recheck.start())


def _step_descriptions(options: Options) -> dict:
    from . import database, enrich

    database.init_db()
    return _run_job("descriptions", enrich, lambda: enrich.start_refresh(rescan=options.rescan))


STEPS: list[Step] = [
    Step("backfill", "create missing tables/columns and fill derived columns (--rescan: re-embed every note)", _step_backfill),
    Step("sync", "scan the photos backend; add, update and drop index rows", _step_sync),
    Step("locations", "reverse-geocode photos that have no location yet (--rescan: every photo with GPS)", _step_locations),
    Step("trips", "rebuild trips from dates and locations", _step_trips),
    Step("pets", "detect cats and dogs in photos not yet scanned (--rescan: every photo)", _step_pets),
    Step("faces", "re-check automatic tags, then match untagged faces (--full: re-detect every face first; DESTRUCTIVE)", _step_faces),
    Step("recheck", "report the automatic face tags `faces` would move or remove; changes nothing", _step_recheck, in_default_chain=False),
    Step("descriptions", "rewrite descriptions that are missing or out of date (--rescan: all of them)", _step_descriptions),
]
STEPS_BY_NAME = {step.name: step for step in STEPS}
DEFAULT_CHAIN = [step.name for step in STEPS if step.in_default_chain]
RESCAN_STEPS = ("backfill", "locations", "pets", "descriptions")


# --- the lock ---------------------------------------------------------------


def _acquire_lock() -> Optional[psycopg.Connection]:
    """A dedicated connection holding the worker advisory lock, or None if
    another worker has it. The lock lives as long as the connection."""
    conn = psycopg.connect(
        host=get_database_host(),
        port=get_database_port(),
        dbname=get_database_name(),
        user=get_database_user(),
        password=get_database_password(),
        autocommit=True,
    )
    try:
        row = conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
    except Exception:
        conn.close()
        raise
    if not row[0]:
        conn.close()
        return None
    return conn


# --- the chain --------------------------------------------------------------


def _run_step(step: Step, options: Options) -> StepResult:
    logger.info("=== %s: %s", step.name, step.summary)
    started = time.monotonic()
    try:
        snapshot = step.run(options)
    except jobs.JobBusy as exc:
        # Cannot happen with one worker per library; reported rather than hidden.
        return StepResult(step.name, "error", time.monotonic() - started, error=str(exc))
    except Exception as exc:
        logger.exception("Step %s crashed", step.name)
        return StepResult(step.name, "error", time.monotonic() - started, error=f"{type(exc).__name__}: {exc}")
    seconds = time.monotonic() - started
    status = snapshot.get("status", "error")
    detail = {k: v for k, v in snapshot.items() if k not in ("status", "error")}
    return StepResult(step.name, status, seconds, detail, snapshot.get("error"))


def _log_result(result: StepResult) -> None:
    summary = _describe({"processed": result.detail.get("processed", 0), **result.detail})
    line = f"=== {result.name}: {result.status} in {result.seconds:.1f}s"
    if summary:
        line += f" ({summary})"
    if result.status == "completed":
        logger.info(line)
    elif result.status == "cancelled":
        logger.warning(line)
    else:
        logger.error("%s -- %s", line, result.error or "no error message")


def run_chain(names: list[str], options: Options, keep_going: bool = False) -> int:
    """Runs the named steps in order and returns the process exit code."""
    results: list[StepResult] = []
    failed = False
    for name in names:
        if _stop_signal is not None:
            break
        result = _run_step(STEPS_BY_NAME[name], options)
        _log_result(result)
        results.append(result)
        if result.status == "cancelled" or _stop_signal is not None:
            if _stop_signal is None:
                failed = True  # cancelled by something other than our signal handler
            break
        if result.status != "completed":
            failed = True
            if not keep_going:
                break

    skipped = [name for name in names if name not in {r.name for r in results}]
    if skipped:
        logger.warning("Not run: %s", ", ".join(skipped))
    logger.info("Summary: %s", "; ".join(f"{r.name} {r.status} {r.seconds:.0f}s" for r in results) or "nothing ran")

    if _stop_signal is not None:
        return 128 + _stop_signal
    if failed:
        logger.error("Worker finished with failures")
        return EXIT_STEP_FAILED
    file_failures = sum(r.file_failures for r in results)
    if file_failures:
        logger.warning("Worker completed, but %d file(s) could not be processed (see the warnings above)", file_failures)
        return EXIT_FILE_FAILURES
    logger.info("Worker completed successfully")
    return EXIT_OK


# --- command line -----------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.worker",
        description="Run Luminary's background jobs once and exit. With no steps, runs the whole chain: "
        + ", ".join(DEFAULT_CHAIN)
        + ".",
    )
    parser.add_argument("steps", nargs="*", metavar="step", help="steps to run, in order (default: the whole chain)")
    parser.add_argument("--full", action="store_true", help="faces: re-detect every face first, discarding all tags (needs the faces step named)")
    parser.add_argument("--rescan", action="store_true", help="redo everything in the named steps: backfill, locations, pets, descriptions")
    parser.add_argument("--keep-going", action="store_true", help="run the remaining steps after one fails")
    parser.add_argument("--list", action="store_true", help="list the steps and exit")
    return parser


def _usage_error(parser: argparse.ArgumentParser, message: str) -> int:
    parser.print_usage(sys.stderr)
    print(f"error: {message}", file=sys.stderr)
    return EXIT_USAGE


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse's own usage errors
        return EXIT_USAGE if exc.code else EXIT_OK

    if args.list:
        for step in STEPS:
            print(f"{step.name:<13}{step.summary}")
        print(f"\ndefault chain: {', '.join(DEFAULT_CHAIN)}")
        return EXIT_OK

    unknown = [name for name in args.steps if name not in STEPS_BY_NAME]
    if unknown:
        return _usage_error(parser, f"unknown step(s): {', '.join(unknown)} (see --list)")
    if args.full and "faces" not in args.steps:
        # Destructive: never let the default chain imply it.
        return _usage_error(parser, "--full only applies to the faces step, which must be named explicitly")
    if args.rescan and not set(args.steps) & set(RESCAN_STEPS):
        # Slow, and pets re-creates pet boxes and their tags: never implied.
        return _usage_error(parser, f"--rescan needs one of these steps named explicitly: {', '.join(RESCAN_STEPS)}")

    names = list(dict.fromkeys(args.steps)) or list(DEFAULT_CHAIN)
    options = Options(full=args.full, rescan=args.rescan)

    configure_logging()
    logger.info("Luminary worker starting; steps: %s; photos backend: %s", ", ".join(names), redact_uri(get_photos_uri()))

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        lock = _acquire_lock()
    except Exception as exc:
        logger.error("Could not reach the database to take the worker lock: %s", exc)
        return EXIT_STEP_FAILED
    if lock is None:
        logger.error("Another worker is already running; nothing was done")
        return EXIT_BUSY

    from . import backend_connection, database

    reads_originals = any(name in names for name in ("sync", "pets", "faces", "recheck", "descriptions"))
    if reads_originals:
        # Connects (and keeps SMB alive) on a background thread.
        backend_connection.start()
    try:
        return run_chain(names, options, keep_going=args.keep_going)
    finally:
        if reads_originals:
            backend_connection.stop()
        database.close_pool()
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
