"""Albums: named, *dynamic* views of the library -- see routers/albums.py and
db/create_tables.sql's `albums` section.

Membership is never stored. `member_ids` computes it each time an album is
opened, as the UNION of three independent sources:

  * manual picks (`album_photos`),
  * photos carrying any (or, `tag_match = 'all'`, every) tag in `album_tags`,
  * photos with a face tagged to any (or every) individual in
    `album_individuals`,

then, if a date range is set, keeps only photos whose own date falls inside
it, inclusive of both end days. Photos with no date never satisfy a range.
Finally, *excluded* tags and individuals (`mode = 'exclude'` in `album_tags` /
`album_individuals`) remove every photo carrying any of them -- manual picks
included -- except that an included tag wins: a photo the tag rule selects stays
(unless the exclusion is a child's and the included tags are only inherited).
Included individuals get the same priority only with `individual_match =
'always'` (otherwise it selects like 'any'). Without any of the three sources, an album with a date range and/or
exclusions starts from every photo (so an album with only an excluded tag is
the whole library minus that tag). An album with nothing at all is empty. `created_at` is stored as
the photo's wall-clock ISO string (see storage.py), so the day is its first
ten characters -- no time zone is applied, same as trips.

At most one album is the default (`is_default`): the web UI opens the
gallery on it when the page first loads. Set/cleared through update_album.

An album may name a parent (`parent_id`) and so inherit its tag, individual
and date rules, through any number of levels; where they conflict the child's
rule wins (_effective_rules). Manual picks, slideshow settings, tokens and the
default flag are never inherited.

Postgres only: albums never touch the photos backend.
"""

import logging
import re
import secrets
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from .database import get_connection

logger = logging.getLogger(__name__)

_PARENT_LOCK_KEY = 0x616C62  # "alb": serialises changes to albums.parent_id

MATCH_MODES = ("any", "all")
# "always": any of them, and the photo stays despite exclusions.
INDIVIDUAL_MATCH_MODES = (*MATCH_MODES, "always")

DEFAULT_ROTATION_MINUTES = 15
MIN_ROTATION_MINUTES = 1
MAX_ROTATION_MINUTES = 1440

TRANSITIONS = ("fade", "fade_through_black", "slide", "zoom", "random")
DEFAULT_TRANSITION = "fade"

MIN_TOKEN_LENGTH = 16
MAX_TOKEN_LENGTH = 128
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class AlbumInvalid(ValueError):
    """Bad input (mapped to 422 by the router)."""


class AlbumHasChildren(Exception):
    """Other albums inherit from this one (mapped to 409). Deleting it would
    silently change what they hold, e.g. by dropping an inherited exclusion."""


def _day(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if value else None


def _id_sets(conn, album_id: str) -> tuple[list[str], list[str]]:
    tag_ids = [
        r["tag_id"]
        for r in conn.execute(
            "SELECT tag_id FROM album_tags WHERE album_id = %s AND mode = 'include' ORDER BY tag_id",
            (album_id,),
        ).fetchall()
    ]
    individual_ids = [
        r["individual_id"]
        for r in conn.execute(
            "SELECT individual_id FROM album_individuals WHERE album_id = %s AND mode = 'include' "
            "ORDER BY individual_id",
            (album_id,),
        ).fetchall()
    ]
    return tag_ids, individual_ids


def _excluded_tag_ids(conn, album_id: str) -> list[str]:
    return [
        r["tag_id"]
        for r in conn.execute(
            "SELECT tag_id FROM album_tags WHERE album_id = %s AND mode = 'exclude' ORDER BY tag_id",
            (album_id,),
        ).fetchall()
    ]


def _excluded_individual_ids(conn, album_id: str) -> list[str]:
    return [
        r["individual_id"]
        for r in conn.execute(
            "SELECT individual_id FROM album_individuals WHERE album_id = %s AND mode = 'exclude' "
            "ORDER BY individual_id",
            (album_id,),
        ).fetchall()
    ]


def _ancestors(conn, album: dict) -> list[dict]:
    """The album's parent, grandparent, ... nearest first. Stops at a missing
    row, and at a repeat (_check_parent refuses cycles; this is the backstop)."""
    chain: list[dict] = []
    seen = {album["id"]}
    parent_id = album.get("parent_id")
    while parent_id and parent_id not in seen:
        row = conn.execute("SELECT * FROM albums WHERE id = %s", (parent_id,)).fetchone()
        if not row:
            break
        chain.append(dict(row))
        seen.add(parent_id)
        parent_id = row["parent_id"]
    return chain


def _effective_rules(conn, album: dict) -> dict:
    """The album's rules merged over its ancestors', applied root first so the
    nearer album wins every conflict:

      * a tag / individual it includes or excludes replaces what was inherited
        for that same tag / individual;
      * its any/all choice applies if it includes anything of that kind itself;
      * each end of its date range replaces the inherited one, and drops an
        inherited other end that it contradicts.

    `tags` and `individuals` are {id: "include" | "exclude"}; `levels` says
    how near the album each of those was set (higher is nearer)."""
    rules = {
        "tags": {}, "individuals": {}, "tag_match": "any", "individual_match": "any",
        "date_from": None, "date_to": None, "levels": {},
    }
    for depth, level in enumerate([*reversed(_ancestors(conn, album)), album]):
        included_tags, included_people = _id_sets(conn, level["id"])
        excluded_tags = _excluded_tag_ids(conn, level["id"])
        excluded_people = _excluded_individual_ids(conn, level["id"])
        rules["levels"].update({i: depth for i in [*included_tags, *included_people, *excluded_tags, *excluded_people]})
        rules["tags"].update({i: "include" for i in included_tags})
        rules["tags"].update({i: "exclude" for i in excluded_tags})
        rules["individuals"].update({i: "include" for i in included_people})
        rules["individuals"].update({i: "exclude" for i in excluded_people})
        if included_tags:
            rules["tag_match"] = level["tag_match"]
        if included_people:
            rules["individual_match"] = level["individual_match"]
        date_from, date_to = level["date_from"], level["date_to"]
        if date_from:
            rules["date_from"] = date_from
            if not date_to and rules["date_to"] and rules["date_to"] < date_from:
                rules["date_to"] = None
        if date_to:
            rules["date_to"] = date_to
            if not date_from and rules["date_from"] and rules["date_from"] > date_to:
                rules["date_from"] = None
    return rules


def _ids_with(modes: dict, mode: str) -> list[str]:
    return sorted(i for i, m in modes.items() if m == mode)


def _tag_source(tag_ids: list[str], match: str) -> tuple[str, list]:
    """Subquery for the photos the included tags select."""
    sql = "SELECT photo_id FROM photo_tags WHERE tag_id = ANY(%s)"
    if match == "all":
        return sql + " GROUP BY photo_id HAVING COUNT(DISTINCT tag_id) = %s", [tag_ids, len(tag_ids)]
    return sql, [tag_ids]


def _overrides(rules: dict, level: int) -> list[tuple[str, list]]:
    """Subqueries for the photos that stay despite an exclusion set at `level`:
    those the included tags select, and, with individual_match "always", those
    showing an included individual -- in each case one set at that level or
    nearer the album."""
    kept = []
    tag_ids = _overriding_tags(rules, level)
    if tag_ids:
        kept.append(_tag_source(tag_ids, rules["tag_match"]))
    if rules["individual_match"] == "always":
        people = [i for i in _ids_with(rules["individuals"], "include") if rules["levels"][i] >= level]
        if people:
            kept.append(("SELECT photo_id FROM faces WHERE person_id = ANY(%s)", [people]))
    return kept


def _overriding_tags(rules: dict, level: int) -> list[str]:
    """The included tags that beat an exclusion set at `level`: those set at
    that level or nearer the album. With "all" the tags act as one rule, as near
    as its nearest tag."""
    included = _ids_with(rules["tags"], "include")
    if rules["tag_match"] == "all":
        return included if any(rules["levels"][i] >= level for i in included) else []
    return [i for i in included if rules["levels"][i] >= level]


def _filters(rules, excluded_tags, excluded_people, date_from, date_to) -> tuple[list[str], list]:
    """WHERE conditions on `photos p` for one set of exclusions and dates."""
    where: list[str] = []
    params: list = []
    # photo_id is never NULL in faces, so NOT IN is safe.
    for subquery, excluded in (
        ("SELECT photo_id FROM photo_tags WHERE tag_id = ANY(%s)", excluded_tags),
        ("SELECT photo_id FROM faces WHERE person_id = ANY(%s)", excluded_people),
    ):
        for level in sorted({rules["levels"][i] for i in excluded}):
            clause = f"p.id NOT IN ({subquery})"
            params.append([i for i in excluded if rules["levels"][i] == level])
            for kept, kept_params in _overrides(rules, level):
                clause += f" OR p.id IN ({kept})"
                params += kept_params
            where.append(f"({clause})")
    if date_from or date_to:
        where.append("p.created_at IS NOT NULL")  # undated never satisfies a range
        if date_from:
            where.append("left(p.created_at, 10) >= %s")
            params.append(_day(date_from))
        if date_to:
            where.append("left(p.created_at, 10) <= %s")
            params.append(_day(date_to))
    return where, params


def member_ids(conn, album: dict) -> list[str]:
    """Photo ids in the album right now, newest first (undated last).

    Included tags (and "always" individuals) override exclusions (_overrides),
    not date ranges.

    Rules may be inherited (_effective_rules); manual picks never are. The
    album's own rules filter everything, its manual picks included. What it
    only inherits never removes one of its own picks: the pick is the child's
    say, and the child wins."""
    rules = _effective_rules(conn, album)
    tag_ids = _ids_with(rules["tags"], "include")
    individual_ids = _ids_with(rules["individuals"], "include")
    excluded_tags = _ids_with(rules["tags"], "exclude")
    excluded_people = _ids_with(rules["individuals"], "exclude")

    own_excluded_tags = _excluded_tag_ids(conn, album["id"])
    own_excluded_people = _excluded_individual_ids(conn, album["id"])
    own_where, own_params = _filters(
        rules, own_excluded_tags, own_excluded_people, album["date_from"], album["date_to"]
    )
    inherited_where, inherited_params = _filters(
        rules,
        [i for i in excluded_tags if i not in own_excluded_tags],
        [i for i in excluded_people if i not in own_excluded_people],
        None if album["date_from"] else rules["date_from"],
        None if album["date_to"] else rules["date_to"],
    )

    sources: list[str] = []
    source_params: list = []
    if tag_ids:
        sql, sql_params = _tag_source(tag_ids, rules["tag_match"])
        sources.append(sql)
        source_params += sql_params

    if individual_ids:
        if rules["individual_match"] == "all":
            sources.append(
                "SELECT photo_id FROM faces WHERE person_id = ANY(%s) "
                "GROUP BY photo_id HAVING COUNT(DISTINCT person_id) = %s"
            )
            source_params += [individual_ids, len(individual_ids)]
        else:
            sources.append("SELECT photo_id FROM faces WHERE person_id = ANY(%s)")
            source_params.append(individual_ids)

    has_manual = (
        conn.execute("SELECT 1 FROM album_photos WHERE album_id = %s LIMIT 1", (album["id"],)).fetchone()
        is not None
    )
    has_filter = bool(excluded_tags or excluded_people or rules["date_from"] or rules["date_to"])

    # What the rules select, before the manual picks are added.
    base: list[str] = []
    base_params: list = []
    if sources:
        base.append("p.id IN (" + " UNION ".join(sources) + ")")
        base_params += source_params
    elif not (has_filter and (inherited_where or not has_manual)):
        # A date range or exclusions alone mean "every photo" -- unless the
        # album's only other content is hand-picked photos. Inherited ones
        # still do, so adding a photo to a child never empties what it inherits.
        base.append("FALSE")
    base += inherited_where
    base_params += inherited_params

    where = ["p.media_kind <> 'video'"]  # albums hold images only
    where.append(
        "(p.id IN (SELECT photo_id FROM album_photos WHERE album_id = %s) OR ("
        + (" AND ".join(base) or "TRUE")
        + "))"
    )
    params: list = [album["id"], *base_params]
    where += own_where
    params += own_params

    sql = (
        "SELECT p.id FROM photos p WHERE "
        + " AND ".join(where)
        + " ORDER BY p.created_at DESC NULLS LAST, p.id"
    )
    return [r["id"] for r in conn.execute(sql, params).fetchall()]


def _check_parent(conn, album_id: str, parent_id: Optional[str]) -> None:
    """Refuse an unknown parent, or one that would make the chain a loop. Takes
    a transaction lock so two edits can't each add half of a loop."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PARENT_LOCK_KEY,))
    seen: set[str] = set()
    current = parent_id
    while current and current not in seen:
        if current == album_id:
            raise AlbumInvalid("An album can't inherit from itself, directly or through another album")
        seen.add(current)
        row = conn.execute("SELECT parent_id FROM albums WHERE id = %s", (current,)).fetchone()
        if not row:
            raise AlbumInvalid("The parent album doesn't exist")
        current = row["parent_id"]


def _row_to_album(conn, row: dict) -> dict:
    tag_ids, individual_ids = _id_sets(conn, row["id"])
    manual = conn.execute(
        "SELECT COUNT(*) AS n FROM album_photos WHERE album_id = %s", (row["id"],)
    ).fetchone()["n"]
    return {
        "id": row["id"],
        "name": row["name"],
        "parent_id": row["parent_id"],
        "date_from": row["date_from"],
        "date_to": row["date_to"],
        "tag_match": row["tag_match"],
        "individual_match": row["individual_match"],
        "rotation_minutes": row["rotation_minutes"],
        "transition": row["transition"],
        "is_default": row["is_default"],
        "is_internal": row["is_internal"],
        "tag_ids": tag_ids,
        "excluded_tag_ids": _excluded_tag_ids(conn, row["id"]),
        "individual_ids": individual_ids,
        "excluded_individual_ids": _excluded_individual_ids(conn, row["id"]),
        "manual_photo_count": manual,
        "photo_count": len(member_ids(conn, row)),
        "created_at": row["created_at"],
    }


def list_albums() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM albums ORDER BY lower(name)").fetchall()
        return [_row_to_album(conn, dict(r)) for r in rows]


def get_album(album_id: str) -> Optional[dict]:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM albums WHERE id = %s", (album_id,)).fetchone()
        return _row_to_album(conn, dict(row)) if row else None


def list_photo_ids(album_id: str) -> Optional[list[str]]:
    """Ids of the album's photos, computed now. None if no such album."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM albums WHERE id = %s", (album_id,)).fetchone()
        if not row:
            return None
        return member_ids(conn, dict(row))


def list_manual_photo_ids(album_id: str) -> Optional[list[str]]:
    """Ids of the photos added to this album by hand -- the only members
    that can be removed individually; the rest are there by rule. Ignores
    the date range (a hidden pick is still a pick). None if no such album."""
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM albums WHERE id = %s", (album_id,)).fetchone():
            return None
        rows = conn.execute(
            """
            SELECT ap.photo_id FROM album_photos ap
            JOIN photos p ON p.id = ap.photo_id
            WHERE ap.album_id = %s AND p.media_kind <> 'video'
            ORDER BY p.created_at DESC NULLS LAST, p.id
            """,
            (album_id,),
        ).fetchall()
        return [row["photo_id"] for row in rows]


def _validate(
    date_from, date_to, tag_match, individual_match,
    rotation_minutes=DEFAULT_ROTATION_MINUTES, transition=DEFAULT_TRANSITION,
) -> None:
    if transition not in TRANSITIONS:
        raise AlbumInvalid(f"transition must be one of: {', '.join(TRANSITIONS)}")
    if (
        isinstance(rotation_minutes, bool)
        or not isinstance(rotation_minutes, int)
        or not MIN_ROTATION_MINUTES <= rotation_minutes <= MAX_ROTATION_MINUTES
    ):
        raise AlbumInvalid(
            f"rotation_minutes must be a whole number from {MIN_ROTATION_MINUTES} to {MAX_ROTATION_MINUTES}"
        )
    if date_from and date_to and date_to < date_from:
        raise AlbumInvalid("date_to must not be before date_from")
    if tag_match not in MATCH_MODES or individual_match not in INDIVIDUAL_MATCH_MODES:
        raise AlbumInvalid("match mode must be 'any' or 'all' (individuals also 'always')")


def _check_disjoint(include, exclude, noun: str) -> None:
    if set(include or []) & set(exclude or []):
        raise AlbumInvalid(f"{noun} can't be both included and excluded")


def _replace_rules(conn, table: str, column: str, album_id: str, include: list[str], exclude: list[str]) -> None:
    """Rewrite one rule table (`album_tags` or `album_individuals`) for an album."""
    conn.execute(f"DELETE FROM {table} WHERE album_id = %s", (album_id,))
    for mode, ids in (("include", include), ("exclude", exclude)):
        for value in dict.fromkeys(ids):
            conn.execute(
                f"INSERT INTO {table} (album_id, {column}, mode) VALUES (%s, %s, %s)", (album_id, value, mode)
            )


def _replace_tags(conn, album_id: str, include: list[str], exclude: list[str]) -> None:
    _check_disjoint(include, exclude, "A tag")
    _replace_rules(conn, "album_tags", "tag_id", album_id, include, exclude)


def _replace_individuals(conn, album_id: str, include: list[str], exclude: list[str]) -> None:
    _check_disjoint(include, exclude, "An individual")
    _replace_rules(conn, "album_individuals", "individual_id", album_id, include, exclude)


def create_album(
    name: str,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    tag_match: str = "any",
    individual_match: str = "any",
    tag_ids: Optional[list[str]] = None,
    individual_ids: Optional[list[str]] = None,
    rotation_minutes: int = DEFAULT_ROTATION_MINUTES,
    transition: str = DEFAULT_TRANSITION,
    excluded_tag_ids: Optional[list[str]] = None,
    excluded_individual_ids: Optional[list[str]] = None,
    parent_id: Optional[str] = None,
) -> dict:
    """Raises psycopg.errors.UniqueViolation for a duplicate name (router -> 409)."""
    _validate(date_from, date_to, tag_match, individual_match, rotation_minutes, transition)
    album_id = str(uuid.uuid4())
    with get_connection() as conn:
        if parent_id:
            _check_parent(conn, album_id, parent_id)
        conn.execute(
            "INSERT INTO albums (id, name, date_from, date_to, tag_match, individual_match, "
            "rotation_minutes, transition, created_at, parent_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (album_id, name, date_from, date_to, tag_match, individual_match, rotation_minutes, transition,
             datetime.now(timezone.utc).isoformat(), parent_id or None),
        )
        _replace_tags(conn, album_id, tag_ids or [], excluded_tag_ids or [])
        _replace_individuals(conn, album_id, individual_ids or [], excluded_individual_ids or [])
        _ensure_default_token(conn, album_id)
        conn.commit()
    return get_album(album_id)


def update_album(album_id: str, **fields) -> Optional[dict]:
    """Partial update: only keys present in `fields` change; None clears a
    date. Returns None for an unknown album."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM albums WHERE id = %s", (album_id,)).fetchone()
        if not row:
            return None
        merged = {k: fields.get(k, row[k]) for k in
                  ("name", "date_from", "date_to", "tag_match", "individual_match", "rotation_minutes", "transition")}
        _validate(merged["date_from"], merged["date_to"], merged["tag_match"], merged["individual_match"],
                  merged["rotation_minutes"], merged["transition"])
        if "parent_id" in fields:
            parent_id = fields["parent_id"] or None
            if parent_id:
                _check_parent(conn, album_id, parent_id)
            conn.execute("UPDATE albums SET parent_id = %s WHERE id = %s", (parent_id, album_id))
        internal = bool(fields.get("is_internal", row["is_internal"]))
        if internal and fields.get("is_default"):
            raise AlbumInvalid("An internal album can't be the default album")
        if "is_internal" in fields:
            conn.execute(
                "UPDATE albums SET is_internal = %s, is_default = is_default AND NOT %s WHERE id = %s",
                (internal, internal, album_id),
            )
        if "is_default" in fields:
            # At most one default album (partial unique index): setting it
            # moves the flag here; false clears it.
            conn.execute("UPDATE albums SET is_default = FALSE WHERE is_default AND id <> %s", (album_id,))
            conn.execute("UPDATE albums SET is_default = %s WHERE id = %s", (bool(fields["is_default"]), album_id))
        conn.execute(
            "UPDATE albums SET name = %s, date_from = %s, date_to = %s, tag_match = %s, "
            "individual_match = %s, rotation_minutes = %s, transition = %s WHERE id = %s",
            (merged["name"], merged["date_from"], merged["date_to"], merged["tag_match"],
             merged["individual_match"], merged["rotation_minutes"], merged["transition"], album_id),
        )
        if "tag_ids" in fields or "excluded_tag_ids" in fields:
            include = fields["tag_ids"] if "tag_ids" in fields else _id_sets(conn, album_id)[0]
            exclude = (fields["excluded_tag_ids"] if "excluded_tag_ids" in fields
                       else _excluded_tag_ids(conn, album_id))
            _replace_tags(conn, album_id, include or [], exclude or [])
        if "individual_ids" in fields or "excluded_individual_ids" in fields:
            include = fields["individual_ids"] if "individual_ids" in fields else _id_sets(conn, album_id)[1]
            exclude = (fields["excluded_individual_ids"] if "excluded_individual_ids" in fields
                       else _excluded_individual_ids(conn, album_id))
            _replace_individuals(conn, album_id, include or [], exclude or [])
        conn.commit()
    return get_album(album_id)


def delete_album(album_id: str) -> bool:
    with get_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_PARENT_LOCK_KEY,))
        children = conn.execute(
            "SELECT name FROM albums WHERE parent_id = %s ORDER BY lower(name)", (album_id,)
        ).fetchall()
        if children:
            raise AlbumHasChildren(", ".join(row["name"] for row in children))
        for table in ("album_photos", "album_tags", "album_individuals", "album_tokens"):
            conn.execute(f"DELETE FROM {table} WHERE album_id = %s", (album_id,))
        cursor = conn.execute("DELETE FROM albums WHERE id = %s", (album_id,))
        conn.commit()
        return cursor.rowcount > 0


def add_photos(album_id: str, photo_ids: list[str]) -> Optional[dict]:
    """Manually add photos (idempotent; unknown photo ids and videos are skipped)."""
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM albums WHERE id = %s", (album_id,)).fetchone():
            return None
        conn.execute(
            "INSERT INTO album_photos (album_id, photo_id) "
            "SELECT %s, id FROM photos WHERE id = ANY(%s) AND media_kind <> 'video' ON CONFLICT DO NOTHING",
            (album_id, list(dict.fromkeys(photo_ids))),
        )
        conn.commit()
    return get_album(album_id)


def remove_photos(album_id: str, photo_ids: list[str]) -> Optional[dict]:
    """Remove *manual* picks. A photo that is in the album because of a tag,
    individual or date rule is unaffected (edit the rule instead)."""
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM albums WHERE id = %s", (album_id,)).fetchone():
            return None
        conn.execute(
            "DELETE FROM album_photos WHERE album_id = %s AND photo_id = ANY(%s)",
            (album_id, list(photo_ids)),
        )
        conn.commit()
    return get_album(album_id)


# --- remote-access tokens ------------------------------------------------------
#
# A token lets a remote display (the phone/tablet apps) fetch random images
# from one album via GET /api/remote/album/image, and nothing else: it never
# becomes an auth.Principal. Stored as given (not hashed) so an admin can see
# and edit it; it is only ever compared by equality on the primary key.


class TokenInvalid(ValueError):
    """Bad token text (mapped to 422 by the router)."""


class TokenProtected(Exception):
    """The album's default token can be renamed or regenerated, never deleted (mapped to 409)."""


class TokenExists(Exception):
    """That token string is already in use, on any album (mapped to 409)."""


def generate_token() -> str:
    return secrets.token_urlsafe(24)


def _check_token(token: str) -> str:
    token = (token or "").strip()
    if not MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH or not _TOKEN_RE.match(token):
        raise TokenInvalid(
            f"A token must be {MIN_TOKEN_LENGTH}-{MAX_TOKEN_LENGTH} characters: letters, digits, '-' and '_'"
        )
    return token


def _clean_label(label: Optional[str]) -> Optional[str]:
    label = (label or "").strip()
    return label[:100] or None


_TOKEN_COLUMNS = "token, label, created_at, last_used_at, is_default"


def _ensure_default_token(conn, album_id: str) -> None:
    """Give the album its default token if it has none. Idempotent (the partial
    unique index allows one default per album), which is also how albums that
    predate the default get theirs, on their first token listing."""
    conn.execute(
        "INSERT INTO album_tokens (token, album_id, label, created_at, is_default) "
        "VALUES (%s, %s, NULL, %s, TRUE) ON CONFLICT DO NOTHING",
        (generate_token(), album_id, datetime.now(timezone.utc).isoformat()),
    )


def list_tokens(album_id: str) -> Optional[list[dict]]:
    """The album's tokens, default first and then oldest first. None if no such album."""
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM albums WHERE id = %s", (album_id,)).fetchone():
            return None
        _ensure_default_token(conn, album_id)
        conn.commit()
        rows = conn.execute(
            f"SELECT {_TOKEN_COLUMNS} FROM album_tokens "
            "WHERE album_id = %s ORDER BY is_default DESC, created_at, token",
            (album_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def create_token(album_id: str, token: Optional[str] = None, label: Optional[str] = None) -> Optional[dict]:
    """Add a token (random unless one is given). None if no such album."""
    token = _check_token(token) if token else generate_token()
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM albums WHERE id = %s", (album_id,)).fetchone():
            return None
        cursor = conn.execute(
            "INSERT INTO album_tokens (token, album_id, label, created_at) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (token) DO NOTHING",
            (token, album_id, _clean_label(label), datetime.now(timezone.utc).isoformat()),
        )
        if cursor.rowcount == 0:
            raise TokenExists(token)
        conn.commit()
        row = conn.execute(f"SELECT {_TOKEN_COLUMNS} FROM album_tokens WHERE token = %s", (token,)).fetchone()
        return dict(row)


def update_token(album_id: str, current: str, **fields) -> Optional[dict]:
    """Partial update of the token `current` (new `token` text and/or `label`). None if
    the album has no such token. Changing the text of the default token is how it is
    rotated: it stays the default."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM album_tokens WHERE token = %s AND album_id = %s", (current, album_id)
        ).fetchone()
        if not row:
            return None
        new_token = _check_token(fields["token"]) if fields.get("token") is not None else current
        label = _clean_label(fields["label"]) if "label" in fields else row["label"]
        if new_token != current:
            clash = conn.execute("SELECT 1 FROM album_tokens WHERE token = %s", (new_token,)).fetchone()
            if clash:
                raise TokenExists(new_token)
        conn.execute(
            "UPDATE album_tokens SET token = %s, label = %s WHERE token = %s",
            (new_token, label, current),
        )
        conn.commit()
        updated = conn.execute(
            f"SELECT {_TOKEN_COLUMNS} FROM album_tokens WHERE token = %s", (new_token,)
        ).fetchone()
        return dict(updated)


def delete_token(album_id: str, token: str) -> bool:
    """False if the album has no such token. Raises TokenProtected for the default."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT is_default FROM album_tokens WHERE token = %s AND album_id = %s", (token, album_id)
        ).fetchone()
        if not row:
            return False
        if row["is_default"]:
            raise TokenProtected(token)
        conn.execute("DELETE FROM album_tokens WHERE token = %s AND album_id = %s", (token, album_id))
        conn.commit()
        return True


def album_for_token(token: str) -> Optional[dict]:
    """The album a token opens (and note the use), or None for an unknown
    token."""
    if not token or len(token) > MAX_TOKEN_LENGTH:
        return None
    with get_connection() as conn:
        row = conn.execute(
            "UPDATE album_tokens SET last_used_at = %s WHERE token = %s RETURNING album_id",
            (datetime.now(timezone.utc).isoformat(), token),
        ).fetchone()
        if not row:
            return None
        album = conn.execute("SELECT * FROM albums WHERE id = %s", (row["album_id"],)).fetchone()
        conn.commit()
        return dict(album) if album else None


def random_image_id(album: dict, exclude: Optional[str] = None) -> Optional[str]:
    """A random still-image photo from the album (videos and animated images
    are skipped), avoiding `exclude` unless it is the only choice."""
    with get_connection() as conn:
        ids = member_ids(conn, album)
        if not ids:
            return None
        rows = conn.execute(
            "SELECT id FROM photos WHERE id = ANY(%s) AND media_kind = 'image'", (ids,)
        ).fetchall()
    choices = [r["id"] for r in rows]
    if exclude and len(choices) > 1:
        choices = [c for c in choices if c != exclude]
    return secrets.choice(choices) if choices else None
