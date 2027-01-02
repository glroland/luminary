"""Measures automatic face matching against the faces people tagged by hand,
so a change to the matcher can be shown to beat what production does now.
People only, no pets.

    make eval-faces ARGS="--birthdates target/birthdates.json --pose"

It writes nothing to the database or the photo library: it refuses to run
unless the database session is read-only (PGOPTIONS, set by the Makefile),
and embeds in memory (cached under target/). The reports hold family faces,
so they stay under target/ -- never commit, upload or publish them.

Truth is every manually tagged face with a stored crop. Faces are split into
folds by photo day, so burst shots never sit on both sides; each face is
matched against references built from the other folds.

Two things are swappable, for later matchers and models:

* an embedder: `name`, `needs_original` and
  `__call__(crop, original, box) -> vector`; `original` (the upright RGB
  photo) and `box` are None unless `needs_original`.
* a matcher: `matcher(references, rejections, reject_threshold, rules=None)`
  (`rules` are recognition's veto rules, for the rule comparison) returning
  `match(candidate, threshold) -> (person_id or None, score)`. `references`
  is person_id -> that person's reference faces and `candidate` is a face;
  every face is a dict with its embedding, box, created_at and photo_id.
"""

import argparse
import base64
import hashlib
import html
import io
import json
import math
import os
import random
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from app import face_detection, people, recognition, storage
from app.config import get_face_detection_threshold, get_face_min_size
from app.database import close_pool, get_connection

TARGET_DIR = Path(__file__).resolve().parent.parent / "target"
SWEEP = [round(0.2 + 0.05 * i, 2) for i in range(13)]
FOLDS = 5
VARIANTS = ("rejections", "no_rejections")

# The veto-rule comparison: (label, rules, reject threshold or None if unused).
REJECT_THRESHOLDS = [0.6, 0.7, 0.8]
RULE_THRESHOLDS = SWEEP
_A = frozenset({recognition.SAME_BOX})
_AB = _A | {recognition.NEAR_DUPLICATE}
RULE_SETS = [
    ("none", frozenset(), None),
    ("a", _A, None),
    *(("a+b", _AB, r) for r in REJECT_THRESHOLDS),
    *(("a+b+c", recognition.ALL_VETO_RULES, r) for r in REJECT_THRESHOLDS),
]
# The owner's bar (rates of tagged faces and of simulated strangers).
TARGET = {"correct": 0.28, "wrong": 0.04, "strangers": 0.10}
AUDIT_SCORE = 0.5

AGE_BANDS = ["0-2", "3-5", "6-9", "10-13", "14-17", "18+", "unknown"]
REFERENCE_BANDS = ["1", "2-4", "5-9", "10-19", "20-49", "50+"]
SIZE_BANDS = ["<40", "40-79", "80-159", "160-319", "320+"]
POSES = ["frontal", "three-quarter", "profile", "undetected", "unreadable"]


# --- swappable parts -------------------------------------------------------


class ProductionEmbedder:
    """recognition._embed on the original and the face's box, as a refresh run
    does. A face with no landmarks is all zeros: blank, and no reference."""

    needs_original = True

    @property
    def name(self) -> str:
        return recognition._embedder_id("person")

    def __call__(self, crop, original=None, box=None):
        return recognition._embed(original, box)


_means: dict[tuple, list] = {}


def mean_matcher(references: dict, rejections: dict, reject_threshold: float, rules=None):
    """Production's rule: one mean reference per person, then
    recognition._pick_person. `rules` defaults to production's veto rules."""
    rules = recognition._veto_rules("person") if rules is None else rules
    means = {}
    for person_id, faces in references.items():
        # The stranger simulation rebuilds matchers with the same people in
        # them; their means don't change.
        vectors = np.asarray([face["embedding"] for face in faces], dtype=np.float32)
        key = (vectors.shape, hashlib.sha256(vectors.tobytes()).digest())
        if key not in _means:
            _means[key] = recognition._mean_embedding([face["embedding"] for face in faces])
        means[person_id] = _means[key]
    ids, matrix = recognition._reference_matrix(means) if means else ([], None)

    def match(candidate: dict, threshold: float):
        if not ids:
            return None, 0.0
        ranked = recognition._rank_references(candidate["embedding"], ids, matrix)
        person_id, score, _ = recognition._pick_person(
            candidate, candidate["embedding"], ranked, threshold, rejections, reject_threshold, rules
        )
        return person_id, score

    return match


# --- reading ---------------------------------------------------------------


def require_read_only() -> None:
    with get_connection() as conn:
        value = conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]
    if value != "on":
        sys.exit(
            "Refusing to run: the database session is not read-only. "
            'Use `make eval-faces`, or set PGOPTIONS="-c default_transaction_read_only=on".'
        )


def _fetch(query: str) -> list[dict]:
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(query).fetchall()]


def load_data() -> dict:
    names = {r["id"]: r["name"] for r in _fetch("SELECT id, name FROM individuals WHERE kind = 'person'")}
    manual = _fetch(
        "SELECT f.id, f.photo_id, f.person_id, f.x1, f.y1, f.x2, f.y2, f.thumbnail, p.created_at, p.filename "
        "FROM faces f JOIN individuals i ON i.id = f.person_id LEFT JOIN photos p ON p.id = f.photo_id "
        "WHERE f.tag_source = 'manual' AND f.kind = 'person' AND i.kind = 'person' ORDER BY f.id"
    )
    rejections = _fetch(
        "SELECT r.id, r.photo_id, r.person_id, r.x1, r.y1, r.x2, r.y2, r.thumbnail, p.created_at, p.filename "
        "FROM face_rejections r JOIN individuals i ON i.id = r.person_id "
        "LEFT JOIN photos p ON p.id = r.photo_id WHERE i.kind = 'person' ORDER BY r.id"
    )
    untagged = _fetch(
        "SELECT f.id, f.photo_id, f.x1, f.y1, f.x2, f.y2, p.created_at, p.filename "
        "FROM faces f JOIN photos p ON p.id = f.photo_id "
        "WHERE f.person_id IS NULL AND f.kind = 'person' ORDER BY f.id"
    )
    return {"names": names, "manual": manual, "rejections": rejections, "untagged": untagged}


class Originals:
    """Upright RGB originals, one photo kept at a time. None if unreadable."""

    def __init__(self):
        self._photo_id = None
        self._data = None
        self._image = None

    def data(self, face: dict):
        """The file's own bytes, or None if get() can't decode them."""
        return self._data if self.get(face) is not None else None

    def get(self, face: dict):
        if face["photo_id"] != self._photo_id:
            self._photo_id, self._data, self._image = face["photo_id"], None, None
            try:
                data = storage.read_original_bytes({"filename": face["filename"]}) if face["filename"] else None
                if data:
                    with Image.open(io.BytesIO(data)) as raw:
                        self._image = ImageOps.exif_transpose(raw).convert("RGB")
                    self._data = data
            except Exception as exc:
                print(f"warning: could not read the original of photo {face['photo_id']}: {type(exc).__name__}")
        return self._image


def embed_faces(faces: list[dict], embedder, cache_dir: Path, originals: Originals, skipped: Counter, label: str):
    """Returns the faces that could be embedded, each with `embedding`. Cached on disk by face id, crop hash and model name."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for face in sorted(faces, key=lambda f: (f["photo_id"], f["id"])):
        crop = bytes(face["thumbnail"]) if face["thumbnail"] else None
        if crop is None:
            skipped[f"{label}: no stored crop"] += 1
            continue
        crop_hash = hashlib.sha256(crop).hexdigest()
        key = hashlib.sha256(f"{embedder.name}|{face['id']}|{crop_hash}".encode()).hexdigest()
        path = cache_dir / f"{key}.npy"
        if path.exists():
            embedding = np.load(path)
        else:
            try:
                image = Image.open(io.BytesIO(crop))
                image.load()
            except Exception:
                skipped[f"{label}: crop can't be decoded"] += 1
                continue
            original = box = None
            if embedder.needs_original:
                original = originals.get(face)
                if original is None:
                    skipped[f"{label}: original unreadable"] += 1
                    continue
                box = {k: face[k] for k in ("x1", "y1", "x2", "y2")}
            embedding = np.asarray(embedder(image, original, box), dtype=np.float32)
            np.save(path, embedding)
        done.append({**face, "embedding": embedding})
    return done


# --- split and simulation --------------------------------------------------


def day_of(face: dict) -> str:
    """The day a face's photo was taken; an undated photo is its own group."""
    return face["created_at"][:10] if face["created_at"] else f"undated:{face['photo_id']}"


def assign_folds(faces: list[dict], folds: int, seed: int) -> dict[str, int]:
    """day -> fold. Days are shuffled, then dealt to the emptiest fold."""
    per_day = Counter(day_of(face) for face in faces)
    days = sorted(per_day)
    random.Random(seed).shuffle(days)
    sizes = [0] * folds
    assignment = {}
    for day in days:
        fold = sizes.index(min(sizes))
        assignment[day] = fold
        sizes[fold] += per_day[day]
    return assignment


def _by_person(faces) -> dict:
    grouped: dict = {}
    for face in faces:
        grouped.setdefault(face["person_id"], []).append(face)
    return grouped


def simulate(faces, rejections, fold_of, matcher, thresholds, reject_threshold):
    """Returns (known, strangers, rejected) records. Each record's `predicted`
    maps a threshold to the person named (None for blank)."""
    known, strangers = [], []
    rejected_predictions = {}
    people_ids = sorted({face["person_id"] for face in faces})
    folds = sorted(set(fold_of.values()))

    for fold in folds:
        test = [f for f in faces if fold_of[day_of(f)] == fold]
        references = _by_person(f for f in faces if fold_of[day_of(f)] != fold)
        usable = _by_person(r for r in rejections if fold_of.get(day_of(r)) != fold)
        matchers = {
            "rejections": matcher(references, usable, reject_threshold),
            "no_rejections": matcher(references, {}, reject_threshold),
        }

        def predict(match, face):
            return {t: match(face, t)[0] for t in thresholds}

        for face in test:
            known.append(
                {
                    "face": face,
                    "references": len(references.get(face["person_id"], [])),
                    "predicted": {v: predict(matchers[v], face) for v in VARIANTS},
                }
            )

        # Strangers: this person doesn't exist -- no references, no rejections.
        for person_id in people_ids:
            theirs = [f for f in test if f["person_id"] == person_id]
            if not theirs:
                continue
            without = {k: v for k, v in references.items() if k != person_id}
            absent = {
                "rejections": matcher(without, {k: v for k, v in usable.items() if k != person_id}, reject_threshold),
                "no_rejections": matcher(without, {}, reject_threshold),
            }
            for face in theirs:
                strangers.append({"face": face, "predicted": {v: predict(absent[v], face) for v in VARIANTS}})

        for rejection in rejections:
            if fold_of.get(day_of(rejection)) == fold:
                rejected_predictions[rejection["id"]] = (
                    predict(matchers["no_rejections"], rejection) if rejection["person_id"] in references else None
                )

    # A rejection from a day with no manual face shares no day with any
    # reference, so it is matched against all of them.
    everyone = _by_person(faces)
    match_all = matcher(everyone, {}, reject_threshold)
    rejected = []
    for rejection in rejections:
        if day_of(rejection) in fold_of:
            predicted = rejected_predictions[rejection["id"]]
        elif rejection["person_id"] in everyone:
            predicted = {t: match_all(rejection, t)[0] for t in thresholds}
        else:
            predicted = None
        if predicted is not None:  # no reference for that person: untestable
            rejected.append({"face": rejection, "predicted": predicted})
    return known, strangers, rejected


def compare_rules(faces, rejections, fold_of, matcher, thresholds=RULE_THRESHOLDS) -> list[dict]:
    """Correct / wrong / stranger rates for every rule set and threshold, on
    the same folds as simulate().

    Each face is matched once, at the lowest threshold: _pick_person walks
    people best first and a veto doesn't depend on the threshold, so a higher
    one keeps that answer if its score still clears it, else names nobody."""
    lowest = min(thresholds)
    folds = sorted(set(fold_of.values()))
    people_ids = sorted({face["person_id"] for face in faces})
    rows = []
    for label, rules, reject_threshold in RULE_SETS:
        known, strangers = [], []  # (face, has a reference, (person, score))
        limit = reject_threshold if reject_threshold is not None else 1.0
        for fold in folds:
            test = [f for f in faces if fold_of[day_of(f)] == fold]
            references = _by_person(f for f in faces if fold_of[day_of(f)] != fold)
            usable = _by_person(r for r in rejections if fold_of.get(day_of(r)) != fold)
            match = matcher(references, usable, limit, rules)
            known += [(f, f["person_id"] in references, match(f, lowest)) for f in test]
            for person_id in people_ids:
                theirs = [f for f in test if f["person_id"] == person_id]
                if not theirs:
                    continue
                absent = matcher(
                    {k: v for k, v in references.items() if k != person_id},
                    {k: v for k, v in usable.items() if k != person_id},
                    limit,
                    rules,
                )
                strangers += [(f, False, absent(f, lowest)) for f in theirs]
        for threshold in thresholds:
            outcomes = Counter()
            for face, referenced, (person_id, score) in known:
                if referenced:
                    outcomes["total"] += 1
                    if person_id is not None and score >= threshold:
                        outcomes["correct" if person_id == face["person_id"] else "wrong"] += 1
            named = sum(person_id is not None and score >= threshold for _, _, (person_id, score) in strangers)
            rows.append(
                {
                    "rule": label,
                    "reject_threshold": reject_threshold,
                    "threshold": threshold,
                    "correct": rate(outcomes["correct"], outcomes["total"]),
                    "wrong": rate(outcomes["wrong"], outcomes["total"]),
                    "strangers": rate(named, len(strangers)),
                }
            )
    return rows


def meets_target(row: dict) -> bool:
    correct, wrong, strangers = (row[k]["rate"] for k in ("correct", "wrong", "strangers"))
    return (
        correct is not None
        and correct >= TARGET["correct"]
        and wrong <= TARGET["wrong"]
        and strangers <= TARGET["strangers"]
    )


# --- rejection audit -------------------------------------------------------


def audit_rejections(faces, rejections, names, minimum=AUDIT_SCORE) -> list[dict]:
    """Rejections that look very like a face tagged by hand as the same person
    (so may have been a mistake), closest first."""
    references = _by_person(faces)
    found = []
    for rejection in rejections:
        theirs = references.get(rejection["person_id"])
        if not theirs:
            continue
        score, closest = max(
            ((recognition._cosine_similarity(rejection["embedding"], f["embedding"]), f) for f in theirs),
            key=lambda pair: pair[0],
        )
        if score >= minimum:
            found.append(
                {
                    "crop": bytes(rejection["thumbnail"]),
                    "name": names[rejection["person_id"]],
                    "score": score,
                    "filename": rejection["filename"] or "(photo gone)",
                    "reference": bytes(closest["thumbnail"]),
                    "reference_filename": closest["filename"] or "(photo gone)",
                }
            )
    return sorted(found, key=lambda item: (item["name"], -item["score"]))


# --- metrics ---------------------------------------------------------------


def rate(count: int, of: int) -> dict:
    return {"count": count, "of": of, "rate": count / of if of else None}


def known_metrics(records: list[dict], variant: str, threshold: float) -> dict:
    """Over faces whose person has at least one reference outside their fold.
    The others can't be right, so they are counted on their own."""
    outcomes = Counter()
    for record in records:
        predicted = record["predicted"][variant][threshold]
        if not record["references"]:
            outcomes["unreferenced"] += 1
            outcomes["unreferenced_named"] += predicted is not None
        elif predicted is None:
            outcomes["blank"] += 1
        else:
            outcomes["correct" if predicted == record["face"]["person_id"] else "wrong"] += 1
    total = outcomes["correct"] + outcomes["wrong"] + outcomes["blank"]
    return {
        "correct": rate(outcomes["correct"], total),
        "wrong": rate(outcomes["wrong"], total),
        "blank": rate(outcomes["blank"], total),
        "precision": rate(outcomes["correct"], outcomes["correct"] + outcomes["wrong"]),
        "unreferenced_named": rate(outcomes["unreferenced_named"], outcomes["unreferenced"]),
    }


def stranger_metrics(records: list[dict], variant: str, threshold: float) -> dict:
    return rate(sum(r["predicted"][variant][threshold] is not None for r in records), len(records))


def rejected_metrics(records: list[dict], threshold: float) -> dict:
    return rate(sum(r["predicted"][threshold] == r["face"]["person_id"] for r in records), len(records))


def metrics_at(known, strangers, rejected, threshold: float) -> dict:
    return {
        "known": {v: known_metrics(known, v, threshold) for v in VARIANTS},
        "strangers": {v: stranger_metrics(strangers, v, threshold) for v in VARIANTS},
        "rejected_name_chosen": rejected_metrics(rejected, threshold),
    }


def confusion(records: list[dict], names: dict, threshold: float) -> list[dict]:
    """Who gets named as whom, most frequent first."""
    pairs, totals = Counter(), Counter()
    for record in records:
        truth = record["face"]["person_id"]
        predicted = record["predicted"]["rejections"][threshold]
        totals[truth] += 1
        if predicted is not None and predicted != truth:
            pairs[(truth, predicted)] += 1
    return [
        {"actual": names.get(a, a), "named": names.get(b, b), **rate(n, totals[a])}
        for (a, b), n in sorted(pairs.items(), key=lambda item: (-item[1], item[0]))
    ]


# --- breakdowns ------------------------------------------------------------


def age_band(born: date, created_at) -> str:
    try:
        taken = date.fromisoformat(created_at[:10])
    except (TypeError, ValueError):
        return "unknown"
    age = taken.year - born.year - ((taken.month, taken.day) < (born.month, born.day))
    if age < 0:
        return "unknown"
    for limit, band in ((2, "0-2"), (5, "3-5"), (9, "6-9"), (13, "10-13"), (17, "14-17")):
        if age <= limit:
            return band
    return "18+"


def reference_band(count: int) -> str:
    for limit, band in ((1, "1"), (4, "2-4"), (9, "5-9"), (19, "10-19"), (49, "20-49")):
        if count <= limit:
            return band
    return "50+"


def size_band(face: dict) -> str:
    """By the box's shorter side, in the original's pixels."""
    side = min(face["x2"] - face["x1"], face["y2"] - face["y1"])
    for limit, band in ((40, "<40"), (80, "40-79"), (160, "80-159"), (320, "160-319")):
        if side < limit:
            return band
    return "320+"


def breakdown(known, strangers, threshold: float, key, order=None) -> list[dict]:
    """Per group: the known-people metrics and the stranger rate. `key` takes
    a record; a key needing `references` leaves strangers out."""
    groups: dict = {}
    for kind, records in (("known", known), ("strangers", strangers)):
        for record in records:
            value = key(record)
            if value is not None:
                groups.setdefault(value, {"known": [], "strangers": []})[kind].append(record)
    values = [v for v in order if v in groups] if order else sorted(groups)
    return [
        {
            "group": value,
            **known_metrics(groups[value]["known"], "rejections", threshold),
            "strangers": stranger_metrics(groups[value]["strangers"], "rejections", threshold),
        }
        for value in values
    ]


# --- face angle ------------------------------------------------------------


def pose_from_landmarks(points) -> str:
    """From MTCNN's five points (left eye, right eye, nose, mouth corners):
    how far along the eye line the nose sits from the middle. A rough
    estimate of yaw that ignores head tilt."""
    left, right, nose = (np.asarray(points[i], dtype=np.float64) for i in range(3))
    eyes = right - left
    length = float(eyes @ eyes)
    if not length:
        return "profile"
    offset = abs(float((nose - left) @ eyes) / length - 0.5)
    if offset <= 0.15:
        return "frontal"
    return "three-quarter" if offset <= 0.45 else "profile"


def pose_view(image, box: dict, min_face: int):
    """The face and its surroundings cut from the original and scaled so the
    detector can't pass over it for being small, with the box in that view's
    pixels."""
    width, height = box["x2"] - box["x1"], box["y2"] - box["y1"]
    if width <= 0 or height <= 0:
        return None, None
    left = max(0, int(box["x1"] - width / 2))
    top = max(0, int(box["y1"] - height / 2))
    right = min(image.width, math.ceil(box["x2"] + width / 2))
    bottom = min(image.height, math.ceil(box["y2"] + height / 2))
    if right <= left or bottom <= top:
        return None, None
    scale = max(200, min_face * 4 / 3) / min(width, height)
    view = image.crop((left, top, right, bottom))
    view = view.resize((max(1, round(view.width * scale)), max(1, round(view.height * scale))))
    moved = {
        "x1": (box["x1"] - left) * scale,
        "y1": (box["y1"] - top) * scale,
        "x2": (box["x2"] - left) * scale,
        "y2": (box["y2"] - top) * scale,
    }
    return view, moved


def face_poses(faces: list[dict], originals: Originals) -> dict[str, str]:
    detector = face_detection._load_detector()
    min_face = get_face_min_size()
    poses = {}
    for face in sorted(faces, key=lambda f: (f["photo_id"], f["id"])):
        image = originals.get(face)
        if image is None:
            poses[face["id"]] = "unreadable"
            continue
        view, box = pose_view(image, face, min_face)
        boxes = points = None
        if view is not None:
            try:
                boxes, _, points = detector.detect(view, landmarks=True)
            except ValueError:  # image too small for any face, see detect_faces
                pass
        best, best_iou = None, 0.5
        for i, (x1, y1, x2, y2) in enumerate(boxes if boxes is not None else []):
            iou = people.box_iou(box, {"x1": x1, "y1": y1, "x2": x2, "y2": y2})
            if iou >= best_iou:
                best, best_iou = i, iou
        poses[face["id"]] = "undetected" if best is None else pose_from_landmarks(points[best])
    return poses


# --- strangers sample ------------------------------------------------------


def run_sample(data, faces, rejections, matcher, embedder, cache_dir, originals, count, seed, threshold, reject_threshold):
    """The baseline on random untagged faces: returns (the ones it would name,
    stats). Untagged faces have no stored crop, so this reads originals."""
    chosen = random.Random(seed).sample(data["untagged"], min(count, len(data["untagged"])))
    skipped = Counter()
    candidates = []
    for face in sorted(chosen, key=lambda f: (f["photo_id"], f["id"])):
        file_bytes = originals.data(face)
        crop = people.crop_face_thumbnail(file_bytes, face) if file_bytes else None
        if crop is None:
            skipped["sample: original unreadable or empty box"] += 1
            continue
        candidates.append({**face, "thumbnail": crop})
    candidates = embed_faces(candidates, embedder, cache_dir, originals, skipped, "sample")

    references = _by_person(faces)
    match = matcher(references, _by_person(rejections), reject_threshold)
    named = []
    for face in candidates:
        person_id, score = match(face, threshold)
        if person_id is None:
            continue
        closest = max(
            references[person_id],
            key=lambda ref: recognition._cosine_similarity(face["embedding"], ref["embedding"]),
        )
        named.append(
            {
                "crop": bytes(face["thumbnail"]),
                "name": data["names"][person_id],
                "score": score,
                "reference": bytes(closest["thumbnail"]),
                "filename": face["filename"],
            }
        )
    named.sort(key=lambda item: -item["score"])
    return named, {"requested": count, "run": len(candidates), "named": len(named), "skipped": dict(skipped)}


def _image(data: bytes) -> str:
    return f'<img src="data:image/jpeg;base64,{base64.b64encode(data).decode()}">'


def _page(title: str, headers: list[str], rows: str) -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    return (
        f"<!doctype html><meta charset=utf-8><title>{title}</title>"
        "<style>body{font-family:sans-serif}td{padding:8px;border-bottom:1px solid #ccc}"
        "img{width:160px;height:160px;object-fit:contain}</style>"
        f"<h1>{title}</h1><table><tr>{head}</tr>{rows}</table>"
    )


def audit_page(found: list[dict]) -> str:
    rows = "".join(
        f"<tr><td>{_image(n['crop'])}</td><td>not <b>{html.escape(n['name'])}</b><br>{n['score']:.3f}<br>"
        f"<small>{html.escape(n['filename'])}</small></td><td>{_image(n['reference'])}<br>"
        f"<small>{html.escape(n['reference_filename'])}</small></td></tr>"
        for n in found
    )
    title = f"Rejections that match a hand-tagged face of the same person (&ge; {AUDIT_SCORE}): {len(found)}"
    return _page(title, ["Rejected face", "Rejected as", "Closest hand-tagged face"], rows)


def sample_page(named: list[dict], stats: dict) -> str:
    rows = "".join(
        f"<tr><td>{_image(n['crop'])}</td><td><b>{html.escape(n['name'])}</b><br>{n['score']:.3f}<br>"
        f"<small>{html.escape(n['filename'])}</small></td><td>{_image(n['reference'])}</td></tr>"
        for n in named
    )
    title = f"Untagged faces the matcher would name: {stats['named']} of {stats['run']}"
    return _page(title, ["Face", "Named as", "Closest reference"], rows)


# --- report ----------------------------------------------------------------


def _cell(entry: dict) -> str:
    if entry["rate"] is None:
        return "- (0/0)"
    return f"{entry['rate']:.1%} ({entry['count']}/{entry['of']})"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "None.\n"
    lines = [headers, ["---"] * len(headers), *rows]
    return "".join("| " + " | ".join(str(c).replace("|", "\\|") for c in line) + " |\n" for line in lines)


def summary_markdown(results: dict) -> str:
    config, headline = results["config"], results["headline"]
    parts = [
        "# Face matching eval\n",
        "Holds family names. Keep it local.\n",
        "## Setup\n",
        "".join(f"- {key}: {value}\n" for key, value in config.items()),
        f"\n## At the configured threshold ({config['match_threshold']})\n",
        _table(
            ["", "with rejections", "without rejections"],
            [
                [label, *(_cell(headline["known"][v][metric]) for v in VARIANTS)]
                for label, metric in (
                    ("Known: correct", "correct"),
                    ("Known: wrong person", "wrong"),
                    ("Known: blank", "blank"),
                    ("Precision (correct / named)", "precision"),
                    ("No reference in other folds: named", "unreferenced_named"),
                )
            ]
            + [["Simulated stranger: named", *(_cell(headline["strangers"][v]) for v in VARIANTS)]],
        ),
        f"\nRejected crops, rejections off, rejected name still chosen: {_cell(headline['rejected_name_chosen'])}\n",
        "\n## Threshold sweep\n",
    ]
    for variant in VARIANTS:
        parts.append(f"\n### {variant.replace('_', ' ')}\n\n")
        parts.append(
            _table(
                ["threshold", "correct", "wrong", "blank", "precision", "no-ref named", "stranger named"]
                + ["rejected name chosen (rejections off)"],
                [
                    [row["threshold"]]
                    + [
                        _cell(row["known"][variant][m])
                        for m in ("correct", "wrong", "blank", "precision", "unreferenced_named")
                    ]
                    + [_cell(row["strangers"][variant]), _cell(row["rejected_name_chosen"])]
                    for row in results["sweep"]
                ],
            )
        )
    parts.append(
        "\n## Rejection rules\n\n"
        "(a) same box in the same photo, (b) near-duplicate of a rejected face, (c) closer to a rejected face "
        "than to the reference. Held-out faces share no photo with their rejections, so (a) matches none here.\n\n"
    )
    parts.append(
        _table(
            ["rules", "reject threshold", "threshold", "correct", "wrong", "stranger named", "meets target"],
            [
                [r["rule"], r["reject_threshold"] or "-", r["threshold"]]
                + [_cell(r[m]) for m in ("correct", "wrong", "strangers")]
                + ["yes" if meets_target(r) else ""]
                for r in results["rules"]
            ],
        )
    )
    parts.append(
        f"\n{results['audit']['count']} rejections match a hand-tagged face of the same person at "
        f">= {AUDIT_SCORE}: see audit.html.\n"
    )
    for title, key in (("Who is mistaken for whom", "confusion"), ("Who strangers are named as", "stranger_confusion")):
        parts.append(f"\n## {title}\n\n")
        parts.append(
            _table(["actual", "named as", "of their faces"], [[c["actual"], c["named"], _cell(c)] for c in results[key]])
        )
    for title, rows in results["breakdowns"].items():
        parts.append(f"\n## By {title}\n\n")
        parts.append(
            _table(
                [title, "correct", "wrong", "blank", "precision", "stranger named"],
                [
                    [r["group"]] + [_cell(r[m]) for m in ("correct", "wrong", "blank", "precision", "strangers")]
                    for r in rows
                ],
            )
        )
    sample = results["sample"]
    parts.append("\n## Untagged faces (judge by eye)\n\n")
    if sample.get("note"):
        parts.append(sample["note"] + "\n")
    else:
        parts.append(f"{sample['named']} of {sample['run']} would be named: see sample.html.\n")
    return "".join(parts)


def _flatten(results: dict) -> dict[str, dict]:
    headline = results["headline"]
    flat = {}
    for variant in VARIANTS:
        for metric, entry in headline["known"][variant].items():
            flat[f"known.{metric} ({variant})"] = entry
        flat[f"strangers.named ({variant})"] = headline["strangers"][variant]
    flat["rejected name chosen"] = headline["rejected_name_chosen"]
    for title, rows in results["breakdowns"].items():
        for row in rows:
            for metric in ("correct", "wrong", "strangers"):
                flat[f"{title}={row['group']}.{metric}"] = row[metric]
    return flat


def compare(old: dict, new: dict) -> str:
    lines = []
    for key in ("match_threshold", "reject_threshold", "model", "seed", "folds", "people", "references", "rejections"):
        if old["config"].get(key) != new["config"].get(key):
            lines.append(f"note: {key} differs: {old['config'].get(key)} -> {new['config'].get(key)}")
    before, after = _flatten(old), _flatten(new)
    for key in [*after, *(k for k in before if k not in after)]:
        a, b = before.get(key), after.get(key)
        change = ""
        if a and b and a["rate"] is not None and b["rate"] is not None:
            change = f"  {(b['rate'] - a['rate']) * 100:+.1f} pts"
        lines.append(f"{key}: {_cell(a) if a else 'absent'} -> {_cell(b) if b else 'absent'}{change}")
    return "\n".join(lines)


# --- run -------------------------------------------------------------------


def run(args, embedder=None, matcher=mean_matcher) -> Path:
    embedder = embedder or ProductionEmbedder()
    require_read_only()
    old = json.loads(Path(args.compare).read_text()) if args.compare else None
    birthdates = None
    if args.birthdates:
        entries = json.loads(Path(args.birthdates).read_text())
        birthdates = {n: date.fromisoformat(d) for n, d in entries.items() if d}  # blank = not known
    have_library = bool(os.environ.get("LUMINARY_PHOTOS_URI"))
    if not have_library and (args.pose or embedder.needs_original):
        sys.exit("LUMINARY_PHOTOS_URI is needed to read originals (--pose).")

    threshold = recognition._match_threshold("person")
    reject_threshold = recognition._reject_threshold("person")
    thresholds = sorted({*SWEEP, threshold})

    data = load_data()
    names = data["names"]
    cache_dir = Path(args.cache_dir)
    originals = Originals()
    skipped = Counter()
    faces = embed_faces(data["manual"], embedder, cache_dir, originals, skipped, "manual face")
    rejections = embed_faces(data["rejections"], embedder, cache_dir, originals, skipped, "rejection")
    if not faces:
        sys.exit("No manually tagged faces with a stored crop: nothing to measure.")
    print(f"{len(faces)} manual faces, {len(rejections)} rejections embedded; matching...")

    fold_of = assign_folds(faces, FOLDS, args.seed)
    known, strangers, rejected = simulate(faces, rejections, fold_of, matcher, thresholds, reject_threshold)

    def person(record):
        return names[record["face"]["person_id"]]

    breakdowns = {
        "person": breakdown(known, strangers, threshold, person),
        "reference count": breakdown(
            known,
            strangers,
            threshold,
            lambda r: reference_band(r["references"]) if r.get("references") else None,
            REFERENCE_BANDS,
        ),
        "face size (px)": breakdown(known, strangers, threshold, lambda r: size_band(r["face"]), SIZE_BANDS),
        "photo year": breakdown(known, strangers, threshold, lambda r: (r["face"]["created_at"] or "unknown")[:4]),
    }
    if birthdates is not None:
        unmatched = sorted(set(birthdates) - set(names.values()))
        if unmatched:
            print(f"warning: {len(unmatched)} name(s) in the birthdates file match no person: {', '.join(unmatched)}")
        breakdowns["age"] = breakdown(
            known,
            strangers,
            threshold,
            lambda r: age_band(birthdates[person(r)], r["face"]["created_at"]) if person(r) in birthdates else "unknown",
            AGE_BANDS,
        )
    if args.pose:
        print("Estimating face angles from the originals...")
        poses = face_poses(faces, originals)
        breakdowns["face angle"] = breakdown(known, strangers, threshold, lambda r: poses[r["face"]["id"]], POSES)

    print("Comparing rejection rules...")
    rules = compare_rules(faces, rejections, fold_of, matcher)
    audit = audit_rejections(faces, rejections, names)

    named, sample = [], {"note": "Not run (--sample 0)."}
    if args.sample > 0 and not have_library:
        sample = {"note": "Not run: LUMINARY_PHOTOS_URI is not set, and untagged faces have no stored crop."}
    elif args.sample > 0:
        print(f"Matching up to {args.sample} untagged faces from their originals...")
        named, sample = run_sample(
            data, faces, rejections, matcher, embedder, cache_dir, originals,
            args.sample, args.seed, threshold, reject_threshold,
        )  # fmt: skip

    results = {
        "config": {
            "run_at": datetime.now().isoformat(timespec="seconds"),
            "model": embedder.name,
            "matcher": matcher.__name__,
            "match_threshold": threshold,
            "reject_threshold": reject_threshold,
            "seed": args.seed,
            "folds": FOLDS,
            "people": len({f["person_id"] for f in faces}),
            "references": len(faces),
            "rejections": len(rejections),
            "untagged_faces": len(data["untagged"]),
            "skipped": dict(skipped) or "none",
            **(
                {"pose_detector": f"MTCNN threshold={get_face_detection_threshold()} min_size={get_face_min_size()}"}
                if args.pose
                else {}
            ),
        },
        "headline": metrics_at(known, strangers, rejected, threshold),
        "sweep": [{"threshold": t, **metrics_at(known, strangers, rejected, t)} for t in thresholds],
        "confusion": confusion(known, names, threshold),
        "stranger_confusion": confusion(strangers, names, threshold),
        "breakdowns": breakdowns,
        "rules": rules,
        "audit": {"count": len(audit)},
        "sample": sample,
    }

    out = Path(args.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, indent=2))
    (out / "summary.md").write_text(summary_markdown(results))
    (out / "audit.html").write_text(audit_page(audit))
    if "note" not in sample:
        (out / "sample.html").write_text(sample_page(named, sample))

    known_now = results["headline"]["known"]["rejections"]
    print(
        f"At {threshold}: correct {_cell(known_now['correct'])}, wrong {_cell(known_now['wrong'])}, "
        f"blank {_cell(known_now['blank'])}, precision {_cell(known_now['precision'])}, "
        f"strangers named {_cell(results['headline']['strangers']['rejections'])}"
    )
    best = sorted((r for r in rules if meets_target(r)), key=lambda r: -r["correct"]["rate"])[:5]
    print(f"Rules meeting the target: {'' if best else 'none'}")
    for r in best:
        print(
            f"  {r['rule']} reject={r['reject_threshold']} threshold={r['threshold']}: correct {_cell(r['correct'])}, "
            f"wrong {_cell(r['wrong'])}, strangers {_cell(r['strangers'])}"
        )
    print(f"{len(audit)} rejections to check in audit.html")
    print(f"Wrote {out}")
    if old:
        print(compare(old, results))
    return out


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Read-only face matching eval (people only).")
    parser.add_argument("--birthdates", help='JSON {"name": "YYYY-MM-DD"}, for the age breakdown; keep out of git')
    parser.add_argument("--pose", action="store_true", help="break down by face angle (reads originals)")
    parser.add_argument("--sample", type=int, default=200, help="untagged faces to try (reads originals); 0 = none")
    parser.add_argument("--compare", help="an earlier results.json to print the change against")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", default=str(TARGET_DIR / "eval-results" / "faces"))
    parser.add_argument("--cache-dir", default=str(TARGET_DIR / "eval-cache" / "faces"))
    return parser.parse_args(argv)


def main(argv=None) -> None:
    try:
        run(parse_args(argv))
    finally:
        close_pool()


if __name__ == "__main__":
    main()
