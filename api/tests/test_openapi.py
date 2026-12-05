import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import export_openapi


def test_committed_openapi_spec_is_current():
    assert export_openapi.SPEC_PATH.exists(), "run `make openapi`"
    assert export_openapi.SPEC_PATH.read_text() == export_openapi.render(), (
        "docs/openapi.json is stale; run `make openapi` and commit it"
    )


def test_slideshow_api_matches_its_frozen_contract():
    assert export_openapi.SLIDESHOW_SPEC_PATH.exists()
    assert export_openapi.SLIDESHOW_SPEC_PATH.read_text() == export_openapi.render_slideshow(), (
        export_openapi.SLIDESHOW_CHANGED
    )


def test_slideshow_api_is_only_in_its_own_spec():
    core = json.loads(export_openapi.render())["paths"]
    slideshow = json.loads(export_openapi.render_slideshow())["paths"]
    assert list(slideshow) == ["/api/remote/album/image"]
    assert not set(core) & set(slideshow)
