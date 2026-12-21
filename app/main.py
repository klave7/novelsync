import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.cleaner import clean_chapter_html
from app.config import BOOK_OVERRIDE_KEYS, ERROR_LOGS_DIR, STATIC_DIR
from app.database import (
    add_log,
    db_session,
    delete_custom_parser,
    get_all_settings,
    get_effective_book_settings,
    get_logs,
    get_setting,
    init_db,
    list_custom_parsers,
    parse_book_overrides,
    update_settings,
    upsert_custom_parser,
)
from app.models import (
    AddBookRequest,
    BulkChapterIgnoreRequest,
    ChapterIgnoreRequest,
    CustomParserImportRequest,
    TestCleanerRequest,
    UpdateBookRequest,
    UpdateSettingsRequest,
)
from app.parsers import BotProtectionError, ParseError, registry
from app.scheduler import sync_scheduler
from app.sync_engine import (
    add_book_from_url,
    rebuild_book_epub,
    sync_all_books,
    sync_book,
    sync_progress,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    sync_scheduler.start()
    yield
    sync_scheduler.shutdown()


app = FastAPI(title="NovelOrbit", version="1.0.0", lifespan=lifespan)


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
def update_book(book_id: int, req: UpdateBookRequest) -> Dict[str, Any]:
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

        overrides = parse_book_overrides(row["settings_json"])
        if req.book_settings is not None:
            for k, v in req.book_settings.items():
                if k not in BOOK_OVERRIDE_KEYS:
                    continue
                if v is None:
                    overrides.pop(k, None)
                else:
                    overrides[k] = str(v)

        conn.execute(
            """
            UPDATE books
            SET title = ?, author = ?, description = ?, tags = ?, cover_url = ?,
                auto_sync = ?, settings_json = ?
            WHERE id = ?
            """,
            (title, author, description, tags, cover_url, auto_sync, json.dumps(overrides), book_id),
        )
        updated = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        return _enrich_book(conn, updated)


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

    if delete_epub and book.get("epub_path"):
        try:
            Path(book["epub_path"]).unlink(missing_ok=True)
        except OSError:
            pass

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


@app.post("/api/sync-all")
async def trigger_sync_all() -> Dict[str, Any]:
    asyncio.create_task(sync_all_books(only_auto_sync=False))
    return {"started": True}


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

    path = rebuild_book_epub(book_id, reclean=reclean)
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
            "SELECT id, book_id, remote_id, source_url, title, chapter_order, "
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
        return [dict(r) for r in rows]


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


@app.get("/api/status")
def system_status() -> Dict[str, Any]:
    return {
        "active_jobs": sync_progress.all_active(),
        "pending_retries": sync_progress.all_retries(),
        "next_sync_at": sync_scheduler.next_run_time(),
    }


# --- Static Web UI ---

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))
