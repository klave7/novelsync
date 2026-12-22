import asyncio
from datetime import datetime, timezone
import hashlib
import io
import json
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from PIL import Image
from starlette.background import BackgroundTask

from app.book_structure import (
    detect_stub_intro_chapters,
    infer_volumes_from_titles,
    resolve_chapter_volumes,
    summarize_volumes,
)
from app.cleaner import clean_chapter_html
from app.epub_builder import (
    cleanup_book_epubs,
    execute_library_cleanup,
    scan_library_cleanup,
)
from app.flaresolverr import flaresolverr
from app.config import BOOK_OVERRIDE_KEYS, COVERS_DIR, DATA_DIR, DB_PATH, ERROR_LOGS_DIR, STATIC_DIR
from app.database import (
    add_log,
    db_session,
    delete_custom_parser,
    get_all_settings,
    get_connection,
    get_effective_book_settings,
    get_logs,
    get_setting,
    init_db,
    list_custom_parsers,
    parse_book_overrides,
    update_settings,
    upsert_custom_parser,
    utc_now_iso,
)
from app.epub_importer import (
    commit_epub_import,
    get_staged_epub_path,
    preview_epub_import,
    stage_uploaded_epub,
)
from app.models import (
    AddBookRequest,
    BackupImportRequest,
    BulkChapterIgnoreRequest,
    ChapterIgnoreRequest,
    CleanLibraryRequest,
    CustomParserImportRequest,
    ImportEpubCommitRequest,
    RefetchChaptersRequest,
    TestCleanerRequest,
    UpdateBookRequest,
    UpdateSettingsRequest,
)
from app.notifier import send_test_notification
from app.parsers import BotProtectionError, ParseError, registry
from app.scheduler import sync_scheduler
from app.sync_engine import (
    add_book_from_url,
    apply_auto_ignore_to_book,
    apply_stub_intro_ignore,
    download_cover,
    find_and_reset_interrupted_syncs,
    rebuild_book_epub,
    refetch_chapters,
    resume_interrupted_syncs,
    sync_all_books,
    sync_book,
    sync_progress,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    sync_scheduler.start()
    # Destroy BookSync browser sessions orphaned by a previous run/crash (best effort, non-blocking).
    flaresolverr.configure(get_all_settings())
    cleanup_task = asyncio.create_task(flaresolverr.cleanup_stale_sessions())
    interrupted = find_and_reset_interrupted_syncs()
    recovery_task = (
        asyncio.create_task(resume_interrupted_syncs(interrupted, delay_seconds=3.0))
        if interrupted
        else None
    )
    yield
    sync_scheduler.shutdown()
    if recovery_task is not None:
        recovery_task.cancel()
    cleanup_task.cancel()
    await flaresolverr.shutdown()


app = FastAPI(title="NovelSync", version="1.0.0", lifespan=lifespan)


def _enrich_book(conn, row) -> Dict[str, Any]:
    book = dict(row)
    stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_chapters,
            SUM(CASE WHEN downloaded = 1 THEN 1 ELSE 0 END) AS downloaded_chapters,
            SUM(CASE WHEN ignored = 1 THEN 1 ELSE 0 END) AS ignored_chapters,
            SUM(CASE WHEN removed_upstream = 1 AND downloaded = 1 THEN 1 ELSE 0 END) AS archived_chapters,
            SUM(CASE WHEN downloaded = 1 AND ignored = 0 THEN 1 ELSE 0 END) AS included_chapters,
            COALESCE(SUM(CASE WHEN downloaded = 1 AND ignored = 0 THEN word_count ELSE 0 END), 0) AS total_words
        FROM chapters
        WHERE book_id = ?
        """,
        (book["id"],),
    ).fetchone()

    book["total_chapters"] = stats["total_chapters"] or 0
    book["downloaded_chapters"] = stats["downloaded_chapters"] or 0
    book["ignored_chapters"] = stats["ignored_chapters"] or 0
    book["archived_chapters"] = stats["archived_chapters"] or 0
    book["included_chapters"] = stats["included_chapters"] or 0
    book["total_words"] = stats["total_words"] or 0
    book["has_cover"] = bool(book.get("cover_path") and Path(book["cover_path"]).is_file())
    book["has_epub"] = bool(book.get("epub_path") and Path(book["epub_path"]).is_file())
    book["has_error_log"] = bool(book.get("error_log_path") and Path(book["error_log_path"]).is_file())
    book["progress"] = sync_progress.get(book["id"])
    book["pending_retry"] = sync_progress.get_retry(book["id"])
    book["book_settings"] = parse_book_overrides(book.get("settings_json"))
    book["effective_settings"] = get_effective_book_settings(book)
    book["hold_epub_updates"] = str(book["effective_settings"].get("hold_epub_updates", "false")).lower() == "true"
    book["next_sync_at"] = sync_scheduler.next_run_time_for_book(
        book["id"],
        auto_sync=bool(book.get("auto_sync")),
        completed=bool(book.get("completed")),
        sync_time=book.get("sync_time") or "",
    )
    ch_meta_rows = conn.execute(
        """
        SELECT id, title, volume_title, chapter_order, downloaded, ignored, removed_upstream, published_at
        FROM chapters WHERE book_id = ?
        ORDER BY chapter_order ASC, id ASC
        """,
        (book["id"],),
    ).fetchall()
    ch_meta = [dict(r) for r in ch_meta_rows]

    # Determine the latest chapter publication timestamp
    latest_pub_raw = ""
    latest_pub_dt: Optional[datetime] = None
    for c in ch_meta:
        raw_pub = (c.get("published_at") or "").strip()
        if not raw_pub:
            continue
        try:
            norm_pub = re.sub(r"\.(\d{6})\d+", r".\1", raw_pub.replace("Z", "+00:00"))
            parsed_dt = datetime.fromisoformat(norm_pub)
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
            if latest_pub_dt is None or parsed_dt > latest_pub_dt:
                latest_pub_dt = parsed_dt
                latest_pub_raw = raw_pub
        except ValueError:
            if latest_pub_dt is None:
                latest_pub_raw = raw_pub
    book["last_chapter_published_at"] = latest_pub_raw
    if ch_meta and not any((c.get("volume_title") or "").strip() for c in ch_meta):
        inferred = infer_volumes_from_titles([c.get("title") or "" for c in ch_meta])
        for c, vt in zip(ch_meta, inferred):
            c["volume_title"] = vt
    book["detected_volumes"] = summarize_volumes(ch_meta)
    stub_info = detect_stub_intro_chapters(book, ch_meta)
    book["stub_intro_chapter_ids"] = stub_info["chapter_ids"]
    book["stub_intro_count"] = len(stub_info["chapter_ids"])
    book["stub_intro_reason"] = stub_info["reason"]
    book["stub_intro_unignored_count"] = sum(
        1 for c in ch_meta if c["id"] in set(stub_info["chapter_ids"]) and not c["ignored"]
    )
    return book


# --- Books API ---


@app.get("/api/books")
def list_books() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM books ORDER BY title COLLATE NOCASE ASC").fetchall()
        return [_enrich_book(conn, r) for r in rows]


@app.post("/api/books")
async def create_book(req: AddBookRequest) -> Dict[str, Any]:
    try:
        book = await add_book_from_url(req.url, auto_sync=req.auto_sync)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except BotProtectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except (ParseError, RuntimeError) as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    if req.download_now:
        asyncio.create_task(sync_book(book["id"]))

    with db_session() as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book["id"],)).fetchone()
        return _enrich_book(conn, row)


@app.get("/api/books/{book_id}")
def get_book(book_id: int) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        return _enrich_book(conn, row)


@app.patch("/api/books/{book_id}")
async def update_book(book_id: int, req: UpdateBookRequest) -> Dict[str, Any]:
    sync_time_re = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

    with db_session() as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")

        title = req.title.strip() if req.title is not None else row["title"]
        author = req.author.strip() if req.author is not None else row["author"]
        description = req.description if req.description is not None else row["description"]
        tags = req.tags.strip() if req.tags is not None else row["tags"]
        cover_url = req.cover_url.strip() if req.cover_url is not None else row["cover_url"]
        auto_sync = (1 if req.auto_sync else 0) if req.auto_sync is not None else row["auto_sync"]
        completed = (1 if req.completed else 0) if req.completed is not None else row["completed"]

        sync_time = row["sync_time"] or ""
        if req.sync_time is not None:
            cleaned_time = req.sync_time.strip()
            if cleaned_time and not sync_time_re.match(cleaned_time):
                raise HTTPException(
                    status_code=400,
                    detail="Invalid sync_time format. Use 24-hour HH:MM (e.g. 04:30) or leave blank.",
                )
            sync_time = cleaned_time

        metadata_changed = (
            (req.title is not None and title != row["title"])
            or (req.author is not None and author != row["author"])
            or (req.description is not None and description != row["description"])
            or (req.tags is not None and tags != row["tags"])
            or (req.cover_url is not None and cover_url != row["cover_url"])
        )
        if req.metadata_locked is not None:
            metadata_locked = 1 if req.metadata_locked else 0
        elif metadata_changed:
            metadata_locked = 1
        else:
            metadata_locked = row["metadata_locked"]

        cover_url_changed = req.cover_url is not None and cover_url != (row["cover_url"] or "")
        cover_path = row["cover_path"] or ""

        overrides = parse_book_overrides(row["settings_json"])
        if req.book_settings is not None:
            for k, v in req.book_settings.items():
                if k not in BOOK_OVERRIDE_KEYS:
                    continue
                if v is None:
                    overrides.pop(k, None)
                else:
                    overrides[k] = str(v)

        schedule_changed = (
            sync_time != (row["sync_time"] or "")
            or auto_sync != row["auto_sync"]
            or completed != row["completed"]
        )

        conn.execute(
            """
            UPDATE books
            SET title = ?, author = ?, description = ?, tags = ?, cover_url = ?,
                auto_sync = ?, sync_time = ?, completed = ?, metadata_locked = ?,
                settings_json = ?
            WHERE id = ?
            """,
            (
                title,
                author,
                description,
                tags,
                cover_url,
                auto_sync,
                sync_time,
                completed,
                metadata_locked,
                json.dumps(overrides),
                book_id,
            ),
        )

    if cover_url_changed and cover_url:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                new_cover_path = await download_cover(client, book_id, cover_url)
            if new_cover_path:
                with db_session() as conn:
                    conn.execute(
                        "UPDATE books SET cover_path = ?, last_updated_at = ? WHERE id = ?",
                        (new_cover_path, utc_now_iso(), book_id),
                    )
        except Exception:
            pass

    if schedule_changed:
        sync_scheduler.reload_schedule()

    if req.book_settings and str(req.book_settings.get("ignore_stub_intro_chapters") or "").lower() == "true":
        stub_res = apply_stub_intro_ignore(book_id)
        if stub_res["ignored_count"] > 0:
            add_log(
                f"Auto-ignored {stub_res['ignored_count']} stubbed intro chapter(s) ({stub_res['reason']}).",
                level="info",
                book_id=book_id,
            )

    with db_session() as conn:
        updated = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        return _enrich_book(conn, updated)


@app.post("/api/books/{book_id}/cover")
async def upload_book_cover(book_id: int, file: UploadFile = File(...)) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id, title FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        title = row["title"]

    raw = await file.read()
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Cover image must be between 1 byte and 10 MB.")

    try:
        img = Image.open(io.BytesIO(raw))
        fmt = (img.format or "JPEG").upper()
        img.verify()
    except Exception:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image.")

    ext = ".png" if fmt == "PNG" else ".webp" if fmt == "WEBP" else ".jpg"
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    # Remove any older cover with a different extension
    for old_ext in (".jpg", ".jpeg", ".png", ".webp"):
        old_file = COVERS_DIR / f"book_{book_id}{old_ext}"
        if old_file.exists():
            old_file.unlink(missing_ok=True)
    out_path = COVERS_DIR / f"book_{book_id}{ext}"
    out_path.write_bytes(raw)

    with db_session() as conn:
        conn.execute(
            "UPDATE books SET cover_path = ?, metadata_locked = 1, last_updated_at = ? WHERE id = ?",
            (str(out_path), utc_now_iso(), book_id),
        )
        updated = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        book = _enrich_book(conn, updated)

    add_log(f"Uploaded custom cover for '{title}'.", level="info", book_id=book_id)
    return book


@app.delete("/api/books/{book_id}")
def delete_book(
    book_id: int,
    delete_epub: bool = Query(default=False),
) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        book = dict(row)
        conn.execute("DELETE FROM books WHERE id = ?", (book_id,))

    if book.get("cover_path"):
        try:
            Path(book["cover_path"]).unlink(missing_ok=True)
        except OSError:
            pass

    if delete_epub:
        cleanup_book_epubs(
            book_id,
            epub_path=book.get("epub_path") or "",
            output_dir=get_setting("output_dir") or "",
        )

    sync_scheduler.reload_schedule()
    add_log(f"Removed '{book['title']}' from library.", level="info")
    return {"deleted": True, "book_id": book_id}


@app.post("/api/books/{book_id}/sync")
async def trigger_book_sync(book_id: int) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")

    asyncio.create_task(sync_book(book_id))
    return {"started": True, "book_id": book_id}


@app.post("/api/books/{book_id}/cancel")
def cancel_book_sync(book_id: int) -> Dict[str, Any]:
    cancelled = sync_progress.request_cancel(book_id)
    return {"cancelled": cancelled, "book_id": book_id}


@app.post("/api/books/{book_id}/pause")
def pause_book_sync(book_id: int) -> Dict[str, Any]:
    paused = sync_progress.pause_book(book_id)
    return {"paused": paused, "book_id": book_id}


@app.post("/api/books/{book_id}/resume")
def resume_book_sync(book_id: int) -> Dict[str, Any]:
    resumed = sync_progress.resume_book(book_id)
    return {"resumed": resumed, "book_id": book_id}


@app.post("/api/sync-all")
async def trigger_sync_all() -> Dict[str, Any]:
    asyncio.create_task(sync_all_books(only_auto_sync=False, is_manual=True))
    return {"started": True}


@app.post("/api/sync-all/pause")
def pause_manual_syncs() -> Dict[str, Any]:
    sync_progress.pause_manual_all()
    return {"paused": True}


@app.post("/api/sync-all/resume")
def resume_manual_syncs() -> Dict[str, Any]:
    sync_progress.resume_manual_all()
    return {"paused": False}


@app.post("/api/sync-all/cancel")
def cancel_all_syncs() -> Dict[str, Any]:
    count = sync_progress.request_cancel_all()
    return {"cancelled": True, "active_jobs_signalled": count}


@app.post("/api/books/{book_id}/rebuild")
def trigger_rebuild_epub(
    book_id: int,
    reclean: bool = Query(default=False),
) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT title FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
        title = row["title"]

    path = rebuild_book_epub(book_id, reclean=reclean, force_rewrite=True)
    if path is None:
        raise HTTPException(
            status_code=400,
            detail="No downloaded, non-ignored chapters available to build an EPUB.",
        )
    action = "Re-cleaned chapters and rebuilt EPUB" if reclean else "Rebuilt EPUB"
    add_log(f"{action} for '{title}' at {path}", level="info", book_id=book_id)
    return {"rebuilt": True, "recleaned": reclean, "epub_path": str(path)}


@app.get("/api/books/{book_id}/cover")
def get_book_cover(book_id: int):
    with db_session() as conn:
        row = conn.execute("SELECT cover_path FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row or not row["cover_path"] or not Path(row["cover_path"]).is_file():
            raise HTTPException(status_code=404, detail="Cover not found")
        return FileResponse(row["cover_path"])


@app.get("/api/books/{book_id}/epub")
def download_book_epub(book_id: int):
    with db_session() as conn:
        row = conn.execute("SELECT epub_path, title FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row or not row["epub_path"] or not Path(row["epub_path"]).is_file():
            raise HTTPException(status_code=404, detail="EPUB file not generated yet")
        epub_file = Path(row["epub_path"])
        return FileResponse(
            str(epub_file),
            media_type="application/epub+zip",
            filename=epub_file.name,
        )


@app.post("/api/books/{book_id}/import-epub/preview")
async def preview_import_epub(book_id: int, file: UploadFile = File(...)) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")

    filename = file.filename or "upload.epub"
    if not filename.lower().endswith(".epub"):
        raise HTTPException(status_code=400, detail="Please upload a valid .epub file.")

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded EPUB file is empty.")
    if len(raw) > 100 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="EPUB file too large (max 100 MB).")

    token, staged_path = stage_uploaded_epub(raw, filename=filename)
    try:
        result = preview_epub_import(book_id, staged_path, filename=filename)
    except Exception as exc:
        staged_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not read EPUB: {exc}")

    result["import_token"] = token
    return result


@app.post("/api/books/{book_id}/import-epub/commit")
def commit_import_epub(book_id: int, req: ImportEpubCommitRequest) -> Dict[str, Any]:
    staged_path = get_staged_epub_path(req.import_token)
    if staged_path is None:
        raise HTTPException(
            status_code=400,
            detail="Import session expired or not found. Please re-upload the EPUB.",
        )

    try:
        result = commit_epub_import(
            book_id=book_id,
            epub_path=staged_path,
            selected_indices=req.selected_indices,
            placement=req.placement,
            volume_label=req.volume_label,
            overwrite_existing=req.overwrite_existing,
            filename=req.filename,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to import EPUB: {exc}")
    finally:
        staged_path.unlink(missing_ok=True)

    rebuilt_path = ""
    if req.rebuild_epub and (result["inserted"] > 0 or result["filled"] > 0 or result["overwritten"] > 0):
        path = rebuild_book_epub(book_id, force_rewrite=True)
        if path:
            rebuilt_path = str(path)

    result["epub_path"] = rebuilt_path
    return result


@app.get("/api/books/{book_id}/error-log")
def download_book_error_log(book_id: int):
    with db_session() as conn:
        row = conn.execute(
            "SELECT error_log_path, title FROM books WHERE id = ?", (book_id,)
        ).fetchone()
        if not row or not row["error_log_path"] or not Path(row["error_log_path"]).is_file():
            raise HTTPException(status_code=404, detail="No diagnostic error log available for this book")
        log_file = Path(row["error_log_path"])
        return FileResponse(
            str(log_file),
            media_type="text/plain; charset=utf-8",
            filename=log_file.name,
        )


@app.get("/api/error-logs")
def list_error_logs() -> List[Dict[str, Any]]:
    if not ERROR_LOGS_DIR.is_dir():
        return []
    files = sorted(
        ERROR_LOGS_DIR.glob("book_*.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    items: List[Dict[str, Any]] = []
    for p in files[:50]:
        st = p.stat()
        items.append(
            {
                "filename": p.name,
                "size_bytes": st.st_size,
                "modified_ts": st.st_mtime,
            }
        )
    return items


@app.get("/api/error-logs/{filename}")
def download_error_log_by_name(filename: str):
    # Prevent path traversal — only allow plain filenames inside ERROR_LOGS_DIR
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".log"):
        raise HTTPException(status_code=400, detail="Invalid log filename")
    target = (ERROR_LOGS_DIR / filename).resolve()
    if target.parent != ERROR_LOGS_DIR.resolve() or not target.is_file():
        raise HTTPException(status_code=404, detail="Error log file not found")
    return FileResponse(
        str(target),
        media_type="text/plain; charset=utf-8",
        filename=target.name,
    )


# --- Chapters API ---


@app.get("/api/books/{book_id}/chapters")
def list_chapters(
    book_id: int,
    search: str = Query(default=""),
    filter_by: str = Query(default="all"),  # all | included | ignored | archived | pending
) -> List[Dict[str, Any]]:
    with db_session() as conn:
        book_row = conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            raise HTTPException(status_code=404, detail="Book not found")

        query = (
            "SELECT id, book_id, remote_id, source_url, title, volume_title, chapter_order, "
            "word_count, downloaded, ignored, removed_upstream, published_at, downloaded_at "
            "FROM chapters WHERE book_id = ?"
        )
        params: List[Any] = [book_id]

        if search.strip():
            query += " AND title LIKE ?"
            params.append(f"%{search.strip()}%")

        if filter_by == "included":
            query += " AND downloaded = 1 AND ignored = 0"
        elif filter_by == "ignored":
            query += " AND ignored = 1"
        elif filter_by == "archived":
            query += " AND removed_upstream = 1"
        elif filter_by == "pending":
            query += " AND downloaded = 0 AND ignored = 0"

        query += " ORDER BY chapter_order ASC, id ASC"
        rows = conn.execute(query, params).fetchall()
        chapters_out = [dict(r) for r in rows]

        # Resolve effective volume/book labels across the full ordered chapter list
        # so badges match Split by Book (e.g. implicit Book 1 before Book 2, or Book 8/Ongoing).
        if chapters_out:
            all_rows = conn.execute(
                "SELECT id, title, volume_title FROM chapters WHERE book_id = ? "
                "ORDER BY chapter_order ASC, id ASC",
                (book_id,),
            ).fetchall()
            all_meta = [dict(r) for r in all_rows]
            resolved_vols = resolve_chapter_volumes(all_meta)
            vol_by_id = {m["id"]: vt for m, vt in zip(all_meta, resolved_vols)}
            for ch in chapters_out:
                if ch["id"] in vol_by_id:
                    ch["volume_title"] = vol_by_id[ch["id"]]

        return chapters_out


@app.get("/api/books/{book_id}/chapters/{chapter_id}")
def get_chapter_content(book_id: int, chapter_id: int) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM chapters WHERE id = ? AND book_id = ?",
            (chapter_id, book_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Chapter not found")
        return dict(row)


@app.patch("/api/books/{book_id}/chapters/{chapter_id}")
def set_chapter_ignored(
    book_id: int,
    chapter_id: int,
    req: ChapterIgnoreRequest,
) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM chapters WHERE id = ? AND book_id = ?",
            (chapter_id, book_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Chapter not found")

        conn.execute(
            "UPDATE chapters SET ignored = ? WHERE id = ?",
            (1 if req.ignored else 0, chapter_id),
        )

    rebuilt = False
    if get_setting("auto_rebuild_on_ignore").lower() == "true":
        rebuilt = rebuild_book_epub(book_id) is not None

    return {"id": chapter_id, "ignored": req.ignored, "epub_rebuilt": rebuilt}


@app.post("/api/books/{book_id}/chapters/bulk-ignore")
def bulk_set_chapters_ignored(
    book_id: int,
    req: BulkChapterIgnoreRequest,
) -> Dict[str, Any]:
    if not req.chapter_ids:
        return {"updated": 0, "epub_rebuilt": False}

    placeholders = ",".join("?" for _ in req.chapter_ids)
    with db_session() as conn:
        cur = conn.execute(
            f"UPDATE chapters SET ignored = ? WHERE book_id = ? AND id IN ({placeholders})",
            [1 if req.ignored else 0, book_id, *req.chapter_ids],
        )
        updated = cur.rowcount

    rebuilt = False
    if updated > 0 and get_setting("auto_rebuild_on_ignore").lower() == "true":
        rebuilt = rebuild_book_epub(book_id) is not None

    return {"updated": updated, "ignored": req.ignored, "epub_rebuilt": rebuilt}


@app.post("/api/books/{book_id}/chapters/refetch")
async def trigger_refetch_chapters(
    book_id: int,
    req: RefetchChaptersRequest,
) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Book not found")
    if not req.chapter_ids:
        raise HTTPException(status_code=400, detail="No chapter IDs provided.")
    asyncio.create_task(refetch_chapters(book_id, req.chapter_ids))
    return {"started": True, "book_id": book_id, "count": len(req.chapter_ids)}


@app.post("/api/books/{book_id}/chapters/apply-auto-ignore")
def trigger_apply_auto_ignore(book_id: int) -> Dict[str, Any]:
    try:
        ignored_count = apply_auto_ignore_to_book(book_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    rebuilt = False
    if ignored_count > 0 and get_setting("auto_rebuild_on_ignore").lower() == "true":
        rebuilt = rebuild_book_epub(book_id) is not None
    if ignored_count > 0:
        add_log(
            f"Auto-ignore rules matched and ignored {ignored_count} chapter(s).",
            level="info",
            book_id=book_id,
        )
    return {"ignored_count": ignored_count, "epub_rebuilt": rebuilt}


@app.post("/api/books/{book_id}/chapters/ignore-stub-intros")
def trigger_ignore_stub_intros(book_id: int) -> Dict[str, Any]:
    try:
        res = apply_stub_intro_ignore(book_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    rebuilt = False
    if res["ignored_count"] > 0 and get_setting("auto_rebuild_on_ignore").lower() == "true":
        rebuilt = rebuild_book_epub(book_id) is not None
    if res["ignored_count"] > 0:
        add_log(
            f"Ignored {res['ignored_count']} detected stubbed intro chapter(s) ({res['reason']}).",
            level="info",
            book_id=book_id,
        )
    return {
        "ignored_count": res["ignored_count"],
        "reason": res["reason"],
        "epub_rebuilt": rebuilt,
    }


# --- Settings, Logs, Status ---


@app.get("/api/settings")
def read_settings() -> Dict[str, Any]:
    return {
        "settings": get_all_settings(),
        "next_sync_at": sync_scheduler.next_run_time(),
        "supported_sites": registry.list_supported_sites(),
    }


@app.put("/api/settings")
def save_settings(req: UpdateSettingsRequest) -> Dict[str, Any]:
    updated = update_settings(req.settings)
    sync_scheduler.reload_schedule()
    return {
        "settings": updated,
        "next_sync_at": sync_scheduler.next_run_time(),
    }


@app.post("/api/settings/test-notification")
async def test_notification(req: Optional[UpdateSettingsRequest] = None) -> Dict[str, Any]:
    merged = get_all_settings()
    if req and req.settings:
        merged.update(req.settings)
    ok, detail = await send_test_notification(merged)
    if not ok:
        raise HTTPException(status_code=400, detail=detail)
    return {"ok": True, "detail": detail}


# --- Backup & Migration API ---


@app.get("/api/backup/export")
def export_backup():
    settings = get_all_settings()
    parsers = list_custom_parsers()
    with db_session() as conn:
        book_rows = conn.execute("SELECT * FROM books ORDER BY id ASC").fetchall()
        books_out: List[Dict[str, Any]] = []
        for b in book_rows:
            ignored_rows = conn.execute(
                "SELECT source_url FROM chapters WHERE book_id = ? AND ignored = 1",
                (b["id"],),
            ).fetchall()
            books_out.append(
                {
                    "source_url": b["source_url"],
                    "site_name": b["site_name"],
                    "title": b["title"],
                    "author": b["author"],
                    "description": b["description"],
                    "tags": b["tags"],
                    "cover_url": b["cover_url"],
                    "auto_sync": bool(b["auto_sync"]),
                    "sync_time": b["sync_time"] or "",
                    "completed": bool(b["completed"]),
                    "metadata_locked": bool(b["metadata_locked"]),
                    "book_settings": parse_book_overrides(b["settings_json"]),
                    "ignored_chapter_urls": [r["source_url"] for r in ignored_rows],
                }
            )

    bundle = {
        "format": "novelsync-backup-v1",
        "exported_at": utc_now_iso(),
        "settings": settings,
        "custom_parsers": [
            {"name": p["name"], "domains": p["domains"], "config": p["config"]}
            for p in parsers
        ],
        "books": books_out,
    }
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return JSONResponse(
        content=bundle,
        headers={
            "Content-Disposition": f'attachment; filename="novelsync-backup-{ts}.json"'
        },
    )


@app.post("/api/backup/import")
def import_backup(req: BackupImportRequest) -> Dict[str, Any]:
    data = req.payload
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Backup payload must be a JSON object.")

    imported_settings = False
    parsers_imported = 0
    books_imported = 0
    books_skipped = 0

    if req.import_settings and isinstance(data.get("settings"), dict):
        update_settings({str(k): str(v) for k, v in data["settings"].items() if v is not None})
        imported_settings = True

    if req.import_parsers and isinstance(data.get("custom_parsers"), list):
        for p in data["custom_parsers"]:
            if not isinstance(p, dict):
                continue
            cfg = p.get("config") if isinstance(p.get("config"), dict) else p
            name = str(cfg.get("name") or p.get("name") or "").strip()
            raw_domains = cfg.get("domains") or []
            if isinstance(raw_domains, str):
                raw_domains = [d.strip() for d in raw_domains.split(",") if d.strip()]
            domains = [str(d).strip().lower().lstrip("www.") for d in raw_domains if str(d).strip()]
            if name and domains and cfg.get("chapter_link_selector") and cfg.get("content_selector"):
                upsert_custom_parser(name=name, domains=domains, config=cfg)
                parsers_imported += 1

    if req.import_books and isinstance(data.get("books"), list):
        now = utc_now_iso()
        with db_session() as conn:
            for b in data["books"]:
                if not isinstance(b, dict) or not b.get("source_url"):
                    continue
                url = str(b["source_url"]).strip()
                existing = conn.execute(
                    "SELECT id FROM books WHERE source_url = ?", (url,)
                ).fetchone()
                if existing:
                    books_skipped += 1
                    continue
                raw_overrides = b.get("book_settings") if isinstance(b.get("book_settings"), dict) else {}
                clean_overrides = {
                    k: str(v)
                    for k, v in raw_overrides.items()
                    if k in BOOK_OVERRIDE_KEYS and v is not None
                }
                cur = conn.execute(
                    """
                    INSERT INTO books (
                        source_url, site_name, title, author, description, tags,
                        cover_url, auto_sync, sync_time, completed, metadata_locked,
                        status, settings_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'idle', ?, ?)
                    """,
                    (
                        url,
                        str(b.get("site_name") or "Imported"),
                        str(b.get("title") or "Untitled"),
                        str(b.get("author") or "Unknown"),
                        str(b.get("description") or ""),
                        str(b.get("tags") or ""),
                        str(b.get("cover_url") or ""),
                        1 if b.get("auto_sync", True) else 0,
                        str(b.get("sync_time") or ""),
                        1 if b.get("completed", False) else 0,
                        1 if b.get("metadata_locked", False) else 0,
                        json.dumps(clean_overrides),
                        now,
                    ),
                )
                new_book_id = cur.lastrowid
                # Pre-seed ignored chapter URLs so future syncs remember them
                ignored_urls = b.get("ignored_chapter_urls") or []
                for idx, ch_url in enumerate(ignored_urls, start=1):
                    if not ch_url:
                        continue
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO chapters (
                            book_id, source_url, title, chapter_order, ignored, created_at
                        )
                        VALUES (?, ?, ?, ?, 1, ?)
                        """,
                        (new_book_id, str(ch_url), f"Ignored Chapter {idx}", idx, now),
                    )
                books_imported += 1

    sync_scheduler.reload_schedule()
    add_log(
        f"Imported backup: {books_imported} book(s) added ({books_skipped} skipped), "
        f"{parsers_imported} custom parser(s), settings={'yes' if imported_settings else 'no'}.",
        level="info",
    )
    return {
        "imported_settings": imported_settings,
        "parsers_imported": parsers_imported,
        "books_imported": books_imported,
        "books_skipped": books_skipped,
    }


@app.get("/api/backup/database")
def download_sqlite_backup():
    if not DB_PATH.is_file():
        raise HTTPException(status_code=404, detail="Database file not found")
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        prefix="novelsync_bak_", suffix=".db", dir=str(DATA_DIR), delete=False
    )
    tmp_path = Path(tmp.name)
    tmp.close()

    src_conn = get_connection()
    dst_conn = sqlite3.connect(str(tmp_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    def _cleanup(p: Path) -> None:
        p.unlink(missing_ok=True)

    return FileResponse(
        str(tmp_path),
        media_type="application/x-sqlite3",
        filename=f"novelsync-{ts}.db",
        background=BackgroundTask(_cleanup, tmp_path),
    )


@app.get("/api/logs")
def read_logs(
    limit: int = Query(default=100, ge=1, le=500),
    book_id: Optional[int] = Query(default=None),
) -> List[Dict[str, Any]]:
    return get_logs(limit=limit, book_id=book_id)


@app.get("/api/custom-parsers")
def get_custom_parsers() -> List[Dict[str, Any]]:
    return list_custom_parsers()


@app.post("/api/custom-parsers")
def import_custom_parser(req: CustomParserImportRequest) -> Dict[str, Any]:
    raw = req.config_json.strip()
    # Allow users to paste markdown ```json ... ``` blocks directly from Gemini/Claude!
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc.msg} (line {exc.lineno})")

    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="Parser JSON must be a JSON object ({ ... }).")

    name = str(parsed.get("name") or "").strip()
    domains = [
        str(d).strip().lower().lstrip("www.")
        for d in (parsed.get("domains") or [])
        if str(d).strip()
    ]
    chapter_link_sel = str(parsed.get("chapter_link_selector") or "").strip()
    content_sel = str(parsed.get("content_selector") or "").strip()

    if not name:
        raise HTTPException(status_code=400, detail="Missing required field: 'name'")
    if not domains:
        raise HTTPException(status_code=400, detail="Missing required field: 'domains' (non-empty list)")
    if not chapter_link_sel:
        raise HTTPException(status_code=400, detail="Missing required field: 'chapter_link_selector'")
    if not content_sel:
        raise HTTPException(status_code=400, detail="Missing required field: 'content_selector'")

    saved = upsert_custom_parser(name=name, domains=domains, config=parsed)
    add_log(f"Imported custom site parser '{name}' ({', '.join(domains)}).", level="info")
    return saved


@app.delete("/api/custom-parsers/{parser_id}")
def remove_custom_parser(parser_id: int) -> Dict[str, Any]:
    deleted = delete_custom_parser(parser_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Custom parser not found")
    add_log(f"Deleted custom site parser ID {parser_id}.", level="info")
    return {"deleted": True, "id": parser_id}


@app.post("/api/tools/test-cleaner")
def test_cleaner_endpoint(req: TestCleanerRequest) -> Dict[str, Any]:
    html_in = "".join(
        f"<p>{line}</p>" for line in req.sample_text.splitlines() if line.strip()
    )
    cleaned_html, word_count = clean_chapter_html(
        html_in,
        options={
            "remove_site_spam": True,
            "site_spam_terms": req.site_spam_terms,
            "custom_regex_removals": req.custom_regex_removals,
            "remove_empty_paragraphs": True,
        },
    )
    return {"cleaned_html": cleaned_html, "word_count": word_count}


@app.get("/api/library/clean-preview")
def preview_clean_library() -> Dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute("SELECT * FROM books").fetchall()
        books = []
        for r in rows:
            b = dict(r)
            b["book_settings"] = parse_book_overrides(b.get("settings_json"))
            books.append(b)
    output_dir = get_setting("output_dir") or ""
    return scan_library_cleanup(books, output_dir=output_dir)


@app.post("/api/library/clean")
def run_clean_library(req: CleanLibraryRequest) -> Dict[str, Any]:
    output_dir = get_setting("output_dir") or ""
    result = execute_library_cleanup(req.paths, output_dir=output_dir)
    if result["deleted_files"] > 0 or result["deleted_dirs"] > 0:
        add_log(
            f"Cleaned library: removed {result['deleted_files']} file(s) and {result['deleted_dirs']} empty folder(s).",
            level="info",
        )
    return result


@app.get("/api/status")
def system_status() -> Dict[str, Any]:
    return {
        "active_jobs": sync_progress.all_active(),
        "pending_retries": sync_progress.all_retries(),
        "next_sync_at": sync_scheduler.next_run_time(),
        "manual_sync_paused": sync_progress.is_manual_paused(),
    }


# --- Static Web UI ---

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _static_asset_version() -> str:
    h = hashlib.sha256()
    for name in ("app.js", "styles.css"):
        p = STATIC_DIR / name
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:12]


_ASSET_VERSION = _static_asset_version()


@app.get("/")
def serve_index():
    index_path = STATIC_DIR / "index.html"
    html = index_path.read_text(encoding="utf-8")
    ver = _static_asset_version()
    html = html.replace('href="/static/styles.css"', f'href="/static/styles.css?v={ver}"')
    html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={ver}"')
    return HTMLResponse(content=html, headers={"Cache-Control": "no-cache, must-revalidate"})
