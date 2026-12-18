"""Runtime configuration read from environment variables.

Values are read lazily (per call) rather than cached at import time so tests
can override them per-case with monkeypatched environment variables.
"""

import os
import re
from typing import Optional


def get_photos_uri() -> str:
    """Where original/thumbnail files live, as an fsspec URI.

    Accepts anything fsspec understands: a bare local path (default),
    ``file:///...``, ``s3://bucket/prefix``, ``smb://server/share/path``,
    ``https://host/path`` (read-only), etc.
    """
    return os.environ.get("LUMINARY_PHOTOS_URI", "/data/photos")


def get_photos_username() -> Optional[str]:
    """Credentials for LUMINARY_PHOTOS_URI, kept separate from the URI
    itself (never e.g. ``smb://user:pass@host/...``) so the URI stays safe
    to log, default in a Makefile, or commit, while the secret only ever
    lives in the environment."""
    return os.environ.get("LUMINARY_PHOTOS_USERNAME") or None


def get_photos_password() -> Optional[str]:
    return os.environ.get("LUMINARY_PHOTOS_PASSWORD") or None


def get_photos_keepalive_seconds() -> float:
    """How often the SMB session to the photos backend is `stat`ed to keep
    it from idling out (and to notice it dropped). 0 disables the check; a
    failed initial connection is still retried."""
    try:
        return max(0.0, float(os.environ.get("LUMINARY_PHOTOS_KEEPALIVE_SECONDS", "60")))
    except ValueError:
        return 60.0


def get_database_host() -> str:
    """Postgres host holding photo metadata + thumbnails. Unlike
    LUMINARY_PHOTOS_URI, this is always Postgres, always remote to this
    app's own deployment -- the database is provisioned and maintained
    separately (see db/ and the `make db`/`make db-recreate` targets), not
    stood up by the Helm chart/ArgoCD app alongside the API."""
    return os.environ.get("LUMINARY_DATABASE_HOST", "localhost")


def get_database_port() -> int:
    return int(os.environ.get("LUMINARY_DATABASE_PORT", "5432"))


def get_database_pool_min() -> int:
    """Connections the API keeps open to Postgres (database.py's pool)."""
    return max(0, int(os.environ.get("LUMINARY_DATABASE_POOL_MIN", "2")))


def get_database_pool_max() -> int:
    """Most connections the API opens at once. Request threads (up to 40 in
    Starlette's pool) and a running job's workers share these; one that finds
    none free waits up to the timeout, so keep this below the server's
    max_connections."""
    return max(1, int(os.environ.get("LUMINARY_DATABASE_POOL_MAX", "32")))


def get_database_pool_timeout() -> float:
    """Seconds a request waits for a free pooled connection before failing."""
    return float(os.environ.get("LUMINARY_DATABASE_POOL_TIMEOUT", "30"))


def get_database_name() -> str:
    return os.environ.get("LUMINARY_DATABASE_NAME", "luminary")


def get_database_user() -> str:
    return os.environ.get("LUMINARY_DATABASE_USER", "luminary")


def get_database_password() -> Optional[str]:
    """No default -- unlike the photos backend's credentials, which may
    legitimately be absent (a local path/NFS mount needs none), a Postgres
    connection always authenticates with something; leaving this unset
    is a misconfiguration, not a valid "no auth needed" state."""
    return os.environ.get("LUMINARY_DATABASE_PASSWORD") or None


def get_version() -> Optional[str]:
    """The Jenkins build number (``$BUILD_NUMBER``) the container image was
    built from, baked in via ``ARG``/``ENV LUMINARY_VERSION`` in
    ``api/Containerfile``. ``None`` when not set -- i.e. running from
    source (``make run-api``), which the About dialog calls development mode."""
    return os.environ.get("LUMINARY_VERSION", "").strip() or None


def get_cors_origins() -> list[str]:
    raw = os.environ.get("LUMINARY_CORS_ORIGINS", "*")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def get_log_level() -> str:
    return os.environ.get("LUMINARY_LOG_LEVEL", "INFO").upper()


def get_worker_progress_seconds() -> float:
    """How often the worker (worker.py) logs a progress line for the step it
    is running, in seconds; 0 turns the periodic lines off (start and result
    lines are always logged). Default 30."""
    raw = os.environ.get("LUMINARY_WORKER_PROGRESS_SECONDS", "30")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 30.0


def redact_uri(uri: str) -> str:
    """Strip embedded credentials (e.g. ``smb://user:pass@host/...``) from a
    URI so it's safe to put in logs."""
    return re.sub(r"//[^/@\s]+@", "//***@", uri)


def get_max_concurrency() -> int:
    """How many files/photos sync.py's indexing pipeline and recognition.py's
    "Refresh Faces" fan out across at once (each module's own
    ThreadPoolExecutor max_workers + asyncio.Semaphore bound -- see their
    own MAX_CONCURRENCY). Read once at import time by both modules (that
    constant is set from this at module load, not re-read per sync/refresh
    run) -- unlike the lazily-read settings elsewhere in this file, there's
    no need to change this mid-process, and the executor's pool size can
    only be chosen once anyway. `8` was the original hardcoded value for
    both and remains the default so unset reproduces that; a deployment
    with less CPU to spare for background work (e.g. a local `make run-api`
    sharing the machine with everything else you're doing) can lower it
    without touching code -- see the Makefile's LUMINARY_MAX_CONCURRENCY
    and the Helm chart's api.env.maxConcurrency."""
    return int(os.environ.get("LUMINARY_MAX_CONCURRENCY", "8"))


# --- Photo chat: path 1, any OpenAI-compatible multimodal endpoint --------


def get_openai_api_key() -> Optional[str]:
    return os.environ.get("LUMINARY_OPENAI_API_KEY") or None


def get_openai_base_url() -> Optional[str]:
    """Base URL of an OpenAI-*compatible* endpoint (vLLM, Ollama, LM Studio,
    a self-hosted gateway, etc). Deliberately has no default -- the openai
    SDK defaults to api.openai.com if this is left unset, which is only
    correct if that's genuinely the intended backend; never assume it."""
    return os.environ.get("LUMINARY_OPENAI_BASE_URL") or None


def get_openai_model() -> Optional[str]:
    """No sensible default -- a self-hosted OpenAI-compatible server's model
    name is whatever that deployment calls it, so this must be set
    explicitly rather than guessed."""
    return os.environ.get("LUMINARY_OPENAI_MODEL") or None


def get_openai_streaming() -> bool:
    """Whether the openai chat backend streams its reply back to the client
    token-by-token instead of returning it all at once. Off by default --
    opt in explicitly."""
    return os.environ.get("LUMINARY_OPENAI_STREAMING", "false").strip().lower() in ("1", "true", "yes", "on")


def get_mlflow_tracking_uri() -> Optional[str]:
    """The MLflow tracking server tracing.py sends traces to; unset (the
    default) means no tracing. MLFLOW_TRACKING_URI is mlflow's own
    variable, not a LUMINARY_ one, on purpose: mlflow reads it -- and
    MLFLOW_TRACKING_AUTH, MLFLOW_WORKSPACE, MLFLOW_TRACKING_TOKEN etc. --
    straight from the environment itself."""
    return os.environ.get("MLFLOW_TRACKING_URI") or None


def get_mlflow_experiment_name() -> str:
    """The MLflow experiment traces are filed under (MLFLOW_EXPERIMENT_NAME,
    also mlflow's own variable)."""
    return os.environ.get("MLFLOW_EXPERIMENT_NAME") or "luminary"


def get_chat_tools() -> bool:
    """Whether chat offers the model its tools (photo search, and locating
    an object in the open photo -- see chat.py). On by default -- turn it
    off if the OpenAI-compatible server rejects requests that carry
    `tools`; chat is then plain question answering, with no search."""
    return os.environ.get("LUMINARY_CHAT_TOOLS", "true").strip().lower() not in ("0", "false", "no", "off")


def get_openai_verify_ssl() -> bool:
    """Whether the openai client validates the endpoint's TLS certificate.
    On by default -- only turn it off for a trusted, self-hosted endpoint
    with a self-signed/internal-CA cert (e.g. an in-cluster service URL)."""
    return os.environ.get("LUMINARY_OPENAI_VERIFY_SSL", "true").strip().lower() not in ("0", "false", "no", "off")


# --- Photo chat: path 2, local Florence-2 vision-language model -----------


def get_florence_model() -> str:
    return os.environ.get("LUMINARY_FLORENCE_MODEL", "microsoft/Florence-2-base")


def get_florence_device() -> str:
    return os.environ.get("LUMINARY_FLORENCE_DEVICE", "cpu")


# --- Reverse geocoding (photos.location_name, geocode.py) -----------------


def get_geocode_base_url() -> str:
    """Nominatim-compatible reverse-geocoding endpoint. Defaults to the
    public OpenStreetMap instance -- free, no API key, the same service
    PhotoMap.jsx already depends on (for map tiles) elsewhere in this app.
    Point this at a self-hosted Nominatim instance instead to avoid that
    public instance's 1-request/second usage-policy cap (see geocode.py's
    module docstring) on a large/GPS-heavy library."""
    return os.environ.get("LUMINARY_GEOCODE_BASE_URL", "https://nominatim.openstreetmap.org/reverse")


def get_geocode_user_agent() -> str:
    """Nominatim's usage policy requires a descriptive User-Agent
    identifying the calling application -- see
    https://operations.osmfoundation.org/policies/nominatim/. Override this
    (e.g. to add a contact URL/email) if the public instance ever
    rejects/rate-limits the default."""
    return os.environ.get("LUMINARY_GEOCODE_USER_AGENT", "luminary-photo-browser/1.0")


def get_geocode_zoom() -> int:
    """Nominatim's `zoom` parameter picks which OSM feature *layer* reverse
    geocoding resolves to -- low values resolve to broad administrative
    areas (city/county/state), high values (up to 18) resolve to individual
    buildings/named businesses. There's no single right value across very
    different photo subjects (a building interior vs. a large state park)
    -- like LUMINARY_FACE_MATCH_THRESHOLD below, this is a starting point
    to tune against your own library's real photos, not a
    verified-correct number. Defaults to 18 (the maximum, building-level)
    rather than a coarser value specifically so a named business mapped in
    OSM (e.g. a Target -- see geocode.py's `_PLACE_KEYS`) has a chance to
    resolve over just its containing street/neighborhood; lower this if
    that ends up producing overly narrow results for a library that's
    mostly outdoor/park photos instead."""
    return int(os.environ.get("LUMINARY_GEOCODE_ZOOM", "18"))


# --- Description embeddings for similarity search (embeddings.py) -------


def get_embedding_model() -> str:
    """Hugging Face model id for photo_embeddings.embedding -- a local
    sentence-embedding model run in-process via sentence-transformers
    (embeddings.py), deliberately *not* a call to an OpenAI-*compatible*
    embeddings endpoint -- LUMINARY_OPENAI_BASE_URL may point at a
    self-hosted chat gateway with no embeddings endpoint at all, or one
    whose embeddings endpoint produces a different, incompatible vector
    space than whatever already generated the embeddings stored in this
    database. Defaults to BAAI/bge-large-en-v1.5 -- see embeddings.py's
    module docstring for why that model, and why its weights must already
    be present in this container's Hugging Face cache (api/Containerfile)
    rather than fetched at first use."""
    return os.environ.get("LUMINARY_EMBEDDING_MODEL", "BAAI/bge-large-en-v1.5")


def get_embedding_device() -> str:
    """Mirrors get_florence_device() above -- "cpu" by default, "cuda"/
    "cuda:0" etc. if a GPU is available to the pod."""
    return os.environ.get("LUMINARY_EMBEDDING_DEVICE", "cpu")


# --- Semantic search reranking (rerank.py) -----------------------------


def get_reranker_model() -> str:
    """Hugging Face id of the cross-encoder rerank.py uses to re-score the
    semantic search's top candidates. Set to an empty string to disable the
    rerank stage. Like the embedding model, its weights must be in the
    container's Hugging Face cache (api/Containerfile) -- a mismatch fails
    soft (search keeps the embedding order)."""
    return os.environ.get("LUMINARY_RERANKER_MODEL", "BAAI/bge-reranker-base")


def get_reranker_device() -> str:
    return os.environ.get("LUMINARY_RERANKER_DEVICE", "cpu")


def get_rerank_candidates() -> int:
    """How many of the embedding search's best photos are re-scored. More
    candidates raises recall and latency (one cross-encoder pass each)."""
    return int(os.environ.get("LUMINARY_RERANK_CANDIDATES", "100"))


# --- Automatic face detection (sync.py's indexing pipeline, face_detection.py) ---


def get_face_detection_threshold() -> float:
    """Confidence threshold facenet-pytorch's MTCNN must clear to report a
    detected face, applied uniformly across its 3-stage cascade (P-Net/
    R-Net/O-Net) -- see face_detection.py's module docstring for why a
    single value instead of per-stage tuning is good enough here. Lower
    catches more faces (partial/angled/small, or in a crowded photo) at the
    cost of more false positives; like LUMINARY_FACE_MATCH_THRESHOLD below,
    there's no single verified-correct value across different libraries'
    real photos. MTCNN's own published default for its final stage is 0.7;
    this started lower (0.5, when detection first switched from Florence-2's
    <OD> to MTCNN, to fix real faces going undetected) but that turned out
    too permissive in practice -- too many non-face detections -- raised to
    0.65, then 0.8, then 0.72, then 0.77, then 0.68, then 0.72, then back
    up to 0.8 as the current starting point. Tune this against your own
    library in either direction rather than assuming either number is
    right for it."""
    return float(os.environ.get("LUMINARY_FACE_DETECTION_THRESHOLD", "0.8"))


def get_face_min_size() -> int:
    """Minimum face size, in pixels, measured against MTCNN's own
    internally-resized copy of the image (not the original photo's
    resolution), for MTCNN to report a detection -- passed straight through
    as its own min_face_size constructor kwarg. Mirrors
    get_face_detection_threshold() above -- lower catches more faces
    (small/distant subjects, group photos) at the cost of more false
    positives and slower detection (MTCNN's image pyramid has to scan more
    scales). facenet-pytorch's own MTCNN default is 20; confirmed too
    permissive in practice (spurious small-box detections), raised to 100
    then to 150 as the current starting point -- same "default was too
    permissive, moved it, keep tuning from here" shape as
    get_face_detection_threshold()'s own
    0.5->0.65->0.8->0.72->0.77->0.68->0.72->0.8 move above. No
    single verified-correct value across different libraries' real
    photos -- tune against yours."""
    return int(os.environ.get("LUMINARY_FACE_MIN_SIZE", "150"))


# --- Pet detection (sync.py's indexing pipeline, pet_detection.py) ---------


def get_pet_detection_enabled() -> bool:
    """Whether sync.py also looks for cats and dogs (pet_detection.py).
    On by default; `LUMINARY_PET_DETECTION=0` (or `false`/`no`/`off`) skips
    the extra detector pass entirely -- it costs a second model load and a
    second inference per photo, and a library with no pets has no use for
    it. Human face detection never depends on this."""
    return os.environ.get("LUMINARY_PET_DETECTION", "1").strip().lower() not in ("0", "false", "no", "off", "")


def get_pet_detection_threshold() -> float:
    """Minimum torchvision detector score for a cat/dog box to be reported
    (it's the `box_score_thresh` of the COCO detector, a per-box
    probability, not comparable with MTCNN's `get_face_detection_threshold`
    above). Like that one, there's no verified-correct value across
    different libraries: lower finds more partly-hidden/far-away animals at
    the cost of false positives (a fur coat, a plush toy). Starting point,
    not a tuned number -- adjust against your own photos."""
    return float(os.environ.get("LUMINARY_PET_DETECTION_THRESHOLD", "0.6"))


# --- Automatic pet recognition (pet_embedding.py, recognition.py) --------


def get_pet_embedding_model() -> str:
    """Hugging Face id of the image-embedding model that tells one
    individual pet from another (pet_embedding.py). DINOv2 is
    self-supervised and strong at instance-level retrieval -- which tabby
    this is, not just that it is a cat -- unlike a face model (human
    identities only) or CLIP (semantic: "a cat", not "Luna"). The small
    variant is ~90 MB; a larger DINOv2 id works too but is slower. Must be
    in the container's Hugging Face cache (api/Containerfile) when
    LUMINARY_USE_MODEL_CACHE is on."""
    return os.environ.get("LUMINARY_PET_EMBEDDING_MODEL", "facebook/dinov2-small")


def get_pet_match_threshold() -> float:
    """Pet counterpart of LUMINARY_FACE_MATCH_THRESHOLD: the minimum
    cosine similarity between a pet box's embedding and an individual's
    reference embedding for recognition.py to auto-tag it. A *different
    scale* from the face threshold -- DINOv2 embeddings of two photos of the
    same animal and of two different animals of one species overlap far
    more than face embeddings do, so a pet threshold needs to be higher.
    DINOv2 cosine similarities run high: in a smoke test two clearly
    different synthetic images already scored 0.79 against each other, so
    this starts deliberately strict (0.8) -- a threshold that is too loose
    writes *wrong* tags, one that is too strict only matches nothing, and
    the log then names the closest unmatched candidate's actual score.
    Lower it from that number against your own pets; it is not a verified
    value."""
    return float(os.environ.get("LUMINARY_PET_MATCH_THRESHOLD", "0.8"))


def get_pet_reject_threshold() -> float:
    """Pet counterpart of LUMINARY_FACE_REJECT_THRESHOLD: cosine similarity
    to a pet box a user previously unmatched at or above which
    recognition.py refuses to auto-tag the candidate as that individual
    again. Higher than the face one for the same reason the match threshold
    is; same caveat, no verified-correct value."""
    return float(os.environ.get("LUMINARY_PET_REJECT_THRESHOLD", "0.92"))


# --- Automatic face recognition ("Refresh Faces", recognition.py) --------


def get_face_match_threshold() -> float:
    """Minimum cosine similarity between a candidate face's embedding and
    an individual's reference embedding (recognition.py's
    _reference_embeddings(), built from their manually tagged faces only)
    for recognition.py to auto-tag a match. facenet-pytorch's
    InceptionResnetV1 L2-normalizes its output (confirmed empirically,
    not just assumed -- see recognition.py's module docstring), so cosine
    similarity is a valid metric for it, but there's no reliable published
    "same person" cutoff for this exact model/weights combination the way
    there is for e.g. the original FaceNet L2-distance threshold -- 0.6
    turned out too strict in practice (real matches scored below it and
    were silently skipped). 0.4 is a looser starting point, not a
    verified-correct one either -- if a refresh run matches nothing,
    check its log line naming the closest unmatched candidate's actual
    score (or set LUMINARY_LOG_LEVEL=DEBUG for every candidate's score)
    and tune this against those real numbers rather than guessing again."""
    return float(os.environ.get("LUMINARY_FACE_MATCH_THRESHOLD", "0.4"))


def get_face_reject_threshold() -> float:
    """Cosine similarity between a candidate face and a face a user
    previously rejected for an individual (face_rejections) at or above
    which recognition.py refuses to auto-tag the candidate as that
    individual. Like LUMINARY_FACE_MATCH_THRESHOLD there's no verified-
    correct value; 0.7 is a starting point -- recognition.py logs each veto
    and records the score on the rejection row (last_vetoed_score)."""
    return float(os.environ.get("LUMINARY_FACE_REJECT_THRESHOLD", "0.7"))


def get_duplicate_max_distance() -> int:
    """Largest Hamming distance (of 64 bits) between two photos' perceptual
    hashes (perceptual.dhash) for storage.find_similar_photos to treat them
    as candidate duplicates. The same picture resized/re-encoded usually
    lands at 0-4 and unrelated photos around 32, but 6 is a starting point,
    not a value verified against any real library -- tune it from the
    distance histogram the duplicate search logs at INFO. Clamped to 0-15
    (the banded candidate search needs distance + 1 bands)."""
    return max(0, min(15, int(os.environ.get("LUMINARY_DUPLICATE_MAX_DISTANCE", "6"))))


def get_duplicate_min_correlation() -> float:
    """Minimum normalised cross-correlation between two candidate
    duplicates' stored thumbnails (perceptual.correlation) to confirm a
    perceptual-hash match. Like LUMINARY_DUPLICATE_MAX_DISTANCE, a starting
    point rather than a verified value."""
    return float(os.environ.get("LUMINARY_DUPLICATE_MIN_CORRELATION", "0.95"))


def _env_number(name: str, default: float, cast=float):
    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return cast(default)


def get_trip_home_radius_km() -> float:
    """How far from a home location a photo can be and still count as "at
    home" for trip detection (trip_detection.py). No verified-correct value
    across very different people's lives -- tune against your own library."""
    return _env_number("LUMINARY_TRIP_HOME_RADIUS_KM", 50.0)


def get_trip_gap_days() -> int:
    """A run of away photos is split into separate trips by a gap of more
    than this many days with no away photos between them."""
    return _env_number("LUMINARY_TRIP_GAP_DAYS", 2, int)


def get_trip_min_photos() -> int:
    """Fewest located, dated photos a candidate needs to be a trip/outing."""
    return _env_number("LUMINARY_TRIP_MIN_PHOTOS", 10, int)


def get_trip_min_hours() -> float:
    """Shortest span (first to last photo) a candidate needs."""
    return _env_number("LUMINARY_TRIP_MIN_HOURS", 4.0)


def get_trip_home_min_days() -> int:
    """Distinct days a place needs in one calendar year to be detected as
    home automatically."""
    return _env_number("LUMINARY_TRIP_HOME_MIN_DAYS", 30, int)


def get_trip_stop_radius_km() -> float:
    """Photos this close together become one stop on a trip's map."""
    return _env_number("LUMINARY_TRIP_STOP_RADIUS_KM", 2.0)


# --- Video support (video.py, sync.py) -------------------------------------


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off", "")


def get_index_videos() -> bool:
    """Whether sync.py indexes movie files (see docs/video-support.md). On
    by default; `LUMINARY_INDEX_VIDEOS=0` makes sync see only images."""
    return _flag("LUMINARY_INDEX_VIDEOS", "1")


def get_index_live_photo_videos() -> bool:
    """Whether the `.mov` half of an iPhone Live Photo is indexed as a video
    of its own. Off by default: it would show up as a second tile next to
    its still (same stem, same directory)."""
    return _flag("LUMINARY_INDEX_LIVE_PHOTO_VIDEOS", "0")


def get_video_max_probe_bytes() -> int:
    """Largest video sync will copy to a local temp file to probe and take a
    poster frame from (ffmpeg needs a seekable file, and a non-local backend
    has to be copied first). A bigger file is still indexed, with metadata
    only. Default 2 GiB; a local-path backend is never copied, so it is
    never subject to this."""
    return int(os.environ.get("LUMINARY_VIDEO_MAX_PROBE_BYTES", str(2 * 1024**3)))


def get_video_concurrency() -> int:
    """How many videos sync probes at once -- each may be a multi-GB temp
    copy, so far fewer than get_max_concurrency()'s image workers."""
    return max(1, int(os.environ.get("LUMINARY_VIDEO_CONCURRENCY", "2")))


# --- Authentication / authorization (see auth.py, docs/security.md) --------


def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on", "enabled")


AUTH_MODES = ("off", "password", "oidc")


def get_auth_mode() -> str:
    """How callers sign in: `off` (every request is an admin -- the local
    default), `password` (the shared passwords) or `oidc` (Keycloak SSO;
    the passwords are ignored). When LUMINARY_AUTH_MODE is unset it follows
    the older LUMINARY_AUTH_ENABLED flag (on = password). An unknown value
    raises rather than silently running with the wrong protection."""
    value = os.environ.get("LUMINARY_AUTH_MODE", "").strip().lower()
    if not value:
        return "password" if _env_flag("LUMINARY_AUTH_ENABLED", False) else "off"
    if value not in AUTH_MODES:
        raise RuntimeError(f"LUMINARY_AUTH_MODE must be one of {', '.join(AUTH_MODES)} (got {value!r})")
    return value


def get_auth_enabled() -> bool:
    """Whether the API enforces roles at all. Off (the default) means every
    request is treated as an admin -- local development. The Helm chart
    turns it on."""
    return get_auth_mode() != "off"


# --- OIDC (Keycloak) sign-in, used when LUMINARY_AUTH_MODE=oidc -----------


def get_oidc_issuer() -> Optional[str]:
    """The realm URL, e.g. https://evolved.home.glroland.com/sso/realms/home.
    Its /.well-known/openid-configuration is discovered from it."""
    value = os.environ.get("LUMINARY_OIDC_ISSUER", "").strip().rstrip("/")
    return value or None


def get_oidc_client_id() -> Optional[str]:
    return os.environ.get("LUMINARY_OIDC_CLIENT_ID", "").strip() or None


def get_oidc_client_secret() -> Optional[str]:
    return os.environ.get("LUMINARY_OIDC_CLIENT_SECRET") or None


def get_oidc_scopes() -> str:
    return os.environ.get("LUMINARY_OIDC_SCOPES", "").strip() or "openid profile"


def get_oidc_groups_claim() -> str:
    """The ID-token claim holding the user's groups (Keycloak's
    group-membership mapper; its default values are full paths, "/name")."""
    return os.environ.get("LUMINARY_OIDC_GROUPS_CLAIM", "").strip() or "groups"


def get_oidc_group(role: str) -> str:
    """The group that grants `role` ("admin" | "editor" | "guest"), compared
    exactly against the claim's values."""
    defaults = {"admin": "/luminary-admins", "editor": "/luminary-editors", "guest": "/luminary-guests"}
    return os.environ.get(f"LUMINARY_OIDC_{role.upper()}_GROUP", "").strip() or defaults[role]


def get_guest_mode_enabled() -> bool:
    """With auth on: whether a visitor with no session is an anonymous,
    read-only guest (on) or must sign in first (off)."""
    return _env_flag("LUMINARY_GUEST_MODE_ENABLED", False)


def get_guest_hosts() -> frozenset[str]:
    """Hostnames (comma separated, no port) on which guest mode applies. Empty
    = every hostname. Lets one deployment allow guests on internal names only."""
    raw = os.environ.get("LUMINARY_GUEST_HOSTS", "")
    return frozenset(host.strip().lower().rstrip(".") for host in raw.split(",") if host.strip())


def get_admin_password() -> Optional[str]:
    return os.environ.get("LUMINARY_ADMIN_PASSWORD") or None


def get_guest_password() -> Optional[str]:
    """Optional. A password that signs in as a guest."""
    return os.environ.get("LUMINARY_GUEST_PASSWORD") or None


def get_editor_password() -> Optional[str]:
    """Optional. A password that signs in as an editor (may correct face
    tagging, nothing else that changes data)."""
    return os.environ.get("LUMINARY_EDITOR_PASSWORD") or None


def get_session_secret() -> Optional[str]:
    return os.environ.get("LUMINARY_SESSION_SECRET") or None


def get_session_ttl_hours() -> float:
    try:
        return max(0.01, float(os.environ.get("LUMINARY_SESSION_TTL_HOURS", "12")))
    except ValueError:
        return 12.0


def get_session_cookie_secure() -> str:
    """'true', 'false' or 'auto' (Secure when the request came in over HTTPS)."""
    value = os.environ.get("LUMINARY_SESSION_COOKIE_SECURE", "auto").strip().lower()
    return value if value in ("true", "false", "auto") else "auto"


def get_public_url() -> Optional[str]:
    """The URL users reach the app at, e.g. https://evolved.home.glroland.com/luminary
    -- used to build the OIDC redirect URI, which must match what is
    registered in Keycloak exactly. Unset = derived from the request's
    X-Forwarded-Host/-Proto/-Prefix headers, which every proxy hop between
    the browser and the API has to pass through unchanged."""
    return os.environ.get("LUMINARY_PUBLIC_URL", "").strip().rstrip("/") or None
