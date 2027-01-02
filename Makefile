CONTAINER_ENGINE ?= podman
IMAGE_REGISTRY   ?= registry.home.glroland.com/luminary
API_IMAGE        ?= $(IMAGE_REGISTRY)/luminary-api
WEB_IMAGE        ?= $(IMAGE_REGISTRY)/luminary-web
WORKER_IMAGE     ?= $(IMAGE_REGISTRY)/luminary-worker
TAG              ?= latest

# All local, gitignored run/build artifacts (venv, pytest cache) live under
# here -- `make clean` just removes it. Photo metadata now lives in a
# separate, remote Postgres (see LUMINARY_DATABASE_* below and db/) rather
# than a local file, so this no longer holds a database.
TARGET_DIR  ?= target
VENV_DIR    := $(TARGET_DIR)/venv

# Where run-api looks for/stores photos -- override to point at NFS/S3/SMB/
# HTTP instead, e.g. `make run-api LUMINARY_PHOTOS_URI=s3://my-bucket/photos`.
LUMINARY_PHOTOS_URI ?= "smb://data.home.glroland.com/photo/2019 Spring Break in Boone"

# Postgres connection for photo metadata + thumbnails -- a remote server
# that already exists outside this repo's Helm chart/ArgoCD app (see
# CLAUDE.md); `make db`/`make db-recreate` provision databases+role on it,
# they don't stand up Postgres itself. The same `luminary` role is shared
# across every database (dev, unittest, and prod's own -- see the
# database/username/password keys of values.yaml's
# api.env.databaseCredentialsSecret Secret, used by the Helm deployment);
# only the database *name* differs per purpose. Override individually, e.g.
# `make run-api LUMINARY_DATABASE_HOST=otherhost`.
LUMINARY_DATABASE_HOST     ?= db.home.glroland.com
LUMINARY_DATABASE_PORT     ?= 5432
LUMINARY_DATABASE_USER     ?= luminary
LUMINARY_DATABASE_PASSWORD ?= luminary

# Database name run-api/db/db-recreate/db-drop use -- local development's
# own database, distinct from the one `make test-api` uses (below) and from
# prod's own (the Helm deployment's database name, stored in the
# databaseCredentialsSecret Secret, never this repo's to create/drop --
# see the README's "Database" section).
LUMINARY_DATABASE_NAME ?= luminary-dev

# Database name test-api uses -- kept separate from LUMINARY_DATABASE_NAME
# so a test run's table cleanup (see conftest.py's `client` fixture)
# can't wipe your locally-indexed dev photos.
LUMINARY_TEST_DATABASE_NAME ?= luminary-unittest

# Admin credentials used only by `make db`/`make db-recreate`/`make db-drop`
# to connect to the `postgres` maintenance database and create/drop the
# database+role above -- never used by the running API itself, and never
# defaulted to a real password; supply it explicitly, e.g.
# `make db LUMINARY_DATABASE_ADMIN_PASSWORD=...`.
LUMINARY_DATABASE_ADMIN_USER     ?= postgres
LUMINARY_DATABASE_ADMIN_PASSWORD ?=

# Inputs for `make db-create` -- provisions one ad-hoc database + its own
# role on LUMINARY_DATABASE_HOST (override that too if it's a different
# server, e.g. prod's), for anything other than the fixed luminary-dev/
# luminary-unittest pair `make db` always creates. Typically prod's own
# database, with its own role rather than the shared dev "luminary" one --
# e.g.:
#   make db-create LUMINARY_CREATE_DB_NAME=luminary-prod \
#     LUMINARY_CREATE_DB_USER=luminary-prod LUMINARY_CREATE_DB_PASSWORD=<password> \
#     LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password>
# No default LUMINARY_CREATE_DB_NAME -- `make db-create` refuses to run
# without one, same reasoning as LUMINARY_DATABASE_ADMIN_PASSWORD having no
# default (there's nothing safe to guess for a destructive-adjacent,
# prod-facing target). Whatever name/role you pick here must match the
# database/username/password keys of the Secret named by values.yaml's
# api.env.databaseCredentialsSecret (see deploy/create-secrets.sh) for the
# Helm deployment to actually connect to it.
LUMINARY_CREATE_DB_NAME     ?=
LUMINARY_CREATE_DB_USER     ?=
LUMINARY_CREATE_DB_PASSWORD ?=

# Base URL of the OpenAI-*compatible* endpoint run-api's photo chat uses --
# never assumed to be api.openai.com. Empty means "use the openai SDK's own
# default" (api.openai.com), which is only right if that's really the
# target. Override e.g. `make run-api LUMINARY_OPENAI_BASE_URL=http://localhost:11434/v1`.
LUMINARY_OPENAI_BASE_URL ?= https://maas.apps.ocp.home.glroland.com/sandbox/gemma-4/v1

# Model name as LUMINARY_OPENAI_BASE_URL's server calls it -- matches the
# default base URL above; override alongside it if you point run-api at a
# different endpoint, e.g. `make run-api LUMINARY_OPENAI_BASE_URL=... LUMINARY_OPENAI_MODEL=...`.
LUMINARY_OPENAI_MODEL ?= gemma-4

# Florence-2 checkpoint for the local vision-language chat backend -- loaded
# once per process and cached (chat.py's _florence_model/_florence_processor),
# so changing this requires a full restart of run-api, not just re-running a
# chat request -- `--reload` only restarts on file changes, not env changes.
# Also passed to `build-api` as a --build-arg (see api/Containerfile), which
# pre-downloads and caches this exact checkpoint into the image at build
# time -- override both together, or the image's build-time cache and its
# own runtime default will disagree and it'll try to fetch the mismatched
# one instead of using the cache (api/Containerfile's own comments have the
# full reasoning). Override e.g.
# `make run-api LUMINARY_FLORENCE_MODEL=microsoft/Florence-2-large` /
# `make build-api LUMINARY_FLORENCE_MODEL=microsoft/Florence-2-large`.
LUMINARY_FLORENCE_MODEL ?= microsoft/Florence-2-base

# Embedding model for photo_embeddings.embedding (embeddings.py) -- a
# local Hugging Face sentence-embedding model, loaded once per process and
# cached (embeddings.py's _embedder), not an OpenAI-compatible embeddings
# endpoint call -- see embeddings.py's module docstring for why. Same
# override story as LUMINARY_FLORENCE_MODEL above: also passed to
# `build-api` as a --build-arg, so override both together, e.g.
# `make run-api LUMINARY_EMBEDDING_MODEL=...` /
# `make build-api LUMINARY_EMBEDDING_MODEL=...`.
LUMINARY_EMBEDDING_MODEL ?= BAAI/bge-large-en-v1.5

# How many files/photos sync.py's indexing (face detection included) and
# recognition.py's "Refresh Faces" fan out across at once -- see
# config.get_max_concurrency()'s docstring. Defaults to 4 here (lower than
# the Helm chart's api.env.maxConcurrency=8) since a local `make run-api`
# is typically sharing this machine's CPU with whatever else you're doing,
# unlike a dedicated k8s pod. Override e.g.
# `make run-api LUMINARY_MAX_CONCURRENCY=8`.
LUMINARY_MAX_CONCURRENCY ?= 4

# MLflow tracking server run-api traces chat/description LLM calls to
# (api/src/app/tracing.py). Empty = tracing off. mlflow reads its other
# settings (MLFLOW_TRACKING_TOKEN, MLFLOW_WORKSPACE, MLFLOW_EXPERIMENT_NAME)
# from your shell's environment itself, e.g.
# `MLFLOW_TRACKING_TOKEN=$(oc whoami --show-token) MLFLOW_WORKSPACE=luminary \
#   make run-api MLFLOW_TRACKING_URI=https://rh-ai.apps.ocp.home.glroland.com/mlflow`.
MLFLOW_TRACKING_URI ?=

# Authentication (docs/security.md). Off for local development, so run-api
# behaves as an admin with no sign-in. To try it locally:
#   make run-api LUMINARY_AUTH_ENABLED=true LUMINARY_GUEST_MODE_ENABLED=true \
#     LUMINARY_ADMIN_PASSWORD=admin-pass LUMINARY_SESSION_SECRET=<16+ chars> [LUMINARY_GUEST_PASSWORD=...] [LUMINARY_EDITOR_PASSWORD=...]
LUMINARY_AUTH_ENABLED ?= false
LUMINARY_GUEST_MODE_ENABLED ?= false
LUMINARY_ADMIN_PASSWORD ?=
LUMINARY_GUEST_PASSWORD ?=
LUMINARY_EDITOR_PASSWORD ?=
LUMINARY_SESSION_SECRET ?=

# Where `install-models` puts the downloaded models. `run-api` reads them
# from here (HF_HOME/TORCH_HOME, plus HF_HUB_OFFLINE=1 so a cache miss fails
# loudly instead of downloading) unless LUMINARY_USE_MODEL_CACHE=0, which
# leaves the tools on their own defaults (~/.cache, network allowed). This
# is the local equivalent of api/Containerfile's /opt/model-cache.
MODEL_CACHE_DIR ?= $(TARGET_DIR)/model-cache
LUMINARY_USE_MODEL_CACHE ?= 1
ifeq ($(LUMINARY_USE_MODEL_CACHE),1)
MODEL_CACHE_ENV = HF_HOME=$(abspath $(MODEL_CACHE_DIR))/huggingface \
	TORCH_HOME=$(abspath $(MODEL_CACHE_DIR))/torch HF_HUB_OFFLINE=1
else
MODEL_CACHE_ENV =
endif

# Env vars for run-api: points at LUMINARY_DATABASE_NAME (the dev database).
LUMINARY_DATABASE_ENV = LUMINARY_DATABASE_HOST=$(LUMINARY_DATABASE_HOST) \
	LUMINARY_DATABASE_PORT=$(LUMINARY_DATABASE_PORT) \
	LUMINARY_DATABASE_NAME=$(LUMINARY_DATABASE_NAME) \
	LUMINARY_DATABASE_USER=$(LUMINARY_DATABASE_USER) \
	LUMINARY_DATABASE_PASSWORD=$(LUMINARY_DATABASE_PASSWORD)

# Env vars for test-api: same host/role, but LUMINARY_TEST_DATABASE_NAME
# (the unittest database) instead.
LUMINARY_TEST_DATABASE_ENV = LUMINARY_DATABASE_HOST=$(LUMINARY_DATABASE_HOST) \
	LUMINARY_DATABASE_PORT=$(LUMINARY_DATABASE_PORT) \
	LUMINARY_DATABASE_NAME=$(LUMINARY_TEST_DATABASE_NAME) \
	LUMINARY_DATABASE_USER=$(LUMINARY_DATABASE_USER) \
	LUMINARY_DATABASE_PASSWORD=$(LUMINARY_DATABASE_PASSWORD)

.PHONY: help install install-api install-models install-web \
        test test-api test-web \
        lint lint-web \
        run-api run-web \
        build build-api build-worker build-web run-worker \
        push push-api push-worker push-web \
        images \
        db db-recreate db-drop db-update db-create \
        helm-lint helm-template \
        openapi openapi-check openapi-slideshow \
        eval-chat eval-chat-help eval-selftest eval-faces \
        clean

help:
	@echo "Available targets:"
	@echo "  install         Install dependencies for both api and web, and download the models (install-models)"
	@echo "  install-models  Download the ML models into target/model-cache (run-api uses them; LUMINARY_USE_MODEL_CACHE=0 to opt out)"
	@echo "  eval-faces      Read-only face matching eval (see README; ARGS=...)"
	@echo "  eval-chat       Score a model's chat tool use against evals/ (BASE_URL= MODEL= required; eval-chat-help for details)"
	@echo "  test            Run tests for both api and web"
	@echo "  lint            Run lint checks for web"
	@echo "  run-api         Run the API locally with uvicorn (reload)"
	@echo "  run-web         Run the web app locally with the Vite dev server"
	@echo "  build           Build container images for api, worker and web"
	@echo "  push            Push container images for api, worker and web"
	@echo "  db              Create the luminary-dev/luminary-unittest databases, role, and tables (see db/)"
	@echo "  db-recreate     Drop and recreate them"
	@echo "  db-drop         Drop them"
	@echo "  db-update       Apply db/update.sql's schema changes in place (no drop/rebuild), then clear it"
	@echo "  db-create       Create one ad-hoc database+role (e.g. prod's), via LUMINARY_CREATE_DB_NAME/_USER/_PASSWORD"
	@echo "                  (destructive drop+recreate of one: deploy/db-rebuild-prod.sh, prompts interactively)"
	@echo "  openapi         Regenerate docs/openapi.json from the FastAPI app (commit the result)"
	@echo "  openapi-check   Fail if docs/openapi.json is stale or the slideshow API changed"
	@echo "  openapi-slideshow  Rewrite the FROZEN docs/slideshow-openapi.json (deliberate contract changes only)"
	@echo "  helm-lint       Lint the Helm chart"
	@echo "  helm-template   Render the Helm chart"
	@echo "  clean           Remove local build/test artifacts"

## --- Dependencies -----------------------------------------------------

install: install-api install-web install-models

install-api:
	python3 -m venv $(VENV_DIR)
	$(VENV_DIR)/bin/pip install --upgrade pip
	$(VENV_DIR)/bin/pip install -r api/requirements-dev.txt

# Downloads Florence-2, the embedding model and the facenet weights into
# $(MODEL_CACHE_DIR) -- the same set api/Containerfile bakes into the image
# (api/download_models.py), so `run-api` can read them from disk the way the
# deployed pod does. Needs network access; re-running is a no-op once cached.
install-models:
	HF_HOME=$(MODEL_CACHE_DIR)/huggingface TORCH_HOME=$(MODEL_CACHE_DIR)/torch \
		LUMINARY_FLORENCE_MODEL=$(LUMINARY_FLORENCE_MODEL) LUMINARY_EMBEDDING_MODEL=$(LUMINARY_EMBEDDING_MODEL) \
		$(VENV_DIR)/bin/python api/download_models.py

install-web:
	cd web && npm install

## --- Tests & lint -------------------------------------------------------

test: test-api test-web

test-api:
	$(LUMINARY_TEST_DATABASE_ENV) $(VENV_DIR)/bin/python -m pytest api/tests -v

# Compares semantic search with/without the rerank stage on judged queries
# (api/eval_search.py). Usage: make eval-search QUERIES=queries.json
eval-search:
	$(LUMINARY_DATABASE_ENV) $(MODEL_CACHE_ENV) PYTHONPATH=api/src $(VENV_DIR)/bin/python api/eval_search.py $(QUERIES)

# Read-only face matching eval (api/eval_faces.py): measures the matcher
# against manually tagged faces. PGOPTIONS makes the database session
# read-only; the script refuses to run otherwise. Reports (family faces) go to
# target/eval-results/faces/. Usage: make eval-faces [ARGS="--pose ..."]
eval-faces:
	$(LUMINARY_DATABASE_ENV) $(MODEL_CACHE_ENV) PGOPTIONS="-c default_transaction_read_only=on" \
		PYTHONPATH=api/src $(VENV_DIR)/bin/python api/eval_faces.py $(ARGS)

# Runs the chat-tool evals (evals/) against an OpenAI-compatible endpoint and
# prints an accuracy score plus a pass/fail report. No database needed.
# Usage: make eval-chat BASE_URL=http://host:8000/v1 MODEL=name [RUNS=3]
eval-chat:
	@if [ -z "$(BASE_URL)" ] || [ -z "$(MODEL)" ]; then \
	  echo "error: BASE_URL and MODEL must both be set." >&2; \
	  echo >&2; $(MAKE) --no-print-directory eval-chat-help >&2; exit 2; \
	fi
	PYTHONPATH=api/src $(VENV_DIR)/bin/python evals/run_evals.py --base-url "$(BASE_URL)" --model "$(MODEL)" --runs $(or $(RUNS),1) $(if $(API_KEY),--api-key "$(API_KEY)")

eval-chat-help:
	@echo "make eval-chat BASE_URL=<endpoint> MODEL=<name> [RUNS=n] [API_KEY=key]"
	@echo "  Runs the chat evals (evals/) against an OpenAI-compatible model and prints"
	@echo "  an accuracy score, a pass/fail report and the reason for each failure."
	@echo "  BASE_URL  required  e.g. http://host:8000/v1"
	@echo "  MODEL     required  model name the endpoint serves"
	@echo "  RUNS      optional  runs per case (default 1; use 3+ to spot flaky cases)"
	@echo "  API_KEY   optional  default: \$$LUMINARY_OPENAI_API_KEY, else a placeholder"
	@echo "  More options (subsets, workers, CI threshold): evals/README.md"

# Checks the eval harness itself against scripted mock models.
eval-selftest:
	PYTHONPATH=api/src $(VENV_DIR)/bin/python evals/run_evals.py --selftest

openapi:
	PYTHONPATH=api/src $(VENV_DIR)/bin/python api/export_openapi.py

openapi-check:
	PYTHONPATH=api/src $(VENV_DIR)/bin/python api/export_openapi.py --check

openapi-slideshow:
	PYTHONPATH=api/src $(VENV_DIR)/bin/python api/export_openapi.py --slideshow

test-web:
	cd web && npm run test

lint: lint-web

lint-web:
	cd web && npm run lint

## --- Local run -----------------------------------------------------------

run-api:
	LUMINARY_PHOTOS_URI=$(LUMINARY_PHOTOS_URI) $(LUMINARY_DATABASE_ENV) $(MODEL_CACHE_ENV) \
		LUMINARY_OPENAI_BASE_URL=$(LUMINARY_OPENAI_BASE_URL) LUMINARY_OPENAI_MODEL=$(LUMINARY_OPENAI_MODEL) \
		LUMINARY_FLORENCE_MODEL=$(LUMINARY_FLORENCE_MODEL) LUMINARY_EMBEDDING_MODEL=$(LUMINARY_EMBEDDING_MODEL) \
		LUMINARY_MAX_CONCURRENCY=$(LUMINARY_MAX_CONCURRENCY) \
		MLFLOW_TRACKING_URI=$(MLFLOW_TRACKING_URI) \
		LUMINARY_AUTH_ENABLED=$(LUMINARY_AUTH_ENABLED) LUMINARY_GUEST_MODE_ENABLED=$(LUMINARY_GUEST_MODE_ENABLED) \
		LUMINARY_ADMIN_PASSWORD=$(LUMINARY_ADMIN_PASSWORD) LUMINARY_GUEST_PASSWORD=$(LUMINARY_GUEST_PASSWORD) LUMINARY_EDITOR_PASSWORD=$(LUMINARY_EDITOR_PASSWORD) \
		LUMINARY_SESSION_SECRET=$(LUMINARY_SESSION_SECRET) \
		PYTHONPATH=api/src $(VENV_DIR)/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8080

# The background jobs, once, against the dev database -- e.g.
# `make run-worker` (the whole chain), `make run-worker ARGS=sync`,
# `make run-worker ARGS="faces --full"`. Exits with the worker's exit code.
run-worker:
	LUMINARY_PHOTOS_URI=$(LUMINARY_PHOTOS_URI) $(LUMINARY_DATABASE_ENV) $(MODEL_CACHE_ENV) \
		LUMINARY_OPENAI_BASE_URL=$(LUMINARY_OPENAI_BASE_URL) LUMINARY_OPENAI_MODEL=$(LUMINARY_OPENAI_MODEL) \
		LUMINARY_FLORENCE_MODEL=$(LUMINARY_FLORENCE_MODEL) LUMINARY_EMBEDDING_MODEL=$(LUMINARY_EMBEDDING_MODEL) \
		LUMINARY_MAX_CONCURRENCY=$(LUMINARY_MAX_CONCURRENCY) \
		PYTHONPATH=api/src $(VENV_DIR)/bin/python -m app.worker $(ARGS)

run-web:
	cd web && npm run dev

## --- Container images -----------------------------------------------------

build: build-api build-worker build-web

build-api:
	$(CONTAINER_ENGINE) build -t $(API_IMAGE):$(TAG) \
		--build-arg LUMINARY_FLORENCE_MODEL=$(LUMINARY_FLORENCE_MODEL) \
		--build-arg LUMINARY_EMBEDDING_MODEL=$(LUMINARY_EMBEDDING_MODEL) \
		-f api/Containerfile api

build-worker:
	$(CONTAINER_ENGINE) build -t $(WORKER_IMAGE):$(TAG) \
		--build-arg LUMINARY_FLORENCE_MODEL=$(LUMINARY_FLORENCE_MODEL) \
		--build-arg LUMINARY_EMBEDDING_MODEL=$(LUMINARY_EMBEDDING_MODEL) \
		-f api/Containerfile.worker api

build-web:
	$(CONTAINER_ENGINE) build -t $(WEB_IMAGE):$(TAG) -f web/Containerfile web

images: build

push: push-api push-worker push-web

push-api:
	$(CONTAINER_ENGINE) push $(API_IMAGE):$(TAG)

push-worker:
	$(CONTAINER_ENGINE) push $(WORKER_IMAGE):$(TAG)

push-web:
	$(CONTAINER_ENGINE) push $(WEB_IMAGE):$(TAG)

## --- Database --------------------------------------------------------------
#
# Provisions/tears down the two local Postgres databases (luminary-dev,
# luminary-unittest) and the shared `luminary` role on the server
# LUMINARY_DATABASE_HOST points at (see db/) -- a separate, already-existing
# Postgres server, not something this repo's Helm chart/ArgoCD app stands
# up. Prod's own database (named in the Secret values.yaml's
# api.env.databaseCredentialsSecret points at) is provisioned the same way
# but separately, by `make db-create` below, against prod's own Postgres
# host -- not by these targets. LUMINARY_DATABASE_ADMIN_PASSWORD must be
# supplied for db/db-recreate/db-drop (not db-update, below -- that one
# only needs the app role's own credentials).
#
# Both `db` and `db-create` also run db/create_extensions.sql (as the
# admin user, against each target database) to install the pgvector
# extension -- required for photo_embeddings.embedding/similarity
# search (embeddings.py). That only runs the SQL side; the Postgres
# server itself needs pgvector's files already installed at the OS level
# first (see that file's own header comment) -- an admin task outside
# this repo. Without it, `db`/`db-create` still succeed overall
# (create_tables.sql degrades gracefully -- see its header comment), just
# without that column/index.

define CREATE_DATABASE
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d postgres \
		-v db_name=$(1) -v db_user=$(LUMINARY_DATABASE_USER) -v db_password=$(LUMINARY_DATABASE_PASSWORD) \
		-f db/create_db_and_user.sql
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d $(1) \
		-f db/create_extensions.sql
	PGPASSWORD=$(LUMINARY_DATABASE_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_USER) -d $(1) \
		-f db/create_tables.sql
endef

define DROP_DATABASE
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d postgres \
		-v db_name=$(1) \
		-f db/drop_database.sql
endef

db:
	$(call CREATE_DATABASE,$(LUMINARY_DATABASE_NAME))
	$(call CREATE_DATABASE,$(LUMINARY_TEST_DATABASE_NAME))

db-drop:
	$(call DROP_DATABASE,$(LUMINARY_DATABASE_NAME))
	$(call DROP_DATABASE,$(LUMINARY_TEST_DATABASE_NAME))
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d postgres \
		-v db_user=$(LUMINARY_DATABASE_USER) \
		-f db/drop_role.sql

db-recreate: db-drop db

# Lighter-weight alternative to db-recreate: applies db/update.sql's ALTER/
# CREATE statements to an already-provisioned database in place, instead
# of dropping and rebuilding it (which would discard its data). Connects
# as the app role (LUMINARY_DATABASE_USER/_PASSWORD) -- no admin password
# needed, since this never touches roles/database ownership, only objects
# inside a database the role already owns. -v ON_ERROR_STOP=1 makes psql
# exit non-zero on the first SQL error, which is what makes the "clear the
# file" step below only run after every target database actually applied
# cleanly -- make aborts the whole recipe on the first failing line.
define DB_UPDATE
	PGPASSWORD=$(LUMINARY_DATABASE_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_USER) -d $(1) \
		-v ON_ERROR_STOP=1 \
		-f db/update.sql
endef

db-update:
	$(call DB_UPDATE,$(LUMINARY_DATABASE_NAME))
	$(call DB_UPDATE,$(LUMINARY_TEST_DATABASE_NAME))
	: > db/update.sql

# Ad-hoc equivalent of `db` above for one database by name/role, e.g.
# prod's -- see LUMINARY_CREATE_DB_NAME/_USER/_PASSWORD's own comment.
db-create:
ifndef LUMINARY_CREATE_DB_NAME
	$(error LUMINARY_CREATE_DB_NAME is required, e.g. make db-create LUMINARY_CREATE_DB_NAME=luminary-prod LUMINARY_CREATE_DB_USER=luminary-prod LUMINARY_CREATE_DB_PASSWORD=<password> LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password>)
endif
ifndef LUMINARY_CREATE_DB_USER
	$(error LUMINARY_CREATE_DB_USER is required)
endif
ifndef LUMINARY_CREATE_DB_PASSWORD
	$(error LUMINARY_CREATE_DB_PASSWORD is required)
endif
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d postgres \
		-v db_name=$(LUMINARY_CREATE_DB_NAME) -v db_user=$(LUMINARY_CREATE_DB_USER) -v db_password=$(LUMINARY_CREATE_DB_PASSWORD) \
		-f db/create_db_and_user.sql
	PGPASSWORD=$(LUMINARY_DATABASE_ADMIN_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_DATABASE_ADMIN_USER) -d $(LUMINARY_CREATE_DB_NAME) \
		-f db/create_extensions.sql
	PGPASSWORD=$(LUMINARY_CREATE_DB_PASSWORD) psql \
		-h $(LUMINARY_DATABASE_HOST) -p $(LUMINARY_DATABASE_PORT) -U $(LUMINARY_CREATE_DB_USER) -d $(LUMINARY_CREATE_DB_NAME) \
		-f db/create_tables.sql

## --- Helm -----------------------------------------------------------------

helm-lint:
	helm lint deploy/helm/luminary -f deploy/helm/luminary/values-ocp.yaml
	helm lint deploy/helm/luminary -f deploy/helm/luminary/values-k3s.yaml

helm-template:
	helm template luminary deploy/helm/luminary -f deploy/helm/luminary/values-ocp.yaml
	helm template luminary deploy/helm/luminary -f deploy/helm/luminary/values-k3s.yaml

## --- Housekeeping ----------------------------------------------------------

clean:
	rm -rf $(TARGET_DIR) web/node_modules web/dist
	find . -name "__pycache__" -type d -exec rm -rf {} +
