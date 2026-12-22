import asyncio
from datetime import datetime, timedelta, timezone
import json
import random
import re
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx

from app.book_structure import (
    detect_stub_intro_chapters,
    infer_volumes_from_titles,
    summarize_volumes,
)
from app.cleaner import clean_chapter_html
from app.config import COVERS_DIR, ERROR_LOGS_DIR
from app.database import (
    add_log,
    db_session,
    get_all_settings,
    get_effective_book_settings,
    get_logs,
    utc_now_iso,
)
from app.epub_builder import build_epubs
from app.flaresolverr import flaresolverr
from app.notifier import send_notification
from app.parsers import BotProtectionError, ParseError, registry


class SyncProgress:
    """In-memory live progress & retry tracker for active book syncs."""

    def __init__(self) -> None:
        self._jobs: Dict[int, Dict[str, Any]] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        self._locks_loop: Optional[asyncio.AbstractEventLoop] = None
        self._global_lock: Optional[asyncio.Lock] = None
        self._global_lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._retries: Dict[int, Dict[str, Any]] = {}
        self._retry_tasks: Dict[int, asyncio.Task] = {}
        self._cancelled: Set[int] = set()
        self._cancel_all: bool = False
        self._manual_paused: bool = False
        self._paused_books: Set[int] = set()

    def pause_manual_all(self) -> bool:
        self._manual_paused = True
        return True

    def resume_manual_all(self) -> bool:
        self._manual_paused = False
        self._paused_books.clear()
        return True

    def pause_book(self, book_id: int) -> bool:
        if book_id in self._jobs:
            self._paused_books.add(book_id)
            return True
        return False

    def resume_book(self, book_id: int) -> bool:
        was_paused = self._manual_paused or (book_id in self._paused_books)
        self._paused_books.discard(book_id)
        if self._manual_paused:
            self._manual_paused = False
        return was_paused

    def is_paused(self, book_id: Optional[int] = None) -> bool:
        return self._manual_paused or (book_id is not None and book_id in self._paused_books)

    def is_manual_paused(self) -> bool:
        return self._manual_paused

    def clear_pause(self, book_id: int) -> None:
        self._paused_books.discard(book_id)

    async def wait_if_paused(self, book_id: int, is_manual: bool = True) -> bool:
        """
        Pause cooperative manual syncs until resumed or cancelled.
        Scheduled daily syncs (is_manual=False) never pause here.
        Returns True if cancelled while paused, False otherwise.
        """
        if not is_manual:
            return False
        if not self.is_paused(book_id):
            return self.is_cancelled(book_id)
        prev = self._jobs.get(book_id) or {}
        self.set_progress(
            book_id,
            "paused",
            prev.get("current", 0),
            prev.get("total", 0),
            "Paused — click Resume to continue...",
            is_manual=True,
        )
        while self.is_paused(book_id) and not self.is_cancelled(book_id):
            await asyncio.sleep(0.2)
        return self.is_cancelled(book_id)

    def request_cancel(self, book_id: int) -> bool:
        self.cancel_retry(book_id)
        if book_id in self._jobs:
            self._cancelled.add(book_id)
            return True
        return False

    def request_cancel_all(self) -> int:
        self._cancel_all = True
        for bid in list(self._retries.keys()):
            self.cancel_retry(bid)
        count = 0
        for bid in list(self._jobs.keys()):
            self._cancelled.add(bid)
            count += 1
        return count

    def is_cancelled(self, book_id: int) -> bool:
        return self._cancel_all or (book_id in self._cancelled)

    def is_cancel_all(self) -> bool:
        return self._cancel_all

    def clear_cancel(self, book_id: int) -> None:
        self._cancelled.discard(book_id)

    def reset_cancel_all(self) -> None:
        self._cancel_all = False

    def get_lock(self, book_id: int) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and self._locks_loop is not loop:
            self._locks.clear()
            self._locks_loop = loop
        if book_id not in self._locks:
            self._locks[book_id] = asyncio.Lock()
        return self._locks[book_id]

    def get_global_lock(self) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._global_lock is None or (loop is not None and self._global_lock_loop is not loop):
            self._global_lock = asyncio.Lock()
            self._global_lock_loop = loop
        return self._global_lock

    def set_progress(
        self,
        book_id: int,
        phase: str,
        current: int = 0,
        total: int = 0,
        message: str = "",
        is_manual: bool = True,
    ) -> None:
        self._jobs[book_id] = {
            "book_id": book_id,
            "phase": phase,
            "current": current,
            "total": total,
            "message": message,
            "is_manual": is_manual,
            "paused": phase == "paused",
        }

    def clear(self, book_id: int) -> None:
        self._jobs.pop(book_id, None)

    def get(self, book_id: int) -> Optional[Dict[str, Any]]:
        return self._jobs.get(book_id)

    def all_active(self) -> Dict[int, Dict[str, Any]]:
        return dict(self._jobs)

    def cancel_retry(self, book_id: int) -> None:
        task = self._retry_tasks.pop(book_id, None)
        if task and not task.done():
            task.cancel()
        self._retries.pop(book_id, None)

    def set_retry(
        self,
        book_id: int,
        attempt: int,
        max_attempts: int,
        delay_minutes: int,
        run_at_iso: str,
        task: Optional[asyncio.Task] = None,
    ) -> None:
        self.cancel_retry(book_id)
        self._retries[book_id] = {
            "book_id": book_id,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "delay_minutes": delay_minutes,
            "run_at": run_at_iso,
        }
        if task is not None:
            self._retry_tasks[book_id] = task

    def get_retry(self, book_id: int) -> Optional[Dict[str, Any]]:
        return self._retries.get(book_id)

    def all_retries(self) -> Dict[int, Dict[str, Any]]:
        return dict(self._retries)


sync_progress = SyncProgress()


def _build_headers(user_agent: str) -> Dict[str, str]:
    return {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }


def apply_flaresolverr_setting(settings: Dict[str, str]) -> None:
    """Load FlareSolverr URL/tuning from Settings (empty URL = disabled). See app/flaresolverr.py."""
    flaresolverr.configure(settings)


async def fetch_html(client: httpx.AsyncClient, url: str) -> Tuple[int, str]:
    # When FlareSolverr is configured, Cloudflare clearance is solved once per domain and its
    # cookies are replayed with plain requests; FlareSolverr is only called when needed.
    # Cover images always use the plain client.
    if flaresolverr.enabled:
        return await flaresolverr.fetch(client, url)
    resp = await client.get(url, follow_redirects=True)
    if resp.headers.get("cf-mitigated") == "challenge":
        raise BotProtectionError(
            f"Cloudflare requires verification for this page (HTTP {resp.status_code}). "
            "Set FLARESOLVERR_URL to route requests through FlareSolverr."
        )
    return resp.status_code, resp.text


async def download_cover(
    client: httpx.AsyncClient,
    book_id: int,
    cover_url: str,
    covers_dir: Optional[Path] = None,
) -> str:
    if not cover_url:
        return ""
    dest_dir = covers_dir or COVERS_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        resp = await client.get(cover_url, follow_redirects=True)
        if resp.status_code != 200 or not resp.content:
            return ""
        content_type = resp.headers.get("content-type", "").lower()
        ext = ".jpg"
        if "png" in content_type or cover_url.lower().endswith(".png"):
            ext = ".png"
        elif "webp" in content_type or cover_url.lower().endswith(".webp"):
            ext = ".webp"
        out_path = dest_dir / f"book_{book_id}{ext}"
        out_path.write_bytes(resp.content)
        return str(out_path)
    except Exception:
        return ""


def compile_auto_ignore_patterns(raw_patterns: str) -> List[re.Pattern]:
    compiled: List[re.Pattern] = []
    for line in (raw_patterns or "").splitlines():
        pat = line.strip()
        if not pat:
            continue
        try:
            compiled.append(re.compile(pat, re.IGNORECASE))
        except re.error:
            compiled.append(re.compile(re.escape(pat), re.IGNORECASE))
    return compiled


def matches_auto_ignore(title: str, compiled_patterns: List[re.Pattern]) -> bool:
    if not title or not compiled_patterns:
        return False
    return any(rx.search(title) for rx in compiled_patterns)


def apply_auto_ignore_to_book(
    book_id: int,
    db_path: Optional[Path] = None,
) -> int:
    """Apply the book's effective auto-ignore title patterns to all non-ignored chapters."""
    global_settings = get_all_settings(db_path)
    with db_session(db_path) as conn:
        book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            raise ValueError(f"Book {book_id} not found.")
        effective = get_effective_book_settings(dict(book_row), global_settings)
        compiled = compile_auto_ignore_patterns(effective.get("auto_ignore_patterns", ""))
        if not compiled:
            return 0
        rows = conn.execute(
            "SELECT id, title FROM chapters WHERE book_id = ? AND ignored = 0",
            (book_id,),
        ).fetchall()
        matched_ids = [r["id"] for r in rows if matches_auto_ignore(r["title"], compiled)]
        if matched_ids:
            placeholders = ",".join("?" for _ in matched_ids)
            conn.execute(
                f"UPDATE chapters SET ignored = 1 WHERE id IN ({placeholders})",
                matched_ids,
            )
        return len(matched_ids)


def apply_stub_intro_ignore(
    book_id: int,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Detect and ignore leftover stubbed-book intro/preview chapters for a book."""
    with db_session(db_path) as conn:
        book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            raise ValueError(f"Book {book_id} not found.")
        book = dict(book_row)
        rows = conn.execute(
            "SELECT * FROM chapters WHERE book_id = ? ORDER BY chapter_order ASC, id ASC",
            (book_id,),
        ).fetchall()
        chapters = [dict(r) for r in rows]

        # Backfill volume_title in memory if needed for stub detection
        if chapters and not any((c.get("volume_title") or "").strip() for c in chapters):
            inferred = infer_volumes_from_titles([c.get("title") or "" for c in chapters])
            for c, vt in zip(chapters, inferred):
                c["volume_title"] = vt

        detected = detect_stub_intro_chapters(book, chapters)
        target_ids = detected["chapter_ids"]
        if not target_ids:
            return {"ignored_count": 0, "reason": ""}

        placeholders = ",".join("?" for _ in target_ids)
        cur = conn.execute(
            f"UPDATE chapters SET ignored = 1 WHERE book_id = ? AND ignored = 0 AND id IN ({placeholders})",
            [book_id, *target_ids],
        )
        return {"ignored_count": cur.rowcount, "reason": detected["reason"]}


def _parse_int_opt(settings: Dict[str, str], key: str) -> Optional[int]:
    raw = str(settings.get(key) or "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _chapter_in_range(
    chapter_order: int,
    range_start: Optional[int],
    range_end: Optional[int],
) -> bool:
    if range_start is not None and chapter_order < range_start:
        return False
    if range_end is not None and chapter_order > range_end:
        return False
    return True


def merge_remote_chapters(
    book_id: int,
    remote_chapters: List[Any],
    db_path: Optional[Path] = None,
    auto_ignore_patterns: Optional[List[re.Pattern]] = None,
) -> Dict[str, int]:
    """
    Stub-safe chapter merge:
    - Existing chapters are NEVER deleted if they disappear from the site (e.g. Amazon KU stubbing).
      Instead they are marked `removed_upstream = 1` and preserved in the DB and EPUB.
    - Existing chapters already in DB (downloaded or ignored) are matched by remote_id or source_url.
    - New chapters are inserted with chapter_order continuing after existing chapters so archived
      early chapters keep their original reading order.
    - If `auto_ignore_patterns` is provided, newly inserted chapters matching any pattern are marked ignored.
    """
    now = utc_now_iso()
    added_count = 0
    auto_ignored_count = 0
    removed_upstream_count = 0

    with db_session(db_path) as conn:
        existing_rows = conn.execute(
            "SELECT * FROM chapters WHERE book_id = ? ORDER BY chapter_order ASC, id ASC",
            (book_id,),
        ).fetchall()

        by_url: Dict[str, Any] = {}
        by_remote_id: Dict[str, Any] = {}
        max_order = 0

        for row in existing_rows:
            by_url[row["source_url"]] = row
            if row["remote_id"]:
                by_remote_id[row["remote_id"]] = row
            if row["chapter_order"] > max_order:
                max_order = row["chapter_order"]

        seen_existing_ids = set()

        # If parser didn't attach explicit volume_title (e.g. non-RR site), try title-based inference
        inferred_vols: List[str] = []
        if remote_chapters and not any(getattr(r, "volume_title", "") for r in remote_chapters):
            inferred_vols = infer_volumes_from_titles([getattr(r, "title", "") for r in remote_chapters])

        for ref_idx, ref in enumerate(remote_chapters):
            ref_vol = getattr(ref, "volume_title", "") or (
                inferred_vols[ref_idx] if ref_idx < len(inferred_vols) else ""
            )
            existing = None
            if ref.remote_id and ref.remote_id in by_remote_id:
                existing = by_remote_id[ref.remote_id]
            elif ref.source_url in by_url:
                existing = by_url[ref.source_url]

            if existing is not None:
                seen_existing_ids.add(existing["id"])
                # Update metadata if chapter reappeared or URL slug changed,
                # while keeping downloaded content & ignored status intact.
                conn.execute(
                    """
                    UPDATE chapters
                    SET title = ?, source_url = ?, remote_id = ?,
                        volume_title = CASE WHEN ? != '' THEN ? ELSE volume_title END,
                        published_at = CASE WHEN ? != '' THEN ? ELSE published_at END,
                        removed_upstream = 0
                    WHERE id = ?
                    """,
                    (
                        ref.title or existing["title"],
                        ref.source_url,
                        ref.remote_id or existing["remote_id"],
                        ref_vol,
                        ref_vol,
                        ref.published_at,
                        ref.published_at,
                        existing["id"],
                    ),
                )
            else:
                max_order += 1
                should_ignore = (
                    1
                    if auto_ignore_patterns and matches_auto_ignore(ref.title, auto_ignore_patterns)
                    else 0
                )
                if should_ignore:
                    auto_ignored_count += 1
                conn.execute(
                    """
                    INSERT INTO chapters (
                        book_id, remote_id, source_url, title, volume_title, chapter_order,
                        ignored, published_at, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        book_id,
                        ref.remote_id,
                        ref.source_url,
                        ref.title,
                        ref_vol,
                        max_order,
                        should_ignore,
                        ref.published_at,
                        now,
                    ),
                )
                added_count += 1

        # Mark any previously known chapters missing from remote TOC as removed_upstream = 1
        # (NEVER delete them — this protects against Amazon KU stubbing!)
        for row in existing_rows:
            if row["id"] not in seen_existing_ids:
                if row["removed_upstream"] == 0:
                    conn.execute(
                        "UPDATE chapters SET removed_upstream = 1 WHERE id = ?",
                        (row["id"],),
                    )
                    removed_upstream_count += 1

    return {
        "added": added_count,
        "auto_ignored": auto_ignored_count,
        "newly_removed_upstream": removed_upstream_count,
    }


def _bool_opt(settings: Dict[str, str], key: str, default: bool = False) -> bool:
    val = settings.get(key)
    if val is None or val == "":
        return default
    return str(val).lower() == "true"


def _build_cleaner_options(effective: Dict[str, str]) -> Dict[str, Any]:
    return {
        "remove_site_spam": _bool_opt(effective, "remove_site_spam", True),
        "site_spam_terms": effective.get("site_spam_terms", ""),
        "remove_hyperlinks": _bool_opt(effective, "remove_hyperlinks", False),
        "remove_empty_paragraphs": _bool_opt(effective, "remove_empty_paragraphs", True),
        "remove_duplicate_chapter_title": _bool_opt(effective, "remove_duplicate_chapter_title", True),
        "skip_images": _bool_opt(effective, "skip_images", False),
        "custom_remove_selectors": effective.get("custom_remove_selectors", ""),
        "custom_regex_removals": effective.get("custom_regex_removals", ""),
    }


def rebuild_book_epub(
    book_id: int,
    db_path: Optional[Path] = None,
    reclean: bool = False,
    force_rewrite: bool = False,
) -> Optional[Path]:
    """Rebuild the EPUB for a book from all downloaded, non-ignored chapters."""
    global_settings = get_all_settings(db_path)

    with db_session(db_path) as conn:
        book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            return None
        book = dict(book_row)
        effective = get_effective_book_settings(book, global_settings)

        chapter_rows = conn.execute(
            """
            SELECT * FROM chapters
            WHERE book_id = ? AND downloaded = 1 AND ignored = 0
            ORDER BY chapter_order ASC, id ASC
            """,
            (book_id,),
        ).fetchall()
        range_start = _parse_int_opt(effective, "chapter_range_start")
        range_end = _parse_int_opt(effective, "chapter_range_end")
        chapters = [
            dict(r)
            for r in chapter_rows
            if _chapter_in_range(r["chapter_order"], range_start, range_end)
        ]

        if reclean and chapters:
            cleaner_opts = _build_cleaner_options(effective)
            for ch in chapters:
                source_html = ch.get("raw_html") or ch.get("content_html") or ""
                cleaned_html, wc = clean_chapter_html(
                    source_html,
                    chapter_title=ch.get("title") or "",
                    options=cleaner_opts,
                )
                ch["content_html"] = cleaned_html
                ch["word_count"] = wc
                conn.execute(
                    "UPDATE chapters SET content_html = ?, word_count = ? WHERE id = ?",
                    (cleaned_html, wc, ch["id"]),
                )

    if not chapters:
        return None

    output_dir = effective["output_dir"]
    layout = effective.get("output_layout", "flat")
    split_by_book = _bool_opt(effective, "split_by_book", False)
    if split_by_book and not any((c.get("volume_title") or "").strip() for c in chapters):
        inferred = infer_volumes_from_titles([c.get("title") or "" for c in chapters])
        for c, vt in zip(chapters, inferred):
            c["volume_title"] = vt

    epub_options = {
        "custom_filename": effective.get("custom_filename", ""),
        "include_info_page": _bool_opt(effective, "include_info_page", True),
        "include_cover": _bool_opt(effective, "include_cover", True),
        "epub_language": effective.get("epub_language", "en"),
        "custom_css": effective.get("custom_css", ""),
        "split_every_n_chapters": _parse_int_opt(effective, "split_every_n_chapters") or 0,
        "split_by_book": split_by_book,
    }

    epub_paths = build_epubs(
        book,
        chapters,
        output_dir=output_dir,
        layout=layout,
        epub_options=epub_options,
        force_rewrite=force_rewrite,
    )
    epub_path = epub_paths[0]

    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE books SET epub_path = ?, last_updated_at = ? WHERE id = ?",
            (str(epub_path), utc_now_iso(), book_id),
        )

    return epub_path


def _make_paced_toc_fetcher(client: httpx.AsyncClient, delay_ms: int):
    """Wrap fetch_html with polite request_delay_ms pacing between paginated TOC requests."""
    delay_sec = max(0.0, delay_ms / 1000.0)

    async def _paced_fetch(target_url: str) -> Tuple[int, str]:
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        return await fetch_html(client, target_url)

    return _paced_fetch


async def add_book_from_url(
    url: str,
    auto_sync: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Add a book. All page/TOC fetches share one FlareSolverr browser session (destroyed afterwards)."""
    apply_flaresolverr_setting(get_all_settings(db_path))
    async with flaresolverr.run_scope("add-book"):
        return await _add_book_from_url_impl(url, auto_sync=auto_sync, db_path=db_path)


async def _add_book_from_url_impl(
    url: str,
    auto_sync: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch book metadata from URL, insert into DB (or return error if duplicate/unsupported)."""
    parser = registry.get_parser_for_url(url)
    if parser is None:
        host = urlparse(url).hostname or url
        raise ValueError(
            f"Unsupported site '{host}'. Currently active parsers: "
            + ", ".join(s["site_name"] for s in registry.list_supported_sites())
        )

    normalized_url = parser.normalize_url(url)

    with db_session(db_path) as conn:
        existing = conn.execute(
            "SELECT id, title FROM books WHERE source_url = ?", (normalized_url,)
        ).fetchone()
        if existing:
            raise ValueError(
                f"Book '{existing['title']}' is already in your library (ID {existing['id']})."
            )

    settings = get_all_settings(db_path)
    headers = _build_headers(settings["user_agent"])
    apply_flaresolverr_setting(settings)

    async with httpx.AsyncClient(headers=headers, timeout=30.0) as client:
        status, html_text = await fetch_html(client, normalized_url)
        parser.check_bot_protection(html_text, status)
        if status >= 400:
            raise RuntimeError(f"Failed to fetch book page (HTTP {status}).")

        try:
            toc_delay_ms = max(0, int(settings.get("request_delay_ms", "1200")))
        except ValueError:
            toc_delay_ms = 1200

        meta = parser.parse_book_page(html_text, normalized_url)
        extra_chapters = await parser.fetch_additional_chapters(
            html_text,
            normalized_url,
            _make_paced_toc_fetcher(client, toc_delay_ms),
        )
        if extra_chapters:
            meta.chapters = extra_chapters

        now = utc_now_iso()
        with db_session(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO books (
                    source_url, site_name, title, author, description, tags,
                    cover_url, auto_sync, status, last_checked_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'idle', ?, ?)
                """,
                (
                    meta.source_url,
                    meta.site_name,
                    meta.title,
                    meta.author,
                    meta.description,
                    ", ".join(meta.tags),
                    meta.cover_url,
                    1 if auto_sync else 0,
                    now,
                    now,
                ),
            )
            book_id = cur.lastrowid

        cover_path = await download_cover(client, book_id, meta.cover_url)
        if cover_path:
            with db_session(db_path) as conn:
                conn.execute(
                    "UPDATE books SET cover_path = ? WHERE id = ?",
                    (cover_path, book_id),
                )

    auto_patterns = (
        compile_auto_ignore_patterns(settings.get("auto_ignore_patterns", ""))
        if _bool_opt(settings, "auto_ignore_enabled", False)
        else None
    )
    merge_stats = merge_remote_chapters(
        book_id,
        meta.chapters,
        db_path=db_path,
        auto_ignore_patterns=auto_patterns,
    )
    extra_msg = (
        f", {merge_stats['auto_ignored']} auto-ignored"
        if merge_stats.get("auto_ignored")
        else ""
    )
    add_log(
        f"Added '{meta.title}' by {meta.author} ({merge_stats['added']} chapters found{extra_msg}).",
        level="info",
        book_id=book_id,
        db_path=db_path,
    )

    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        return dict(row)


def write_diagnostic_error_log(
    book: Dict[str, Any],
    parser: Any,
    effective_settings: Dict[str, str],
    error_message: str,
    retry_attempt: int,
    max_attempts: int,
    failed_chapter: Optional[Dict[str, Any]] = None,
    http_status: Optional[int] = None,
    html_snippet: str = "",
    tb_text: str = "",
    db_path: Optional[Path] = None,
    logs_dir: Optional[Path] = None,
) -> Path:
    """
    Dump a comprehensive, downloadable plain-text diagnostic log file when a sync
    cannot progress past a single chapter (or book page) after retries.
    """
    out_dir = logs_dir or ERROR_LOGS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    log_path = out_dir / f"book_{book['id']}_{ts}.log"

    recent_logs = get_logs(limit=30, book_id=book["id"], db_path=db_path)
    safe_settings = {
        k: v for k, v in effective_settings.items() if k not in ("flaresolverr_url",)
    }

    lines = [
        "=== NovelSync Diagnostic Troubleshooting Log ===",
        f"Generated At (UTC): {utc_now_iso()}",
        f"Book ID:            {book['id']}",
        f"Book Title:         {book.get('title', '')}",
        f"Author:             {book.get('author', '')}",
        f"Source URL:         {book.get('source_url', '')}",
        f"Site / Parser:      {getattr(parser, 'site_name', 'Unknown')} ({type(parser).__name__ if parser else 'None'})",
        f"Retry Attempts:     {retry_attempt} / {max_attempts}",
        "",
        "--- Failure Summary ---",
        f"Error:              {error_message}",
        f"HTTP Status:        {http_status if http_status is not None else 'N/A'}",
    ]

    if failed_chapter:
        lines.extend(
            [
                "",
                "--- Stuck Chapter ---",
                f"Chapter Order #:    {failed_chapter.get('chapter_order', '')}",
                f"Chapter DB ID:      {failed_chapter.get('id', '')}",
                f"Chapter Title:      {failed_chapter.get('title', '')}",
                f"Chapter URL:        {failed_chapter.get('source_url', '')}",
            ]
        )

    parser_cfg = getattr(parser, "config", None)
    if isinstance(parser_cfg, dict):
        lines.extend(
            [
                "",
                "--- Custom Parser JSON Config ---",
                json.dumps(parser_cfg, indent=2),
            ]
        )

    lines.extend(
        [
            "",
            "--- Effective Book Settings ---",
            json.dumps(safe_settings, indent=2),
        ]
    )

    if tb_text.strip():
        lines.extend(["", "--- Python Traceback ---", tb_text.strip()])

    if recent_logs:
        lines.append("")
        lines.append("--- Recent Book Activity Logs ---")
        for entry in recent_logs:
            lines.append(
                f"[{entry.get('created_at', '')}] [{entry.get('level', 'info').upper()}] {entry.get('message', '')}"
            )

    if html_snippet:
        lines.extend(
            [
                "",
                f"--- Failing Page HTML Snapshot (first {min(len(html_snippet), 12000)} of {len(html_snippet)} chars) ---",
                html_snippet[:12000],
            ]
        )

    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Keep only the 50 most recent diagnostic log files
    try:
        all_files = sorted(out_dir.glob("book_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in all_files[50:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass

    return log_path


def _schedule_book_retry(
    book_id: int,
    next_attempt: int,
    max_attempts: int,
    delay_minutes: int,
    db_path: Optional[Path] = None,
) -> str:
    run_at = (datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    async def _delayed() -> None:
        try:
            await asyncio.sleep(delay_minutes * 60)
            await sync_book(
                book_id,
                db_path=db_path,
                retry_attempt=next_attempt,
                schedule_retries=True,
            )
        except asyncio.CancelledError:
            return

    task = asyncio.create_task(_delayed())
    sync_progress.set_retry(
        book_id=book_id,
        attempt=next_attempt,
        max_attempts=max_attempts,
        delay_minutes=delay_minutes,
        run_at_iso=run_at,
        task=task,
    )
    return run_at


async def sync_book(
    book_id: int,
    db_path: Optional[Path] = None,
    retry_attempt: int = 0,
    schedule_retries: bool = True,
    error_logs_dir: Optional[Path] = None,
    is_manual: bool = True,
) -> Dict[str, Any]:
    """
    Check a book for new chapters, preserve any upstream-removed chapters,
    download new non-ignored chapters, and rebuild the EPUB if anything changed.
    Automatically schedules retries on failure (when enabled) and dumps a
    downloadable diagnostic log file if unable to progress past a chapter.
    """
    lock = sync_progress.get_lock(book_id)
    if lock.locked():
        return {"status": "already_running", "book_id": book_id}

    sync_progress.cancel_retry(book_id)
    sync_progress.clear_cancel(book_id)
    sync_progress.clear_pause(book_id)

    async with lock:
        global_lock = sync_progress.get_global_lock()
        if global_lock.locked():
            with db_session(db_path) as conn:
                conn.execute("UPDATE books SET status = 'syncing' WHERE id = ?", (book_id,))
            sync_progress.set_progress(
                book_id,
                "queued",
                0,
                0,
                "Queued — waiting for current sync to finish...",
                is_manual=is_manual,
            )

        async with global_lock:
            if await sync_progress.wait_if_paused(book_id, is_manual=is_manual) or sync_progress.is_cancelled(book_id):
                with db_session(db_path) as conn:
                    conn.execute("UPDATE books SET status = 'idle' WHERE id = ?", (book_id,))
                sync_progress.clear(book_id)
                sync_progress.clear_cancel(book_id)
                sync_progress.clear_pause(book_id)
                return {"status": "cancelled", "book_id": book_id, "downloaded": 0}
            apply_flaresolverr_setting(get_all_settings(db_path))
            if flaresolverr.enabled:
                await flaresolverr.health_check()
            # One FlareSolverr browser session per sync run, always destroyed afterwards.
            async with flaresolverr.run_scope(f"sync-book-{book_id}"):
                return await _run_sync_book_locked(
                    book_id=book_id,
                    db_path=db_path,
                    retry_attempt=retry_attempt,
                    schedule_retries=schedule_retries,
                    error_logs_dir=error_logs_dir,
                    is_manual=is_manual,
                )


async def _run_sync_book_locked(
    book_id: int,
    db_path: Optional[Path] = None,
    retry_attempt: int = 0,
    schedule_retries: bool = True,
    error_logs_dir: Optional[Path] = None,
    is_manual: bool = True,
) -> Dict[str, Any]:
    if True:
        with db_session(db_path) as conn:
            book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book_row:
                raise ValueError(f"Book {book_id} not found.")
            book = dict(book_row)
            conn.execute(
                "UPDATE books SET status = 'syncing', last_error = '' WHERE id = ?",
                (book_id,),
            )

        parser = registry.get_parser_for_url(book["source_url"])
        if not parser:
            err = f"No parser found for {book['source_url']}"
            with db_session(db_path) as conn:
                conn.execute(
                    "UPDATE books SET status = 'error', last_error = ? WHERE id = ?",
                    (err, book_id),
                )
            add_log(err, level="error", book_id=book_id, db_path=db_path)
            return {"status": "error", "error": err}

        settings = get_all_settings(db_path)
        effective = get_effective_book_settings(book, settings)
        headers = _build_headers(effective["user_agent"])
        apply_flaresolverr_setting(settings)
        delay_sec = max(0.2, int(effective.get("request_delay_ms", "1200")) / 1000.0)
        retry_enabled = _bool_opt(settings, "retry_on_error", True)
        retry_delay_minutes = max(1, int(settings.get("retry_delay_minutes", "5") or "5"))
        retry_max_attempts = max(1, int(settings.get("retry_max_attempts", "3") or "3"))

        parse_options = {
            "remove_author_notes": _bool_opt(effective, "remove_author_notes", True),
            "remove_watermarks": _bool_opt(effective, "remove_watermarks", True),
        }
        cleaner_options = _build_cleaner_options(effective)
        # If a custom JSON parser defines watermark_terms, merge them into site_spam_terms
        parser_cfg = getattr(parser, "config", None)
        if isinstance(parser_cfg, dict) and parser_cfg.get("watermark_terms"):
            extra_terms = ", ".join(str(t) for t in parser_cfg["watermark_terms"] if str(t).strip())
            existing_terms = cleaner_options.get("site_spam_terms", "")
            cleaner_options["site_spam_terms"] = (
                f"{existing_terms}\n{extra_terms}".strip() if existing_terms else extra_terms
            )

        downloaded_now = 0
        failed_chapters = 0
        epub_built = False
        was_cancelled = False
        last_failed_chapter: Optional[Dict[str, Any]] = None
        last_http_status: Optional[int] = None
        last_html_snippet = ""
        last_chapter_error = ""
        last_tb = ""

        try:
            sync_progress.set_progress(book_id, "checking", 0, 0, "Checking table of contents...", is_manual=is_manual)

            async with httpx.AsyncClient(headers=headers, timeout=30.0) as client:
                status, html_text = await fetch_html(client, book["source_url"])
                last_http_status = status
                last_html_snippet = html_text or ""
                parser.check_bot_protection(html_text, status)
                if status >= 400:
                    raise RuntimeError(f"Failed to fetch book page (HTTP {status}).")

                try:
                    toc_delay_ms = max(0, int(effective.get("request_delay_ms", "1200")))
                except ValueError:
                    toc_delay_ms = 1200

                meta = parser.parse_book_page(html_text, book["source_url"])
                extra_chapters = await parser.fetch_additional_chapters(
                    html_text,
                    book["source_url"],
                    _make_paced_toc_fetcher(client, toc_delay_ms),
                )
                if extra_chapters:
                    meta.chapters = extra_chapters

                # Update metadata & cover unless user locked metadata
                if not book.get("metadata_locked"):
                    cover_path = book.get("cover_path") or ""
                    if meta.cover_url and (not cover_path or not Path(cover_path).is_file()):
                        cover_path = await download_cover(client, book_id, meta.cover_url)

                    with db_session(db_path) as conn:
                        conn.execute(
                            """
                            UPDATE books
                            SET description = CASE WHEN ? != '' THEN ? ELSE description END,
                                tags = CASE WHEN ? != '' THEN ? ELSE tags END,
                                cover_url = CASE WHEN ? != '' THEN ? ELSE cover_url END,
                                cover_path = CASE WHEN ? != '' THEN ? ELSE cover_path END,
                                last_checked_at = ?
                            WHERE id = ?
                            """,
                            (
                                meta.description,
                                meta.description,
                                ", ".join(meta.tags),
                                ", ".join(meta.tags),
                                meta.cover_url,
                                meta.cover_url,
                                cover_path,
                                cover_path,
                                utc_now_iso(),
                                book_id,
                            ),
                        )
                else:
                    with db_session(db_path) as conn:
                        conn.execute(
                            "UPDATE books SET last_checked_at = ? WHERE id = ?",
                            (utc_now_iso(), book_id),
                        )

                auto_patterns = (
                    compile_auto_ignore_patterns(effective.get("auto_ignore_patterns", ""))
                    if _bool_opt(effective, "auto_ignore_enabled", False)
                    else None
                )
                merge_stats = merge_remote_chapters(
                    book_id,
                    meta.chapters,
                    db_path=db_path,
                    auto_ignore_patterns=auto_patterns,
                )
                if merge_stats.get("auto_ignored", 0) > 0:
                    add_log(
                        f"'{book['title']}': auto-ignored {merge_stats['auto_ignored']} non-story chapter(s).",
                        level="info",
                        book_id=book_id,
                        db_path=db_path,
                    )
                if _bool_opt(effective, "ignore_stub_intro_chapters", False):
                    stub_res = apply_stub_intro_ignore(book_id, db_path=db_path)
                    if stub_res["ignored_count"] > 0:
                        add_log(
                            f"'{book['title']}': auto-ignored {stub_res['ignored_count']} stubbed intro chapter(s) ({stub_res['reason']}).",
                            level="info",
                            book_id=book_id,
                            db_path=db_path,
                        )
                if merge_stats["newly_removed_upstream"] > 0:
                    stub_msg = (
                        f"'{book['title']}': {merge_stats['newly_removed_upstream']} chapter(s) "
                        f"were removed from {parser.site_name} (likely stubbed) — kept safely in your local archive!"
                    )
                    add_log(
                        stub_msg,
                        level="warning",
                        book_id=book_id,
                        db_path=db_path,
                    )
                    await send_notification(
                        settings,
                        event="stubbed",
                        title=f"Stub Alert: {book['title']}",
                        message=stub_msg,
                        book=book,
                        db_path=db_path,
                    )

                # Fetch chapters that still need downloading (skip ignored, removed_upstream, and out-of-range)
                range_start = _parse_int_opt(effective, "chapter_range_start")
                range_end = _parse_int_opt(effective, "chapter_range_end")
                with db_session(db_path) as conn:
                    pending_rows = conn.execute(
                        """
                        SELECT * FROM chapters
                        WHERE book_id = ? AND downloaded = 0 AND ignored = 0 AND removed_upstream = 0
                        ORDER BY chapter_order ASC, id ASC
                        """,
                        (book_id,),
                    ).fetchall()
                    pending = [
                        dict(r)
                        for r in pending_rows
                        if _chapter_in_range(r["chapter_order"], range_start, range_end)
                    ]

                total_pending = len(pending)
                if total_pending > 0:
                    add_log(
                        f"'{book['title']}': downloading {total_pending} new chapter(s)...",
                        level="info",
                        book_id=book_id,
                        db_path=db_path,
                    )

                for idx, ch in enumerate(pending, start=1):
                    if await sync_progress.wait_if_paused(book_id, is_manual=is_manual):
                        was_cancelled = True
                        break
                    if sync_progress.is_cancelled(book_id):
                        was_cancelled = True
                        break
                    sync_progress.set_progress(
                        book_id,
                        "downloading",
                        idx,
                        total_pending,
                        f"Downloading ({idx}/{total_pending}): {ch['title']}",
                        is_manual=is_manual,
                    )
                    last_failed_chapter = ch
                    try:
                        ch_status, ch_html = await fetch_html(client, ch["source_url"])
                        last_http_status = ch_status
                        last_html_snippet = ch_html or ""
                        parser.check_bot_protection(ch_html, ch_status)
                        if ch_status == 404:
                            with db_session(db_path) as conn:
                                conn.execute(
                                    "UPDATE chapters SET removed_upstream = 1 WHERE id = ?",
                                    (ch["id"],),
                                )
                            continue
                        if ch_status >= 400:
                            failed_chapters += 1
                            last_chapter_error = f"HTTP {ch_status} fetching chapter '{ch['title']}'"
                            add_log(
                                last_chapter_error,
                                level="warning",
                                book_id=book_id,
                                db_path=db_path,
                            )
                            break

                        parsed_ch = parser.parse_chapter_page(
                            ch_html,
                            ch["source_url"],
                            fallback_title=ch["title"],
                            options=parse_options,
                        )
                        cleaned_html, cleaned_words = clean_chapter_html(
                            parsed_ch.content_html,
                            chapter_title=parsed_ch.title,
                            options=cleaner_options,
                        )
                        with db_session(db_path) as conn:
                            conn.execute(
                                """
                                UPDATE chapters
                                SET title = ?, content_html = ?, raw_html = ?, word_count = ?,
                                    downloaded = 1, downloaded_at = ?
                                WHERE id = ?
                                """,
                                (
                                    parsed_ch.title,
                                    cleaned_html,
                                    parsed_ch.content_html,
                                    cleaned_words,
                                    utc_now_iso(),
                                    ch["id"],
                                ),
                            )
                        downloaded_now += 1
                        last_failed_chapter = None
                    except BotProtectionError:
                        raise
                    except ParseError as exc:
                        failed_chapters += 1
                        last_chapter_error = f"Parse error on '{ch['title']}': {exc}"
                        last_tb = traceback.format_exc()
                        add_log(
                            last_chapter_error,
                            level="warning",
                            book_id=book_id,
                            db_path=db_path,
                        )
                        break

                    if idx < total_pending:
                        if sync_progress.is_cancelled(book_id):
                            was_cancelled = True
                            break
                        jitter = random.uniform(0.8, 1.3)
                        await asyncio.sleep(delay_sec * jitter)

            # Rebuild EPUB if we downloaded new chapters OR no EPUB file exists on disk yet
            # (unless 'hold_epub_updates' is enabled for this book while reading in BookOrbit)
            hold_epub = _bool_opt(effective, "hold_epub_updates", False)
            current_epub = book.get("epub_path") or ""
            need_rebuild = (not hold_epub) and (
                downloaded_now > 0
                or (not was_cancelled and (not current_epub or not Path(current_epub).is_file()))
            )
            if need_rebuild:
                sync_progress.set_progress(book_id, "building", 0, 0, "Building EPUB...")
                built_path = rebuild_book_epub(book_id, db_path=db_path, force_rewrite=False)
                epub_built = built_path is not None

            if was_cancelled:
                with db_session(db_path) as conn:
                    conn.execute(
                        "UPDATE books SET status = 'idle', last_checked_at = ? WHERE id = ?",
                        (utc_now_iso(), book_id),
                    )
                add_log(
                    f"Sync cancelled for '{book['title']}' (saved {downloaded_now} chapter(s) downloaded so far).",
                    level="warning",
                    book_id=book_id,
                    db_path=db_path,
                )
                return {
                    "status": "cancelled",
                    "book_id": book_id,
                    "downloaded": downloaded_now,
                    "epub_built": epub_built,
                }

            if failed_chapters > 0:
                raise RuntimeError(last_chapter_error or "Chapter download failed.")

            with db_session(db_path) as conn:
                conn.execute(
                    "UPDATE books SET status = 'idle', last_error = '', error_log_path = '', last_checked_at = ? WHERE id = ?",
                    (utc_now_iso(), book_id),
                )

            if downloaded_now > 0:
                if hold_epub:
                    ok_msg = (
                        f"'{book['title']}': archived {downloaded_now} new chapter(s) "
                        "(EPUB updates held while reading — click Rebuild EPUB when ready)."
                    )
                else:
                    ok_msg = f"'{book['title']}': downloaded {downloaded_now} new chapter(s) and updated EPUB."
                add_log(
                    ok_msg,
                    level="info",
                    book_id=book_id,
                    db_path=db_path,
                )
                await send_notification(
                    settings,
                    event="new_chapters",
                    title=f"New Chapters: {book['title']}",
                    message=ok_msg,
                    book=book,
                    db_path=db_path,
                )
            elif epub_built:
                add_log(
                    f"'{book['title']}': up to date (EPUB verified).",
                    level="info",
                    book_id=book_id,
                    db_path=db_path,
                )
            else:
                add_log(
                    f"'{book['title']}': checked for updates — no new chapters.",
                    level="info",
                    book_id=book_id,
                    db_path=db_path,
                )

            return {
                "status": "ok",
                "book_id": book_id,
                "downloaded": downloaded_now,
                "failed": 0,
                "epub_built": epub_built,
            }

        except Exception as exc:
            err_msg = str(exc)
            tb_text = last_tb or traceback.format_exc()

            # If we made progress (downloaded_now > 0), reset attempt counter for the next failing chapter
            next_attempt = 1 if downloaded_now > 0 else retry_attempt + 1
            will_retry = (
                retry_enabled
                and schedule_retries
                and next_attempt <= retry_max_attempts
            )

            error_log_path_str = ""
            if will_retry:
                run_at = _schedule_book_retry(
                    book_id=book_id,
                    next_attempt=next_attempt,
                    max_attempts=retry_max_attempts,
                    delay_minutes=retry_delay_minutes,
                    db_path=db_path,
                )
                add_log(
                    f"Sync failed for '{book['title']}': {err_msg} — retry {next_attempt}/{retry_max_attempts} scheduled in {retry_delay_minutes} min (at {run_at}).",
                    level="warning",
                    book_id=book_id,
                    db_path=db_path,
                )
            else:
                # Unable to progress past a chapter (or retries disabled/exhausted) -> dump diagnostic log!
                dumped = write_diagnostic_error_log(
                    book=book,
                    parser=parser,
                    effective_settings=effective,
                    error_message=err_msg,
                    retry_attempt=retry_attempt,
                    max_attempts=retry_max_attempts if retry_enabled else 0,
                    failed_chapter=last_failed_chapter,
                    http_status=last_http_status,
                    html_snippet=last_html_snippet,
                    tb_text=tb_text,
                    db_path=db_path,
                    logs_dir=error_logs_dir,
                )
                error_log_path_str = str(dumped)
                stuck_label = (
                    f" (stuck on '{last_failed_chapter['title']}')"
                    if last_failed_chapter
                    else ""
                )
                add_log(
                    f"Sync failed for '{book['title']}'{stuck_label}: {err_msg}. "
                    f"Diagnostic log dumped ({dumped.name}) — download it from the book page or Activity Logs.",
                    level="error",
                    book_id=book_id,
                    db_path=db_path,
                )
                await send_notification(
                    settings,
                    event="error",
                    title=f"Sync Failed: {book['title']}",
                    message=f"Sync failed{stuck_label}: {err_msg} (diagnostic log: {dumped.name})",
                    book=book,
                    db_path=db_path,
                )

            with db_session(db_path) as conn:
                conn.execute(
                    """
                    UPDATE books
                    SET status = 'error', last_error = ?, error_log_path = ?, last_checked_at = ?
                    WHERE id = ?
                    """,
                    (err_msg, error_log_path_str, utc_now_iso(), book_id),
                )

            return {
                "status": "error",
                "book_id": book_id,
                "downloaded": downloaded_now,
                "error": err_msg,
                "retry_scheduled": will_retry,
                "error_log_path": error_log_path_str,
            }
        finally:
            sync_progress.clear(book_id)
            sync_progress.clear_cancel(book_id)
            sync_progress.clear_pause(book_id)


async def refetch_chapters(
    book_id: int,
    chapter_ids: List[int],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Re-download specific chapter(s) for a book, update raw/cleaned HTML, and rebuild EPUB."""
    if not chapter_ids:
        return {"status": "ok", "refetched": 0, "failed": 0}

    lock = sync_progress.get_lock(book_id)
    if lock.locked():
        return {"status": "already_running", "book_id": book_id}

    sync_progress.clear_cancel(book_id)

    async with lock:
        global_lock = sync_progress.get_global_lock()
        if global_lock.locked():
            sync_progress.set_progress(
                book_id,
                "queued",
                0,
                0,
                "Queued — waiting for current sync to finish...",
            )

        async with global_lock:
            if sync_progress.is_cancelled(book_id):
                sync_progress.clear(book_id)
                sync_progress.clear_cancel(book_id)
                return {"status": "cancelled", "book_id": book_id, "refetched": 0, "failed": 0}
            apply_flaresolverr_setting(get_all_settings(db_path))
            async with flaresolverr.run_scope(f"refetch-book-{book_id}"):
                return await _run_refetch_chapters_locked(book_id, chapter_ids, db_path=db_path)


async def _run_refetch_chapters_locked(
    book_id: int,
    chapter_ids: List[int],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    if True:
        with db_session(db_path) as conn:
            book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book_row:
                raise ValueError(f"Book {book_id} not found.")
            book = dict(book_row)
            placeholders = ",".join("?" for _ in chapter_ids)
            ch_rows = conn.execute(
                f"SELECT * FROM chapters WHERE book_id = ? AND id IN ({placeholders}) ORDER BY chapter_order ASC",
                [book_id, *chapter_ids],
            ).fetchall()
            targets = [dict(r) for r in ch_rows]
            if not targets:
                return {"status": "ok", "refetched": 0, "failed": 0}
            conn.execute("UPDATE books SET status = 'syncing' WHERE id = ?", (book_id,))

        parser = registry.get_parser_for_url(book["source_url"])
        if not parser:
            with db_session(db_path) as conn:
                conn.execute("UPDATE books SET status = 'idle' WHERE id = ?", (book_id,))
            return {"status": "error", "error": f"No parser found for {book['source_url']}"}

        settings = get_all_settings(db_path)
        effective = get_effective_book_settings(book, settings)
        headers = _build_headers(effective["user_agent"])
        apply_flaresolverr_setting(settings)
        delay_sec = max(0.2, int(effective.get("request_delay_ms", "1200")) / 1000.0)
        parse_options = {
            "remove_author_notes": _bool_opt(effective, "remove_author_notes", True),
            "remove_watermarks": _bool_opt(effective, "remove_watermarks", True),
        }
        cleaner_options = _build_cleaner_options(effective)
        parser_cfg = getattr(parser, "config", None)
        if isinstance(parser_cfg, dict) and parser_cfg.get("watermark_terms"):
            extra_terms = ", ".join(str(t) for t in parser_cfg["watermark_terms"] if str(t).strip())
            existing_terms = cleaner_options.get("site_spam_terms", "")
            cleaner_options["site_spam_terms"] = (
                f"{existing_terms}\n{extra_terms}".strip() if existing_terms else extra_terms
            )

        refetched = 0
        failed = 0
        total = len(targets)

        try:
            async with httpx.AsyncClient(headers=headers, timeout=30.0) as client:
                for idx, ch in enumerate(targets, start=1):
                    if sync_progress.is_cancelled(book_id):
                        break
                    sync_progress.set_progress(
                        book_id,
                        "downloading",
                        idx,
                        total,
                        f"Re-fetching ({idx}/{total}): {ch['title']}",
                    )
                    try:
                        ch_status, ch_html = await fetch_html(client, ch["source_url"])
                        parser.check_bot_protection(ch_html, ch_status)
                        if ch_status >= 400:
                            failed += 1
                            add_log(
                                f"Re-fetch failed for '{ch['title']}': HTTP {ch_status}",
                                level="warning",
                                book_id=book_id,
                                db_path=db_path,
                            )
                            continue

                        parsed_ch = parser.parse_chapter_page(
                            ch_html,
                            ch["source_url"],
                            fallback_title=ch["title"],
                            options=parse_options,
                        )
                        cleaned_html, cleaned_words = clean_chapter_html(
                            parsed_ch.content_html,
                            chapter_title=parsed_ch.title,
                            options=cleaner_options,
                        )
                        with db_session(db_path) as conn:
                            conn.execute(
                                """
                                UPDATE chapters
                                SET title = ?, content_html = ?, raw_html = ?, word_count = ?,
                                    downloaded = 1, removed_upstream = 0, downloaded_at = ?
                                WHERE id = ?
                                """,
                                (
                                    parsed_ch.title,
                                    cleaned_html,
                                    parsed_ch.content_html,
                                    cleaned_words,
                                    utc_now_iso(),
                                    ch["id"],
                                ),
                            )
                        refetched += 1
                    except Exception as exc:
                        failed += 1
                        add_log(
                            f"Re-fetch error on '{ch['title']}': {exc}",
                            level="warning",
                            book_id=book_id,
                            db_path=db_path,
                        )

                    if idx < total and not sync_progress.is_cancelled(book_id):
                        await asyncio.sleep(delay_sec * random.uniform(0.8, 1.2))

            if refetched > 0:
                sync_progress.set_progress(book_id, "building", 0, 0, "Rebuilding EPUB...")
                rebuild_book_epub(book_id, db_path=db_path)
                add_log(
                    f"Re-fetched {refetched} chapter(s) for '{book['title']}' and rebuilt EPUB.",
                    level="info",
                    book_id=book_id,
                    db_path=db_path,
                )

            with db_session(db_path) as conn:
                conn.execute("UPDATE books SET status = 'idle' WHERE id = ?", (book_id,))

            return {"status": "ok", "book_id": book_id, "refetched": refetched, "failed": failed}
        finally:
            sync_progress.clear(book_id)
            sync_progress.clear_cancel(book_id)
            sync_progress.clear_pause(book_id)


async def sync_all_books(
    only_auto_sync: bool = True,
    exclude_custom_schedule: bool = False,
    db_path: Optional[Path] = None,
    is_manual: bool = True,
) -> List[Dict[str, Any]]:
    sync_progress.reset_cancel_all()
    with db_session(db_path) as conn:
        if only_auto_sync:
            if exclude_custom_schedule:
                rows = conn.execute(
                    """
                    SELECT id FROM books
                    WHERE auto_sync = 1 AND completed = 0 AND (sync_time IS NULL OR sync_time = '')
                    ORDER BY id ASC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM books WHERE auto_sync = 1 AND completed = 0 ORDER BY id ASC"
                ).fetchall()
        else:
            rows = conn.execute("SELECT id FROM books WHERE completed = 0 ORDER BY id ASC").fetchall()
        book_ids = [r["id"] for r in rows]

    results = []
    for idx, bid in enumerate(book_ids):
        if is_manual:
            while sync_progress.is_manual_paused() and not sync_progress.is_cancel_all():
                await asyncio.sleep(0.2)
        if sync_progress.is_cancel_all():
            break
        if flaresolverr.enabled:
            if flaresolverr.is_paused():
                add_log(
                    f"Sync run stopped early: {flaresolverr.pause_message()}",
                    level="error",
                    db_path=db_path,
                )
                break
            if idx > 0 and flaresolverr.book_delay_seconds:
                await asyncio.sleep(flaresolverr.book_delay_seconds)  # be gentle between books
        res = await sync_book(bid, db_path=db_path, is_manual=is_manual)
        results.append(res)
    sync_progress.reset_cancel_all()
    return results


def find_and_reset_interrupted_syncs(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """
    Find any books left in status='syncing' from a container restart/crash/update,
    reset their DB status to 'idle' immediately so the UI is never stuck, and return them.
    """
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT id, title FROM books WHERE status = 'syncing' ORDER BY id ASC"
        ).fetchall()
        interrupted = [dict(r) for r in rows]
        if interrupted:
            conn.execute("UPDATE books SET status = 'idle' WHERE status = 'syncing'")
    return interrupted


async def resume_interrupted_syncs(
    interrupted: List[Dict[str, Any]],
    delay_seconds: float = 3.0,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Wait briefly for startup to finish, then sequentially resume any interrupted book syncs."""
    if not interrupted:
        return []
    titles = ", ".join(b["title"] for b in interrupted)
    add_log(
        f"Recovered {len(interrupted)} interrupted sync(s) after restart — resuming automatically: {titles}",
        level="info",
        db_path=db_path,
    )
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)
    results: List[Dict[str, Any]] = []
    for b in interrupted:
        if sync_progress.is_cancel_all():
            break
        res = await sync_book(b["id"], db_path=db_path, is_manual=True)
        results.append(res)
    return results
