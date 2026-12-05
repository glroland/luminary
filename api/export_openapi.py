"""Write the API's OpenAPI documents (or --check them).

There are two, both generated from the FastAPI app itself, and no path is in
both:

* docs/openapi.json -- the core API. Regenerate freely (`make openapi`).
* docs/slideshow-openapi.json -- the API remote slideshow clients depend on
  (everything under /api/remote/). It is a **frozen contract**: those clients
  are hard or impossible to update. `make openapi` never writes it; it fails
  if the app no longer matches it. The fix for that failure is to undo the
  change to the app. Only a deliberate, explicitly approved contract change
  rewrites it (`make openapi-slideshow`).

`make openapi-check` (and api/tests/test_openapi.py) fail if either differs.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

DOCS = Path(__file__).resolve().parent.parent / "docs"
SPEC_PATH = DOCS / "openapi.json"
SLIDESHOW_SPEC_PATH = DOCS / "slideshow-openapi.json"
SLIDESHOW_PREFIX = "/api/remote/"
# Its own version, so that bumping the app's doesn't touch the frozen file.
SLIDESHOW_VERSION = "1.0.0"

SLIDESHOW_CHANGED = (
    f"The slideshow API no longer matches {SLIDESHOW_SPEC_PATH}. That file is a frozen "
    "contract with clients that are hard to update: undo the change to the API. Only if "
    "the contract change is deliberate and approved, run `make openapi-slideshow`."
)


def _referenced_schemas(node, schemas: dict, found: set) -> set:
    """Names of the component schemas `node` refers to, directly or not."""
    if isinstance(node, dict):
        ref = node.get("$ref", "")
        name = ref.removeprefix("#/components/schemas/")
        if name != ref and name not in found:
            found.add(name)
            _referenced_schemas(schemas[name], schemas, found)
        for value in node.values():
            _referenced_schemas(value, schemas, found)
    elif isinstance(node, list):
        for value in node:
            _referenced_schemas(value, schemas, found)
    return found


def _document(full: dict, paths: dict, info: dict) -> dict:
    schemas = full.get("components", {}).get("schemas", {})
    used = _referenced_schemas(paths, schemas, set())
    return {
        "openapi": full["openapi"],
        "info": info,
        "paths": paths,
        "components": {"schemas": {name: schemas[name] for name in used}},
    }


def _dump(document: dict) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _split() -> tuple[dict, dict, dict]:
    from app.main import app

    full = app.openapi()
    core = {p: v for p, v in full["paths"].items() if not p.startswith(SLIDESHOW_PREFIX)}
    slideshow = {p: v for p, v in full["paths"].items() if p.startswith(SLIDESHOW_PREFIX)}
    return full, core, slideshow


def render() -> str:
    full, core, _ = _split()
    return _dump(_document(full, core, full["info"]))


def render_slideshow() -> str:
    full, _, slideshow = _split()
    info = {"title": "Luminary Slideshow API", "version": SLIDESHOW_VERSION}
    document = _document(full, slideshow, info)
    # The routes check the header themselves, so FastAPI doesn't know about it.
    document["components"]["securitySchemes"] = {"AlbumToken": {"type": "http", "scheme": "bearer"}}
    document["security"] = [{"AlbumToken": []}]
    return _dump(document)


def _matches(path: Path, spec: str) -> bool:
    return path.exists() and path.read_text() == spec


def main() -> int:
    if "--slideshow" in sys.argv:
        SLIDESHOW_SPEC_PATH.write_text(render_slideshow())
        print(f"Wrote {SLIDESHOW_SPEC_PATH} (frozen contract: review the diff)")
        return 0
    status = 0
    if "--check" in sys.argv:
        if not _matches(SPEC_PATH, render()):
            print(f"{SPEC_PATH} is out of date; run `make openapi`.", file=sys.stderr)
            status = 1
    else:
        SPEC_PATH.write_text(render())
        print(f"Wrote {SPEC_PATH}")
    if not _matches(SLIDESHOW_SPEC_PATH, render_slideshow()):
        print(SLIDESHOW_CHANGED, file=sys.stderr)
        status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
