import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import auth, backend_connection, jobs
from .config import get_cors_origins, get_photos_uri, redact_uri
from .database import close_pool, init_db, start_backfill
from .logging_config import configure_logging
from .tracing import configure_tracing
from . import trips as trips_module
from .routers import about, albums, auth as auth_router, backend, descriptions, duplicates, faces, health, homes, individuals, jobs as jobs_router, locations, pets, photos, rejections, remote, sync, tags, trips

configure_logging()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Luminary API; photos backend: %s", redact_uri(get_photos_uri()))
    # Schema only (fast, idempotent DDL) -- row-level backfills run on a
    # background thread instead, so a large library can't hold startup past
    # the liveness probe. See database.backfill_data().
    # Refuses to start with auth on and no usable password/secret (auth.py).
    auth.validate_config()
    init_db()
    start_backfill()
    # Connects to the photos backend (and keeps SMB alive) on a background
    # thread -- see backend_connection.py.
    backend_connection.start()
    # Connects on a background thread, and only logs if MLflow can't be
    # reached -- tracing never holds up or fails startup. See tracing.py.
    configure_tracing()
    yield
    backend_connection.stop()
    close_pool()
    logger.info("Shutting down Luminary API")


# auth.enforce_policy runs before every route handler and refuses any route
# not listed in auth.ROUTE_POLICY (docs/security.md).
app = FastAPI(title="Luminary API", version="1.0.0", lifespan=lifespan, dependencies=[Depends(auth.enforce_policy)])

_cors_origins = get_cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # Never credentialed with a wildcard origin: the session cookie must not
    # be usable from an arbitrary site (docs/security.md).
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(jobs.JobBusy)
async def job_busy(request: Request, exc: jobs.JobBusy) -> JSONResponse:
    # Only one background job (sync / face matching / descriptions /
    # locations / pets / trips) runs at a time, whoever asks -- see jobs.py.
    return JSONResponse(
        status_code=409,
        content={"detail": f"Another job is already running ({exc.active}). Wait for it to finish or cancel it."},
    )


@app.exception_handler(trips_module.TripNotFound)
async def trip_not_found(request: Request, exc: trips_module.TripNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Trip or home not found"})


@app.exception_handler(trips_module.TripInvalid)
async def trip_invalid(request: Request, exc: trips_module.TripInvalid) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def log_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


app.include_router(health.router, prefix="/api")
app.include_router(auth_router.router, prefix="/api")
app.include_router(about.router, prefix="/api")
app.include_router(backend.router, prefix="/api")
app.include_router(photos.router, prefix="/api")
app.include_router(sync.router, prefix="/api")
app.include_router(jobs_router.router, prefix="/api")
app.include_router(individuals.router, prefix="/api")
app.include_router(faces.router, prefix="/api")
app.include_router(rejections.router, prefix="/api")
app.include_router(descriptions.router, prefix="/api")
app.include_router(locations.router, prefix="/api")
app.include_router(pets.router, prefix="/api")
app.include_router(duplicates.router, prefix="/api")
app.include_router(tags.router, prefix="/api")
app.include_router(albums.router, prefix="/api")
app.include_router(remote.router, prefix="/api")
app.include_router(trips.router, prefix="/api")
app.include_router(homes.router, prefix="/api")
