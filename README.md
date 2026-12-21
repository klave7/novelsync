# NovelOrbit — RoyalRoad to EPUB Sync for BookOrbit

A lightweight, self-hosted Docker web app that monitors your **RoyalRoad** subscriptions, converts them to clean `.epub` files for **BookOrbit**, checks daily for new chapters, and **protects your archive when authors stub chapters for Amazon Kindle Unlimited**.

## Features

- **RoyalRoad Parser (modeled after [dteviot/WebToEpub](https://github.com/dteviot/WebToEpub))**:
  - Redesign-proof chapter discovery (`window.chapters` JSON + legacy `table#chapters` fallback)
  - Strips **author notes** (`div.author-note-portlet`, `div.author-note-card`)
  - Excludes **comments**, navigation chrome, and `<-->` links
  - Removes RoyalRoad's hidden anti-piracy **CSS watermarks** (`display: none` rules in `<style>`)
- **Stub / Amazon KU Protection**:
  - Downloaded chapters are archived permanently in SQLite.
  - When an author removes earlier chapters from RoyalRoad, NovelOrbit marks them as **Archived (Stub-Protected)**, keeps them in your `.epub`, and only appends newly published chapters.
- **Library & Chapter Manager**:
  - Ignore or restore individual chapters (e.g., announcements, hiatus notices, Patreon updates) — ignored chapters are excluded from the `.epub` and never re-downloaded.
  - One-click **Select Non-Story** helper + bulk ignore/restore + in-browser chapter preview.
- **BookOrbit-Ready Output**:
  - Configurable output directory and layout:
    - **Flat** (default): `Book Title.epub`
    - **Folder per book**: `Book Title/Book Title.epub` + `cover.jpg`
    - **Author & Book folders**: `Author/Book Title/Book Title.epub` + `cover.jpg`
  - Atomic `.epub` writes so BookOrbit never scans a half-written file.
- **Daily Auto-Sync**:
  - Built-in daily scheduler (configurable time in Settings + `TZ` environment variable).
- **Extensible Parser Architecture**:
  - Drop new site parsers inheriting from `BaseParser` into `app/parsers/` and register them in `app/parsers/registry.py`.

## Quick Start (Docker Compose)

1. Edit `docker-compose.yml` and point the `/output` volume to your BookOrbit library directory (and adjust `TZ` to your timezone):
   ```yaml
   volumes:
     - ./data:/data
     - /path/to/your/bookorbit/books:/output
   ```
2. Build and start the container:
   ```bash
   docker compose up -d --build
   ```
3. Open `http://<your-server>:8080` (or point **Nginx Proxy Manager** at `novelorbit:8080` with your access list / password).

## Adding Additional Novel Sites

Parsers follow the `BaseParser` interface in `app/parsers/base.py` (modeled after WebToEpub's `Parser`):

1. Create `app/parsers/mysite.py` subclassing `BaseParser` with `site_name`, `domains`, `parse_book_page()`, and `parse_chapter_page()`.
2. Register it in `app/parsers/registry.py`:
   ```python
   registry.register(MySiteParser())
   ```
