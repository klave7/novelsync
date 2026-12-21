# AGENTS.md — NovelSync

## Overview
**NovelSync** is a self-hosted Docker web app (Python 3.12 + FastAPI + SQLite + APScheduler + Vanilla JS/CSS) that monitors web novels (starting with RoyalRoad), converts them to clean EPUBs for **BookOrbit**, checks daily for new chapters, preserves stubbed/removed chapters, and lets users ignore/restore non-story chapters.

- **GitHub Repo:** `https://github.com/klave7/novelsync` (`main` branch)
- **Container Image:** `ghcr.io/klave7/novelsync:latest` (multi-arch `linux/amd64` + `linux/arm64`, built automatically on push to `main` via `.github/workflows/docker-publish.yml`)
- **Deployment Target:** ZimaOS (`http://10.16.0.10:8765`, container port `8080` → host port `8765`), behind Nginx Proxy Manager (no built-in auth needed).

## Architecture & Key Files
- `app/config.py` — `DATA_DIR`, `OUTPUT_DIR`, `DB_PATH`, `COVERS_DIR`, and `DEFAULT_SETTINGS`.
- `app/database.py` — SQLite (WAL mode) schema (`settings`, `books`, `chapters`, `sync_logs`) and query helpers.
- `app/models.py` — Pydantic request schemas.
- `app/parsers/base.py` — `BaseParser` ABC, `BookMetadata`, `ChapterRef`, `ChapterContent`, `ParseError`, `BotProtectionError`.
- `app/parsers/registry.py` — Domain-based `ParserRegistry` (modeled after `dteviot/WebToEpub`).
- `app/parsers/royalroad.py` — RoyalRoad parser ported from `dteviot/WebToEpub`'s `RoyalRoadParser.js`:
  - Extracts chapters from `window.chapters` JSON with `table#chapters` fallback.
  - Extracts metadata/cover/tags from header, JSON-LD, and OpenGraph tags.
  - Extracts `div.chapter-inner` (excluding comments), strips `div.author-note-portlet` and `div.author-note-card`, removes elements matching `<style>` `display: none` rules (watermarks), and strips random `cn...` classes and `<-->` nav links.
- `app/sync_engine.py` — `fetch_html`, `download_cover`, stub-safe `merge_remote_chapters` (marks missing upstream chapters `removed_upstream = 1` instead of deleting), `add_book_from_url`, `sync_book`, `rebuild_book_epub`, and in-memory `sync_progress`.
- `app/epub_builder.py` — Atomic `.epub` generation via `ebooklib`. Supports `flat` (default: `Book Title.epub`), `book_folder`, and `author_book_folder` layouts.
- `app/scheduler.py` — `APScheduler` daily sync job, reloaded when settings are updated.
- `app/main.py` — FastAPI REST API + static UI serving.
- `app/static/` — `index.html`, `styles.css`, `app.js` (Library, Book Detail & Chapter Manager, Activity Logs, Settings).
- `tests/test_royalroad_and_sync.py` — Unit and integration test suite.

## Local Development & Testing
```bash
# Run test suite (7 tests currently passing)
.venv/bin/python -m pytest -v

# Run locally
.venv/bin/uvicorn app.main:app --reload --port 8765
```

## User Preferences
- **Default output layout:** Flat (`Book Title.epub` in `/output`), with BookOrbit folder-per-book options kept in Settings.
- **Host port:** `8765` (mapped to container `8080`).
- **Auth:** None inside the app (handled by Nginx Proxy Manager).
- **Sample test book:** `https://www.royalroad.com/fiction/63759/super-supportive`.

## Current Status & Open Issue
- All 7 tests in `tests/test_royalroad_and_sync.py` pass, and the Docker image runs on ZimaOS (`10.16.0.10:8765`).
- **Open issue:** Direct `httpx` requests from the container to RoyalRoad return `HTTP 403` with a Cloudflare `"Just a moment..."` page (`fetch_html` in `app/sync_engine.py` → `BotProtectionError` in `app/parsers/royalroad.py`).

## FlareSolverr (Cloudflare bypass)
- `flaresolverr-zimaos.yml` is a standalone ZimaOS compose (port 8191) to import as a custom app.
- All FlareSolverr logic lives in `app/flaresolverr.py` (`flaresolverr` singleton); `fetch_html` in `app/sync_engine.py` delegates to it when **Settings > FlareSolverr URL** (`flaresolverr_url`, default from `FLARESOLVERR_URL` env) is set. Blank = plain `httpx`. Cover images always use plain `httpx`.
- **Clearance cache:** a solve stores all cookies + exact userAgent per domain (expiry from `cf_clearance`, else 20 min). Later requests are plain httpx with those cookies/UA; FlareSolverr is only called again on 403/503/challenge page or expiry. If fresh cookies are rejected on first replay (IP/TLS binding), replay is disabled for that domain for 1h and the shared FlareSolverr session is used instead.
- **Sessions:** one lazily-created session per run (`run_scope` in `sync_book` / `refetch_chapters`), ad-hoc per solve otherwise; always destroyed in `finally`. On startup only `booksync-*` sessions are destroyed (other apps' sessions on a shared instance are left alone).
- **Limits:** semaphore (`flaresolverr_max_concurrency`=1), `flaresolverr_book_delay_seconds`=5 between books in sync-all, `maxTimeout` `flaresolverr_timeout_ms`=120000 (HTTP timeout +20s), `flaresolverr_max_retries`=3 with 5s/10s/20s backoff and a fresh session per retry, circuit breaker after `flaresolverr_failure_threshold`=3 consecutive failures for `flaresolverr_pause_minutes`=15 (`FlareSolverrPausedError`; sync-all stops early).
- **Health/restart:** `GET <url>/` before each sync run (memoized 30s). Optional restart hook is **env-only and off by default**: `FLARESOLVERR_RESTART_ENABLED=true` plus either `FLARESOLVERR_RESTART_COMMAND` or `FLARESOLVERR_RESTART_CONTAINER` (+ `DOCKER_SOCKET`, default `/var/run/docker.sock`, must be mounted). Not in Settings because the settings API is unauthenticated.
- Tests: `tests/test_flaresolverr.py` (mock transport).
