# AGENTS.md

Operational notes for administering IndyWatch. Product docs live in README.md; hardware notes in docs/.

## What this is

Self-hosted, local-first camera monitor that records pet visits as event clips and snapshots. Runs as a Docker Compose stack, target hardware is a Raspberry Pi 4 (ARM64) on Linux. The dashboard binds to loopback by default.

## Services

- `backend` (8080) — dashboard (FastAPI + Jinja2) and REST API; runs `alembic upgrade head` at startup; serves templates and static assets.
- `monitor` (8081) — camera capture and event recording; needs the camera device passed through (`CAMERA_DEVICE`, `VIDEO_GID`).
- `inference` (8082) — NCNN object detection; needs a model in `models/active/` (`model.ncnn.param` + `model.ncnn.bin`), not distributed with the repo.
- `worker` — background processing; talks to the backend over the internal compose network.

## Code layout

- `services/backend` — the UI lives here: Jinja2 templates in `services/backend/templates`, static assets in `services/backend/static` (served at `/static`).
- `services/monitor`, `services/inference`, `services/worker` — capture, detection, background jobs.
- `shared/indywatch` — shared library; `migrations` — Alembic; `tests` — pytest.
- `data/` — host-side runtime state (SQLite DB, media, `config/settings.yaml`); mounted into containers, not part of the image.

## Local tooling

uv for env and deps, ruff for lint/format, pytest for tests:

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

There is no Makefile in this repo, so the usual make-based workflow does not apply here; run the commands above.

## UI conventions

- Templates and static assets are baked into the Docker image (`Dockerfile` COPYs `services/`), so any UI change needs an image rebuild before it shows up.
- Templates reference static assets with a `?v=` cache-busting query; bump it when editing `app.css`, `app.js` or the logo so browsers pick the change up.
- Palette lives in `app.css` `:root` (accent green `#77c98d` on dark `#111312`). Brand mark is `static/logo.svg` (paw print whose pad is a camera lens).
- Product copy is pet-general; detected animal classes are configurable (`inference.target_classes`). Prefer neutral copy when touching labels.

## Deploying to a host

The reference installation runs on a Raspberry Pi 4, but any 64-bit Linux host with Docker Compose works.

- The deployment tree on the host is typically **not a git checkout** — it is a file-synced copy. Deploy by rsyncing the changed files, preserving paths:

  ```sh
  rsync -avR <paths> <host>:<deploy-dir>/
  ```

- The host tree can drift from the repo. Before overwriting a file, confirm the host copy matches local git HEAD: `md5sum` the host file against `git show HEAD:<path> | md5sum`.
- Rebuild only the services you touched; the backend serves the UI, and templates/static assets are baked into the image:

  ```sh
  cd <deploy-dir> && sudo docker compose up -d --build backend
  ```

  A backend rebuild re-runs `uv sync` inside the image layer and can take several minutes on slower hardware.
- After deploying, the backend runs migrations at startup, so wait a few seconds, then verify on the host:

  ```sh
  curl -s http://127.0.0.1:8080/health
  sudo docker ps
  ```

- The dashboard binds to loopback by default. To reach it from another machine, tunnel through the host: `ssh -L 8080:127.0.0.1:8080 <user>@<host>`.

## Runtime configuration

- `.env` per host (not in the repo): `DASHBOARD_PASSWORD`, `SESSION_SECRET`, `INDYWATCH_INTERNAL_TOKEN`, `CAMERA_DEVICE`, `VIDEO_GID`, `DASHBOARD_BIND`, optional SMTP fields.
- `data/config/settings.yaml`: detector, zone and retention settings.

## Commits

Conventional Commits (`feature(...)`, `fix(...)`, `chore(...)`, `docs(...)`, ...). The repo history is linear on `main`.