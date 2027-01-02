import json
import sys
import uuid
from collections import Counter
from datetime import date
from pathlib import Path

import psycopg
import pytest
from PIL import Image

from app import recognition
from app.database import close_pool, get_connection
from conftest import write_image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import eval_faces  # noqa: E402


def face(face_id, person, vector, day="2020-01-01", box=(0, 0, 100, 100)):
    return {
        "id": face_id,
        "person_id": person,
        "photo_id": f"photo-{face_id}",
        "created_at": f"{day}T10:00:00" if day else None,
        "embedding": vector,
        **dict(zip(("x1", "y1", "x2", "y2"), box)),
    }


ALICE, BOB = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]


def library():
    """Alice and Bob, each on five days, plus one Alice face that looks like Bob."""
    faces = [face(f"a{i}", "alice", ALICE, f"2020-01-0{i}") for i in range(1, 6)]
    faces += [face(f"b{i}", "bob", BOB, f"2020-02-0{i}") for i in range(1, 6)]
    faces.append(face("odd", "alice", BOB, "2020-03-01"))
    return faces


def simulate(faces, rejections=(), threshold=0.4):
    fold_of = eval_faces.assign_folds(faces, 5, 0)
    return eval_faces.simulate(faces, list(rejections), fold_of, eval_faces.mean_matcher, [threshold], 0.7)


def test_day_split_keeps_a_day_together_and_tests_every_face_once():
    faces = [face(f"f{i}", "alice", ALICE, f"2020-01-{i % 7 + 1:02d}") for i in range(30)]
    faces += [face("u1", "alice", ALICE, None), face("u2", "alice", ALICE, None)]
    fold_of = eval_faces.assign_folds(faces, 5, 0)

    assert set(fold_of) == {f"2020-01-{d:02d}" for d in range(1, 8)} | {"undated:photo-u1", "undated:photo-u2"}
    assert set(fold_of.values()) == set(range(5))
    assert fold_of == eval_faces.assign_folds(list(reversed(faces)), 5, 0)

    known, strangers, _ = simulate(faces)
    assert sorted(r["face"]["id"] for r in known) == sorted(f["id"] for f in faces)
    assert len(strangers) == len(faces)


def test_references_never_include_the_test_faces_day():
    seen = []

    def spy(references, rejections, reject_threshold, rules=None):
        days = {eval_faces.day_of(f) for faces in references.values() for f in faces}

        def match(candidate, threshold):
            seen.append((eval_faces.day_of(candidate), days))
            return None, 0.0

        return match

    faces = library()
    rejection = {**face("r", "alice", BOB, "2020-02-01")}
    fold_of = eval_faces.assign_folds(faces, 5, 0)
    eval_faces.simulate(faces, [rejection], fold_of, spy, [0.4], 0.7)
    eval_faces.compare_rules(faces, [rejection], fold_of, spy, [0.4])
    assert seen and all(day not in days for day, days in seen)


def test_known_metrics_and_confusion():
    known, _, _ = simulate(library())
    metrics = eval_faces.known_metrics(known, "no_rejections", 0.4)

    assert metrics["correct"] == {"count": 10, "of": 11, "rate": 10 / 11}
    assert metrics["wrong"]["count"] == 1
    assert metrics["blank"]["count"] == 0
    assert metrics["precision"] == {"count": 10, "of": 11, "rate": 10 / 11}
    # Confusion reads the with-rejections variant; there are none here.
    assert eval_faces.confusion(known, {"alice": "Alice", "bob": "Bob"}, 0.4) == [
        {"actual": "Alice", "named": "Bob", "count": 1, "of": 6, "rate": 1 / 6}
    ]


def test_a_person_with_one_day_is_counted_apart():
    faces = library() + [face("c", "carol", [0.0, 0.0, 1.0], "2020-04-01")]
    known, _, _ = simulate(faces)
    metrics = eval_faces.known_metrics(known, "rejections", 0.4)

    assert metrics["unreferenced_named"] == {"count": 0, "of": 1, "rate": 0.0}
    assert metrics["correct"]["of"] == 11


def test_stranger_simulation_removes_the_person_and_counts_names():
    known, strangers, _ = simulate(library())

    # Without their own references nobody matches, except "odd", whose owner
    # (Alice) is gone and who still looks exactly like Bob.
    assert eval_faces.stranger_metrics(strangers, "no_rejections", 0.4) == {"count": 1, "of": 11, "rate": 1 / 11}
    assert [r["face"]["id"] for r in strangers if r["predicted"]["no_rejections"][0.4]] == ["odd"]
    assert len(known) == len(strangers)


def test_rejections_veto_but_not_from_the_test_day(monkeypatch):
    monkeypatch.setattr(recognition, "_veto_rules", lambda kind: recognition.ALL_VETO_RULES)
    names_bob = face("r", "bob", BOB, "2019-01-01")
    known, _, rejected = simulate(library(), [names_bob])

    assert eval_faces.known_metrics(known, "no_rejections", 0.4)["wrong"]["count"] == 1
    # The rejected crop is identical to Bob's faces, so Bob is vetoed everywhere.
    assert eval_faces.known_metrics(known, "rejections", 0.4)["wrong"]["count"] == 0
    assert eval_faces.rejected_metrics(rejected, 0.4) == {"count": 1, "of": 1, "rate": 1.0}

    # The same rejection made on the odd face's day is not used to test it.
    known, _, _ = simulate(library(), [face("r", "bob", BOB, "2020-03-01")])
    odd = next(r for r in known if r["face"]["id"] == "odd")
    assert odd["predicted"]["rejections"][0.4] == "bob"


def test_rejection_of_someone_with_no_reference_is_left_out():
    _, _, rejected = simulate(library(), [face("r", "nobody", BOB, "2019-01-01")])
    assert rejected == []
    assert eval_faces.rejected_metrics(rejected, 0.4) == {"count": 0, "of": 0, "rate": None}


def _rule_row(rows, rule, reject=None, threshold=0.4):
    (row,) = [r for r in rows if (r["rule"], r["reject_threshold"], r["threshold"]) == (rule, reject, threshold)]
    return row


def test_compare_rules_matches_the_simulation_and_separates_the_rules():
    # "odd" looks like Bob, and the rejection against Bob is identical to it.
    faces = library()
    rejections = [face("r", "bob", BOB, "2019-01-01")]
    fold_of = eval_faces.assign_folds(faces, 5, 0)
    thresholds = [0.4, 0.8]
    rows = eval_faces.compare_rules(faces, rejections, fold_of, eval_faces.mean_matcher, thresholds)
    known, strangers, _ = eval_faces.simulate(
        faces, rejections, fold_of, eval_faces.mean_matcher, thresholds, 0.7
    )

    for threshold in thresholds:
        for rule, reject, variant in (("none", None, "no_rejections"), ("a", None, "rejections")):
            row = _rule_row(rows, rule, reject, threshold)
            metrics = eval_faces.known_metrics(known, variant, threshold)
            assert row["correct"] == metrics["correct"] and row["wrong"] == metrics["wrong"]
            assert row["strangers"] == eval_faces.stranger_metrics(strangers, variant, threshold)
    # (a) can't fire on a held-out face; (b) does.
    assert _rule_row(rows, "a")["wrong"] == _rule_row(rows, "none")["wrong"]
    assert _rule_row(rows, "a+b", 0.7)["wrong"]["count"] == 0


def test_audit_lists_only_rejections_close_to_the_same_persons_faces():
    crop = _jpeg((1, 2, 3))

    def stored(face_id, person, vector):
        return {**face(face_id, person, vector), "thumbnail": crop, "filename": f"{face_id}.jpg"}

    faces = [stored("a1", "alice", ALICE), stored("b1", "bob", BOB)]
    rejections = [stored("close", "alice", ALICE), stored("other", "alice", BOB), stored("none", "carol", BOB)]
    found = eval_faces.audit_rejections(faces, rejections, {"alice": "<Alice>", "bob": "Bob"})

    assert [(n["filename"], n["reference_filename"], n["score"]) for n in found] == [("close.jpg", "a1.jpg", 1.0)]
    page = eval_faces.audit_page(found)
    assert "&lt;Alice&gt;" in page and "<Alice>" not in page


def test_bands_and_pose():
    born = date(2010, 6, 15)
    assert eval_faces.age_band(born, "2013-06-14T00:00:00") == "0-2"
    assert eval_faces.age_band(born, "2013-06-15T00:00:00") == "3-5"
    assert eval_faces.age_band(born, "2028-06-15") == "18+"
    assert eval_faces.age_band(born, "2009-01-01") == "unknown"
    assert eval_faces.age_band(born, None) == "unknown"
    assert [eval_faces.reference_band(n) for n in (1, 2, 10, 50)] == ["1", "2-4", "10-19", "50+"]
    assert eval_faces.size_band(face("f", "a", ALICE, box=(0, 0, 39, 500))) == "<40"
    assert eval_faces.size_band(face("f", "a", ALICE, box=(0, 0, 400, 400))) == "320+"

    eyes = [(0, 0), (10, 0)]
    assert eval_faces.pose_from_landmarks([*eyes, (5, 5)]) == "frontal"
    assert eval_faces.pose_from_landmarks([*eyes, (8, 5)]) == "three-quarter"
    assert eval_faces.pose_from_landmarks([*eyes, (12, 5)]) == "profile"


def test_embedding_cache_and_skips(tmp_path):
    calls = Counter()

    class Embedder:
        name, needs_original = "fake", False

        def __call__(self, crop, original=None, box=None):
            calls["embed"] += 1
            return [1.0, 0.0]

    crop = _jpeg((255, 0, 0))
    rows = [
        {**face("a", "alice", None), "thumbnail": crop},
        {**face("b", "alice", None), "thumbnail": None},
        {**face("c", "alice", None), "thumbnail": b"not an image"},
    ]
    for _ in range(2):
        skipped = Counter()
        done = eval_faces.embed_faces(rows, Embedder(), tmp_path, eval_faces.Originals(), skipped, "manual face")
        assert [f["id"] for f in done] == ["a"]
        assert skipped == {"manual face: no stored crop": 1, "manual face: crop can't be decoded": 1}
    assert calls["embed"] == 1

    rows[0]["thumbnail"] = _jpeg((0, 255, 0))  # a new crop is a new cache entry
    eval_faces.embed_faces(rows[:1], Embedder(), tmp_path, eval_faces.Originals(), Counter(), "manual face")
    assert calls["embed"] == 2


def _jpeg(color):
    from io import BytesIO

    buffer = BytesIO()
    Image.new("RGB", (20, 20), color=color).save(buffer, "JPEG")
    return buffer.getvalue()


def _color_embed(image, box=None):
    return [float(c) + 1 for c in image.convert("RGB").resize((1, 1)).getpixel((0, 0))]


def _seed_database(tmp_path):
    with get_connection() as conn:

        def photo(name, color, day):
            photo_id = str(uuid.uuid4())
            write_image(tmp_path / "photos" / name, size=(200, 200), color=color)
            conn.execute(
                "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) "
                "VALUES (%s, %s, 'image/jpeg', 1, %s)",
                (photo_id, name, f"{day}T10:00:00"),
            )
            return photo_id

        def add_face(photo_id, person_id, source, thumbnail):
            conn.execute(
                "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id, tag_source, thumbnail) "
                "VALUES (%s, %s, 10, 10, 190, 190, %s, %s, %s)",
                (str(uuid.uuid4()), photo_id, person_id, source, thumbnail),
            )

        for person_id, name, color in (("p1", "Ann", (255, 0, 0)), ("p2", "<Ben>", (0, 0, 255))):
            conn.execute(
                "INSERT INTO individuals (id, name, created_at) VALUES (%s, %s, '2020-01-01')", (person_id, name)
            )
            for day in range(1, 7):
                add_face(photo(f"{person_id}-{day}.jpg", color, f"2020-0{day}-01"), person_id, "manual", _jpeg(color))
        stray = photo("stray.jpg", (255, 0, 0), "2021-01-01")
        add_face(stray, None, None, None)
        add_face(photo("auto.jpg", (0, 255, 0), "2021-01-02"), "p1", "auto", _jpeg((0, 255, 0)))
        conn.execute(
            "INSERT INTO face_rejections (id, person_id, photo_id, x1, y1, x2, y2, thumbnail) "
            "VALUES ('r1', 'p1', %s, 0, 0, 5, 5, %s)",
            (stray, _jpeg((0, 255, 0))),
        )
        conn.commit()


def _snapshot():
    with get_connection() as conn:
        return {
            table: sorted(map(repr, conn.execute(f"SELECT * FROM {table}").fetchall()))
            for table in ("faces", "face_rejections", "individuals")
        }


def test_refuses_a_writable_session(client, tmp_path, monkeypatch):
    monkeypatch.delenv("PGOPTIONS", raising=False)
    close_pool()
    with pytest.raises(SystemExit, match="not read-only"):
        eval_faces.main(["--out", str(tmp_path / "out")])
    assert not (tmp_path / "out").exists()


def test_run_writes_reports_and_leaves_the_tables_unchanged(client, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(recognition, "_embed", _color_embed)
    _seed_database(tmp_path)
    (tmp_path / "born.json").write_text(json.dumps({"Ann": "2018-01-01", "<Ben>": "", "Nobody": "2000-01-01"}))
    before = _snapshot()

    monkeypatch.setenv("PGOPTIONS", "-c default_transaction_read_only=on")
    close_pool()
    argv = ["--out", str(tmp_path / "out"), "--cache-dir", str(tmp_path / "cache")]
    argv += ["--birthdates", str(tmp_path / "born.json")]
    try:
        out = eval_faces.run(eval_faces.parse_args(argv))
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            with get_connection() as conn:
                conn.execute("DELETE FROM faces")
        results = json.loads((out / "results.json").read_text())
        (tmp_path / "old.json").write_text(json.dumps(results))
        capsys.readouterr()
        eval_faces.main([*argv, "--compare", str(tmp_path / "old.json")])
        assert "known.correct (rejections): 100.0% (12/12) -> 100.0% (12/12)  +0.0 pts" in capsys.readouterr().out
    finally:
        monkeypatch.delenv("PGOPTIONS")
        close_pool()

    assert _snapshot() == before
    assert results["config"]["people"] == 2
    assert results["config"]["references"] == 12  # the auto tag is neither reference nor truth
    assert [row["group"] for row in results["breakdowns"]["age"]] == ["0-2", "unknown"]
    assert results["sample"]["named"] == 1
    page = (out / "sample.html").read_text()
    assert "Ann" in page and "<Ben>" not in page
    summary = (out / "summary.md").read_text()
    assert "Known: correct" in summary and "## Rejection rules" in summary
    assert (out / "audit.html").exists()


def test_pose_reads_originals(client, tmp_path, monkeypatch):
    from app import face_detection

    class Detector:
        def detect(self, image, landmarks=False):
            # Face "a" is shown 222px wide with its box at 11..211; "b" 300px.
            if image.width != 222:
                return None, None, None
            return [[11, 11, 211, 211]], [0.99], [[(0, 0), (10, 0), (5, 5), (2, 9), (8, 9)]]

    monkeypatch.setattr(face_detection, "_load_detector", Detector)
    write_image(tmp_path / "photos" / "a.jpg", size=(200, 200))
    rows = [
        {**face("a", "alice", None, box=(10, 10, 190, 190)), "filename": "a.jpg"},
        {**face("b", "alice", None, box=(0, 0, 20, 20)), "filename": "a.jpg", "photo_id": "photo-a"},
        {**face("c", "alice", None), "filename": "missing.jpg"},
    ]
    assert eval_faces.face_poses(rows, eval_faces.Originals()) == {
        "a": "frontal",
        "b": "undetected",
        "c": "unreadable",
    }
