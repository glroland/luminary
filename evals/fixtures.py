"""A small, fixed photo library and in-memory stand-ins for the `storage`
search functions chat.py's tools call, so the chat evals need no Postgres,
no photos backend and no embedding model.

What is real in an eval run: chat.py's tool definitions (the only prompt
the model gets -- there is no system message), the tool handlers, the
search-list logic and the tag-preference rewrite (`_prefer_tag`). What is
faked: only the data behind `storage`. The fake semantic search is a crude
word-overlap score; it is NOT meant to rank like the real embedding model,
only to return something plausible, so the evals judge *which tool the
model chose and how it combined them*, not search quality (see
api/eval_search.py for that).

The library is built so that the user's own labelling (tags) and the
free-text descriptions disagree on purpose:

- some Beach-tagged photos never say "beach" in their description
  ("children building a sandcastle"), and
- some untagged photos do say it ("a beach themed cake", "a beach painting").

A model that reaches for the description search when a tag covers the
subject therefore gets a visibly wrong answer, not merely a slower one.
"""

import re
from typing import Optional

# id, filename, created_at, description, (country, state, city), media_kind,
# tags, people (a name twice = two faces of that individual in the photo),
# trip, albums
_ROWS = [
    ("p01", "outer-banks/IMG_001.jpg", "2024-07-04T10:00:00", "Two children building a sandcastle by the waves",
     ("United States", "North Carolina", "Nags Head"), "image", ["Beach", "Favorites"], ["Alice"], "Outer Banks 2024", ["Summer 2024"]),
    ("p02", "outer-banks/IMG_002.jpg", "2024-07-05T06:30:00", "A woman walking along the shoreline at sunrise",
     ("United States", "North Carolina", "Nags Head"), "image", ["Beach"], ["Alice"], "Outer Banks 2024", ["Summer 2024"]),
    ("p03", "outer-banks/IMG_003.jpg", "2024-07-05T15:10:00", "A dog running through shallow surf",
     ("United States", "North Carolina", "Nags Head"), "image", ["Beach"], ["Rex"], "Outer Banks 2024", ["Summer 2024"]),
    ("p04", "france/IMG_004.jpg", "2023-06-10T12:00:00", "Family picnic under umbrellas on the sand",
     ("France", "Normandy", "Étretat"), "image", ["Beach"], ["Alice", "Bob"], "France 2023", []),
    ("p05", "parties/IMG_005.jpg", "2022-12-10T18:00:00", "Birthday party with a beach themed cake",
     ("United States", "Georgia", "Alpharetta"), "image", ["Birthday"], ["Bob"], None, []),
    ("p06", "home/IMG_006.jpg", "2022-02-01T09:00:00", "Living room with a framed beach painting above the sofa",
     ("United States", "Georgia", "Alpharetta"), "image", [], [], None, []),
    ("p07", "concerts/IMG_007.jpg", "2024-09-14T21:00:00", "Crowd and stage lights while the band plays",
     ("United States", "Georgia", "Atlanta"), "image", ["Concert"], ["Alice", "Bob"], None, []),
    ("p08", "concerts/IMG_008.jpg", "2024-09-14T21:30:00", "Guitarist on stage under red lights",
     ("United States", "Georgia", "Atlanta"), "image", ["Concert", "Favorites"], ["Bob"], None, []),
    ("p09", "school/IMG_009.jpg", "2023-05-20T14:00:00", "Kids in a concert style talent show at school",
     ("United States", "Georgia", "Alpharetta"), "image", [], [], None, []),
    ("p10", "parties/IMG_010.jpg", "2023-03-02T17:00:00", "Candles on a chocolate cake",
     ("United States", "Georgia", "Alpharetta"), "image", ["Birthday"], ["Bob"], None, []),
    ("p11", "parties/IMG_011.jpg", "2023-03-02T17:30:00", "Friends laughing around a table",
     ("United States", "Georgia", "Alpharetta"), "image", ["Birthday"], ["Alice", "Alice", "Bob"], None, []),
    ("p12", "boone/IMG_012.jpg", "2024-07-20T09:00:00", "Trail through a pine forest with a stone marker",
     ("United States", "North Carolina", "Boone"), "image", ["Hiking"], ["Bob"], "Boone Trip 2024", ["Summer 2024"]),
    ("p13", "boone/IMG_013.jpg", "2024-07-20T11:30:00", "View from a rocky summit across the valley",
     ("United States", "North Carolina", "Boone"), "image", ["Hiking"], ["Alice", "Bob"], "Boone Trip 2024", []),
    ("p14", "boone/IMG_014.jpg", "2024-07-21T10:00:00", "Waterfall beside the trail",
     ("United States", "North Carolina", "Boone"), "image", [], [], "Boone Trip 2024", []),
    ("p15", "christmas/IMG_015.jpg", "2023-12-25T07:00:00", "Decorated tree with presents underneath",
     ("United States", "Georgia", "Alpharetta"), "image", ["Christmas"], ["Alice"], None, ["Family Christmas"]),
    ("p16", "christmas/IMG_016.jpg", "2023-12-25T08:00:00", "Kids opening gifts in pajamas",
     ("United States", "Georgia", "Alpharetta"), "image", ["Christmas"], ["Alice", "Bob"], None, ["Family Christmas"]),
    ("p17", "christmas/IMG_017.jpg", "2022-12-25T18:00:00", "Snow in the front yard with string lights",
     ("United States", "Georgia", "Alpharetta"), "image", ["Christmas", "Favorites"], [], None, []),
    ("p18", "pets/IMG_018.jpg", "2024-02-11T13:00:00", "Dog asleep on a couch",
     ("United States", "Georgia", "Alpharetta"), "image", [], ["Rex"], None, []),
    ("p19", "pets/IMG_019.jpg", "2024-03-03T16:00:00", "Dog catching a frisbee in the park",
     ("United States", "Georgia", "Alpharetta"), "image", ["Favorites"], ["Rex"], None, []),
    ("p20", "outer-banks/MOV_020.mp4", "2024-07-04T11:00:00", "Waves crashing on the shore, video clip",
     ("United States", "North Carolina", "Nags Head"), "video", ["Beach"], ["Alice"], "Outer Banks 2024", []),
    ("p21", "christmas/MOV_021.mov", "2023-12-25T08:30:00", "Kids unwrapping gifts, video clip",
     ("United States", "Georgia", "Alpharetta"), "video", ["Christmas"], ["Alice", "Bob"], None, ["Family Christmas"]),
    ("p22", "misc/IMG_022.jpg", "2021-05-01T20:00:00", "Sunset over a lake",
     ("United States", "Georgia", "Alpharetta"), "image", [], ["Alice"], None, []),
    ("p23", "misc/IMG_023.jpg", "2021-05-02T20:10:00", "Sunset over distant mountains",
     ("United States", "North Carolina", "Boone"), "image", [], [], None, []),
    ("p24", "misc/IMG_024.jpg", "2020-08-15T12:00:00", "Snow covered street in the city",
     ("Canada", "Quebec", "Montreal"), "image", [], [], None, []),
    ("p25", "misc/IMG_025.jpg", "2019-04-10T09:00:00", "A cat on a windowsill",
     ("United States", "Georgia", "Alpharetta"), "image", [], [], None, []),
    # For the multi-condition cases: one condition differs between these.
    ("p26", "home/IMG_026.jpg", "2022-04-02T15:00:00", "A girl playing with a ball in the back yard",
     ("United States", "Georgia", "Alpharetta"), "image", [], ["Alice", "Rex"], None, []),
    ("p27", "park/IMG_027.jpg", "2022-04-09T15:00:00", "A girl playing with a ball on the grass",
     ("United States", "Georgia", "Alpharetta"), "image", [], ["Alice", "Rex"], None, []),
    ("p28", "home/IMG_028.jpg", "2022-04-10T17:00:00", "A girl and a dog sitting on the porch steps",
     ("United States", "Georgia", "Alpharetta"), "image", [], ["Alice", "Rex"], None, []),
]

PEOPLE = {  # name -> (kind, group)
    "Alice": ("person", "Family"),
    "Bob": ("person", "Family"),
    "Rex": ("pet", None),
}

TRIPS = {  # name -> (kind, start, end)
    "Outer Banks 2024": ("trip", "2024-07-04", "2024-07-05"),
    "Boone Trip 2024": ("trip", "2024-07-20", "2024-07-21"),
    "France 2023": ("trip", "2023-06-10", "2023-06-10"),
}


def _build() -> list[dict]:
    photos = []
    for pid, filename, created_at, description, (country, state, city), kind, tags, people, trip, albums in _ROWS:
        photos.append(
            {
                "id": pid, "filename": filename, "created_at": created_at, "description": description,
                "location_country": country, "location_state": state, "location_city": city,
                "media_kind": kind, "tags": tags, "people": people, "trip": trip, "albums": albums,
            }
        )
    return photos


PHOTOS = _build()
TAG_NAMES = sorted({tag for p in PHOTOS for tag in p["tags"]})
ALBUM_NAMES = sorted({a for p in PHOTOS for a in p["albums"]})


def _newest_first(photos: list[dict]) -> list[dict]:
    return sorted(photos, key=lambda p: p["created_at"], reverse=True)


def _out(photo: dict, **extra) -> dict:
    return {"id": photo["id"], "filename": photo["filename"], "created_at": photo["created_at"], **extra}


def _restrict(photos: list[dict], photo_ids: Optional[list[str]]) -> list[dict]:
    return photos if photo_ids is None else [p for p in photos if p["id"] in set(photo_ids)]


def _match(names: list[str], query: str) -> list[str]:
    """storage._match_names: an exact name ignoring case, else every name containing it."""
    q = query.strip().casefold()
    exact = [n for n in names if n.casefold() == q]
    return exact or [n for n in names if q and q in n.casefold()]


# --- ground truth, for the cases' `expect` filters ---------------------------


def select(spec: dict) -> set[str]:
    """Ids of the photos matching every key of `spec`: tag, person (a name or
    a list; all must be in the photo), any_person (a list; at least one),
    album, trip, year, media_kind,
    country, state, city, ids (an explicit list)."""
    if "ids" in spec:
        return set(spec["ids"])
    hits = set()
    for p in PHOTOS:
        people = [spec["person"]] if isinstance(spec.get("person"), str) else spec.get("person", [])
        ok = (
            ("tag" not in spec or spec["tag"] in p["tags"])
            and all(name in p["people"] for name in people)
            and ("any_person" not in spec or any(name in p["people"] for name in spec["any_person"]))
            and ("album" not in spec or spec["album"] in p["albums"])
            and ("trip" not in spec or spec["trip"] == p["trip"])
            and ("year" not in spec or p["created_at"].startswith(str(spec["year"])))
            and ("media_kind" not in spec or p["media_kind"] == spec["media_kind"])
            and ("country" not in spec or spec["country"].casefold() in p["location_country"].casefold())
            and ("state" not in spec or spec["state"].casefold() in p["location_state"].casefold())
            and ("city" not in spec or spec["city"].casefold() in p["location_city"].casefold())
        )
        if ok:
            hits.add(p["id"])
    return hits


# --- stand-ins for storage.* ---------------------------------------------------

_STOPWORDS = {"a", "an", "the", "of", "in", "on", "at", "with", "and", "or", "photo", "photos", "picture", "pictures", "image", "images"}
_SYNONYMS = {
    "kid": "child", "children": "child", "kids": "child", "child": "child",
    "sea": "wave", "ocean": "wave", "surf": "wave", "waves": "wave", "shoreline": "shore",
    "puppy": "dog", "dogs": "dog",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z]+", text.casefold())
    out = set()
    for word in words:
        if word in _STOPWORDS:
            continue
        word = _SYNONYMS.get(word, word)
        out.add(word[:-1] if word.endswith("s") and len(word) > 3 else word)
    return out


def search_photos(query, threshold, limit=500, photo_ids=None, rerank=None, progress=None, cancelled=None):
    """Word overlap between the query and the *description only* (like the
    real one, tags and names are not looked at)."""
    wanted = _tokens(query)
    results = []
    if wanted:
        for photo in _restrict(PHOTOS, photo_ids):
            coverage = len(wanted & _tokens(photo["description"])) / len(wanted)
            if coverage:
                similarity = 0.25 + 0.7 * coverage
                if similarity >= threshold:
                    results.append(_out(photo, similarity=similarity))
    results.sort(key=lambda r: r["similarity"], reverse=True)
    return results[:limit]


def search_photos_by_text(text, limit=500, photo_ids=None, path_only=False):
    words = text.casefold().split()
    results = []
    for photo in _restrict(PHOTOS, photo_ids):
        fields = [photo["filename"]] if path_only else [
            photo["filename"], photo["description"], photo["location_city"], photo["location_state"],
            photo["location_country"], *photo["people"], *photo["tags"],
        ]
        haystack = " ".join(fields).casefold()
        if all(word in haystack for word in words):
            results.append(photo)
    return [_out(p) for p in (sorted(results, key=lambda p: p["filename"]) if path_only else _newest_first(results))][:limit]


def list_individual_names():
    return [
        {"name": name, "kind": kind, "group": group, "photo_count": sum(1 for p in PHOTOS if name in p["people"])}
        for name, (kind, group) in sorted(PEOPLE.items())
    ]


def list_tag_names():
    return [{"name": tag, "photo_count": sum(1 for p in PHOTOS if tag in p["tags"])} for tag in TAG_NAMES]


def list_album_names():
    return [{"name": a, "photo_count": sum(1 for p in PHOTOS if a in p["albums"])} for a in ALBUM_NAMES]


def list_trip_names():
    return [
        {"name": name, "kind": kind, "start": start, "end": end, "photo_count": sum(1 for p in PHOTOS if p["trip"] == name)}
        for name, (kind, start, end) in sorted(TRIPS.items(), key=lambda item: item[1][1])
    ]


def search_photos_by_individual(name, limit=500, photo_ids=None):
    """`name` may be a list of alternative names: each resolved on its own, unioned."""
    groups = {g for _, g in PEOPLE.values() if g}
    people, matched = [], []
    for candidate in [name] if isinstance(name, str) else name:
        found = _match(list(PEOPLE), candidate)
        if found:
            hits, label = found, found
        else:
            label = _match(sorted(groups), candidate)
            hits = [n for n, (_, g) in PEOPLE.items() if g in label]
        people += [n for n in hits if n not in people]
        matched += [n for n in label if n not in matched]
    if not matched:
        return [], []
    photos = [p for p in _restrict(PHOTOS, photo_ids) if set(p["people"]) & set(people)]
    return matched, [_out(p) for p in _newest_first(photos)][:limit]


def search_photos_by_repeated_individual(min_faces=2, name=None, limit=500, photo_ids=None):
    people = list(PEOPLE)
    matched = ["any individual"]
    if name:
        people = _match(list(PEOPLE), name)
        matched = people
        if not people:
            return [], []
    photos = [
        p for p in _restrict(PHOTOS, photo_ids)
        if any(p["people"].count(person) >= min_faces for person in people)
    ]
    return matched, [_out(p) for p in _newest_first(photos)][:limit]


def search_photos_by_tag(name, limit=500, photo_ids=None):
    tags = _match(TAG_NAMES, name)
    if not tags:
        return [], []
    photos = [p for p in _restrict(PHOTOS, photo_ids) if set(p["tags"]) & set(tags)]
    return tags, [_out(p) for p in _newest_first(photos)][:limit]


def search_photos_by_album(name, limit=500, photo_ids=None):
    albums = _match(ALBUM_NAMES, name)
    if not albums:
        return [], []
    photos = [p for p in _restrict(PHOTOS, photo_ids) if set(p["albums"]) & set(albums)]
    return albums, [_out(p) for p in _newest_first(photos)][:limit]


def search_photos_by_trip(name, limit=500, photo_ids=None):
    trips = _match(list(TRIPS), name)
    if not trips:
        return [], []
    photos = [p for p in _restrict(PHOTOS, photo_ids) if p["trip"] in trips]
    return trips, [_out(p) for p in sorted(photos, key=lambda p: p["created_at"])][:limit]


def search_photos_by_details(media_kind=None, date_from=None, date_to=None, country=None, state=None, city=None,
                             limit=500, photo_ids=None):
    results = []
    for p in _restrict(PHOTOS, photo_ids):
        if media_kind and p["media_kind"] != media_kind:
            continue
        if date_from and p["created_at"][: len(date_from)] < date_from:
            continue
        if date_to and p["created_at"][: len(date_to)] > date_to:
            continue
        if country and country.casefold() not in p["location_country"].casefold():
            continue
        if state and state.casefold() not in p["location_state"].casefold():
            continue
        if city and city.casefold() not in p["location_city"].casefold():
            continue
        results.append(p)
    return [_out(p) for p in _newest_first(results)][:limit]


STORAGE_PATCHES = {
    "search_photos": search_photos,
    "search_photos_by_text": search_photos_by_text,
    "list_individual_names": list_individual_names,
    "list_tag_names": list_tag_names,
    "list_album_names": list_album_names,
    "list_trip_names": list_trip_names,
    "search_photos_by_individual": search_photos_by_individual,
    "search_photos_by_repeated_individual": search_photos_by_repeated_individual,
    "search_photos_by_tag": search_photos_by_tag,
    "search_photos_by_album": search_photos_by_album,
    "search_photos_by_trip": search_photos_by_trip,
    "search_photos_by_details": search_photos_by_details,
}

# notes.py functions; the fixture library has no notes.
NOTE_PATCHES = {"find_notes": lambda **kwargs: []}
