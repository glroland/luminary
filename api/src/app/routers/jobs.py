from fastapi import APIRouter

from .. import duplicates, jobs
from ..models import JobsStatus

router = APIRouter()


def _status() -> dict:
    # The duplicate search is the only background job the API still runs
    # (everything else is the worker's -- see worker.py).
    return {
        **jobs.snapshot(),
        "duplicates": duplicates.progress.snapshot(),
    }


@router.get("/jobs", response_model=JobsStatus)
def get_jobs() -> dict:
    return _status()


@router.post("/jobs/cancel", response_model=JobsStatus)
def cancel_job() -> dict:
    # Cooperative: the running job stops at its next checkpoint, and
    # `cancelling` stays true until it has (see jobs.py).
    jobs.request_cancel()
    return _status()
