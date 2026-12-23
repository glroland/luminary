"""worker.py: the command line, the chain, exit codes and the lock."""

import signal

import pytest
from conftest import write_image

from app import backend_connection, worker
from app.database import get_connection
from app.worker import Options, Step


@pytest.fixture(autouse=True)
def _worker_state(monkeypatch):
    monkeypatch.setattr(worker, "_stop_signal", None)
    # main() installs handlers; put the test runner's back afterwards.
    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setattr(backend_connection, "start", lambda: None)
    yield
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def _fake_steps(monkeypatch, outcomes):
    """Replaces the steps with fakes returning the given snapshots, and
    records which ran."""
    ran = []
    steps = {}
    for name, snapshot in outcomes.items():

        def run(options, name=name, snapshot=snapshot):
            ran.append(name)
            return dict(snapshot)

        steps[name] = Step(name, "fake", run)
    monkeypatch.setattr(worker, "STEPS", list(steps.values()))
    monkeypatch.setattr(worker, "STEPS_BY_NAME", steps)
    monkeypatch.setattr(worker, "DEFAULT_CHAIN", list(steps))
    return ran


OK = {"status": "completed", "processed": 3, "total": 3}


# --- command line ---------------------------------------------------------------


def test_list_prints_every_step_and_exits_zero(capsys):
    assert worker.main(["--list"]) == worker.EXIT_OK
    out = capsys.readouterr().out
    for name in ("backfill", "sync", "locations", "trips", "pets", "faces", "descriptions"):
        assert name in out


def test_the_default_chain_has_every_step_but_duplicates():
    assert worker.DEFAULT_CHAIN == ["backfill", "sync", "locations", "trips", "pets", "faces", "descriptions"]


@pytest.mark.parametrize(
    "argv",
    [
        ["nonsense"],
        ["--full"],  # destructive: must name faces
        ["sync", "--full"],
        ["--rescan"],
        ["faces", "--rescan"],
        ["sync", "trips", "--rescan"],
        ["--no-such-flag"],
    ],
)
def test_bad_command_lines_exit_2_and_run_nothing(argv, monkeypatch, capsys):
    ran = _fake_steps(monkeypatch, {"sync": OK, "faces": OK, "pets": OK})
    assert worker.main(argv) == worker.EXIT_USAGE
    assert ran == []
    assert capsys.readouterr().err


def test_full_and_rescan_reach_their_steps(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        worker,
        "STEPS_BY_NAME",
        {"faces": Step("faces", "", lambda o: seen.update(full=o.full) or OK), "pets": Step("pets", "", lambda o: seen.update(rescan=o.rescan) or OK)},
    )
    assert worker.main(["faces", "pets", "--full", "--rescan"]) == worker.EXIT_OK
    assert seen == {"full": True, "rescan": True}


# --- the chain and its exit codes -----------------------------------------------


def test_no_arguments_runs_the_whole_chain_in_order(client, monkeypatch):
    ran = _fake_steps(monkeypatch, {"a": OK, "b": OK, "c": OK})
    assert worker.main([]) == worker.EXIT_OK
    assert ran == ["a", "b", "c"]


def test_named_steps_run_in_the_order_given_and_once(client, monkeypatch):
    ran = _fake_steps(monkeypatch, {"a": OK, "b": OK, "c": OK})
    assert worker.main(["c", "a", "c"]) == worker.EXIT_OK
    assert ran == ["c", "a"]


def test_a_failed_step_stops_the_chain_and_exits_1(client, monkeypatch, caplog):
    ran = _fake_steps(monkeypatch, {"a": OK, "b": {"status": "error", "error": "backend unreachable"}, "c": OK})
    assert worker.main([]) == worker.EXIT_STEP_FAILED
    assert ran == ["a", "b"]
    assert "backend unreachable" in caplog.text
    assert "Not run: c" in caplog.text


def test_keep_going_runs_the_rest_but_still_exits_1(client, monkeypatch):
    ran = _fake_steps(monkeypatch, {"a": {"status": "error", "error": "x"}, "b": OK})
    assert worker.main(["--keep-going"]) == worker.EXIT_STEP_FAILED
    assert ran == ["a", "b"]


def test_a_step_that_raises_is_a_failure_with_a_traceback(client, monkeypatch, caplog):
    def boom(options):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(worker, "STEPS_BY_NAME", {"a": Step("a", "", boom)})
    assert worker.main(["a"]) == worker.EXIT_STEP_FAILED
    assert "kaboom" in caplog.text
    assert any(record.exc_info for record in caplog.records)


def test_files_that_failed_exit_3_when_nothing_else_went_wrong(client, monkeypatch, caplog):
    _fake_steps(monkeypatch, {"sync": {"status": "completed", "processed": 5, "total": 5, "failed": 2}, "b": OK})
    assert worker.main([]) == worker.EXIT_FILE_FAILURES
    assert "2 file(s) could not be processed" in caplog.text


def test_a_failed_step_outranks_file_failures(client, monkeypatch):
    _fake_steps(monkeypatch, {"sync": {"status": "completed", "failed": 2}, "b": {"status": "error", "error": "x"}})
    assert worker.main(["--keep-going"]) == worker.EXIT_STEP_FAILED


def test_a_cancelled_step_ends_the_chain_without_calling_it_a_success(client, monkeypatch):
    ran = _fake_steps(monkeypatch, {"a": {"status": "cancelled"}, "b": OK})
    code = worker.run_chain(["a", "b"], Options(), keep_going=True)
    assert ran == ["a"]
    assert code == worker.EXIT_STEP_FAILED  # only the signal handler cancels on purpose


def test_a_signal_stops_the_chain_and_exits_128_plus_the_signal(client, monkeypatch):
    ran = []

    def first(options):
        ran.append("a")
        worker._on_signal(signal.SIGTERM, None)
        return {"status": "cancelled"}

    monkeypatch.setattr(worker, "STEPS_BY_NAME", {"a": Step("a", "", first), "b": Step("b", "", lambda o: OK)})
    assert worker.main(["a", "b"]) == 128 + signal.SIGTERM
    assert ran == ["a"]


# --- the lock -------------------------------------------------------------------


def test_a_second_worker_exits_75_and_does_nothing(client, monkeypatch):
    ran = _fake_steps(monkeypatch, {"a": OK})
    held = worker._acquire_lock()
    assert held is not None
    try:
        assert worker._acquire_lock() is None
        assert worker.main(["a"]) == worker.EXIT_BUSY
        assert ran == []
    finally:
        held.close()
    # Released with the connection: the next worker can run.
    assert worker.main(["a"]) == worker.EXIT_OK


# --- the real jobs --------------------------------------------------------------


def test_sync_step_indexes_the_library_and_exits_0(client, tmp_path):
    write_image(tmp_path / "photos" / "a.jpg")
    write_image(tmp_path / "photos" / "b.jpg")

    assert worker.main(["sync"]) == worker.EXIT_OK

    with get_connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM photos").fetchone()["n"] == 2


def test_sync_then_trips_chain_runs_both(client, tmp_path, caplog):
    caplog.set_level("INFO")
    write_image(tmp_path / "photos" / "a.jpg")

    assert worker.main(["sync", "trips"]) == worker.EXIT_OK

    assert "=== sync: completed" in caplog.text
    assert "=== trips: completed" in caplog.text
    assert "Worker completed successfully" in caplog.text


def test_a_sync_that_cannot_reach_the_backend_exits_1(client, monkeypatch):
    from app import sync

    def unreachable():
        raise RuntimeError("backend unreachable")

    monkeypatch.setattr(sync, "_fs_and_root", unreachable)
    assert worker.main(["sync"]) == worker.EXIT_STEP_FAILED


def test_the_backfill_step_runs_without_error(client):
    assert worker.main(["backfill"]) == worker.EXIT_OK
