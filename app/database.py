import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from app.config import BOOK_OVERRIDE_KEYS, DB_PATH, DEFAULT_SETTINGS, LEGACY_DB_PATHS, ensure_dirs


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_session(db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[Path] = None) -> None:
    ensure_dirs()
    # Seamless migration for existing installs upgrading from booksync.db / novelorbit.db -> novelsync.db
    if db_path is None and not DB_PATH.exists():
        for legacy_path in LEGACY_DB_PATHS:
            if legacy_path.exists():
                try:
                    legacy_path.rename(DB_PATH)
                    for suffix in ("-wal", "-shm"):
                        legacy_side = Path(f"{legacy_path}{suffix}")
                        if legacy_side.exists():
                            legacy_side.rename(Path(f"{DB_PATH}{suffix}"))
                except OSError:
                    pass
                break
    with db_session(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT NOT NULL UNIQUE,
                site_name TEXT NOT NULL,
                title TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT 'Unknown',
                description TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                cover_url TEXT NOT NULL DEFAULT '',
                cover_path TEXT NOT NULL DEFAULT '',
                auto_sync INTEGER NOT NULL DEFAULT 1,
                sync_time TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                metadata_locked INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'idle',
                last_error TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT,
                last_updated_at TEXT,
                epub_path TEXT NOT NULL DEFAULT '',
                error_log_path TEXT NOT NULL DEFAULT '',
                settings_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id INTEGER NOT NULL,
                remote_id TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL,
                title TEXT NOT NULL,
                volume_title TEXT NOT NULL DEFAULT '',
                chapter_order INTEGER NOT NULL,
                content_html TEXT NOT NULL DEFAULT '',
                raw_html TEXT NOT NULL DEFAULT '',
                word_count INTEGER NOT NULL DEFAULT 0,
                downloaded INTEGER NOT NULL DEFAULT 0,
                ignored INTEGER NOT NULL DEFAULT 0,
                removed_upstream INTEGER NOT NULL DEFAULT 0,
                published_at TEXT NOT NULL DEFAULT '',
                downloaded_at TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE,
                UNIQUE(book_id, source_url)
            );

            CREATE INDEX IF NOT EXISTS idx_chapters_book_order
                ON chapters(book_id, chapter_order);

            CREATE TABLE IF NOT EXISTS sync_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id INTEGER,
                level TEXT NOT NULL DEFAULT 'info',
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_sync_logs_created
                ON sync_logs(created_at DESC);

            CREATE TABLE IF NOT EXISTS custom_parsers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                domains TEXT NOT NULL,
                config_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

        # Idempotent migration for existing databases created before settings_json existed
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(books)").fetchall()
        }
        if "settings_json" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN settings_json TEXT NOT NULL DEFAULT '{}'"
            )
        if "error_log_path" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN error_log_path TEXT NOT NULL DEFAULT ''"
            )
        if "sync_time" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN sync_time TEXT NOT NULL DEFAULT ''"
            )
        if "completed" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN completed INTEGER NOT NULL DEFAULT 0"
            )
        if "metadata_locked" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN metadata_locked INTEGER NOT NULL DEFAULT 0"
            )

        ch_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(chapters)").fetchall()
        }
        if "raw_html" not in ch_cols:
            conn.execute(
                "ALTER TABLE chapters ADD COLUMN raw_html TEXT NOT NULL DEFAULT ''"
            )
        if "volume_title" not in ch_cols:
            conn.execute(
                "ALTER TABLE chapters ADD COLUMN volume_title TEXT NOT NULL DEFAULT ''"
            )

        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def parse_book_overrides(settings_json: Optional[str]) -> Dict[str, str]:
    if not settings_json:
        return {}
    try:
        data = json.loads(settings_json)
        if isinstance(data, dict):
            return {
                k: str(v)
                for k, v in data.items()
                if k in BOOK_OVERRIDE_KEYS and v is not None
            }
    except (json.JSONDecodeError, TypeError):
        pass
    return {}


def get_effective_book_settings(
    book: Dict[str, Any],
    global_settings: Optional[Dict[str, str]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, str]:
    """Merge global settings with per-book overrides from books.settings_json."""
    merged = dict(global_settings if global_settings is not None else get_all_settings(db_path))
    overrides = parse_book_overrides(book.get("settings_json"))
    for k, v in overrides.items():
        if v != "":
            merged[k] = v
        elif k in (
            "custom_filename",
            "site_spam_terms",
            "custom_css",
            "custom_remove_selectors",
            "custom_regex_removals",
            "auto_ignore_patterns",
            "chapter_range_start",
            "chapter_range_end",
            "split_every_n_chapters",
        ):
            # Explicit empty string on text fields means use empty/none if overridden
            merged[k] = v
    return merged


def get_all_settings(db_path: Optional[Path] = None) -> Dict[str, str]:
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        result = dict(DEFAULT_SETTINGS)
        for row in rows:
            result[row["key"]] = row["value"]
        return result


def get_setting(key: str, db_path: Optional[Path] = None) -> str:
    settings = get_all_settings(db_path)
    return settings.get(key, DEFAULT_SETTINGS.get(key, ""))


def update_settings(updates: Dict[str, str], db_path: Optional[Path] = None) -> Dict[str, str]:
    with db_session(db_path) as conn:
        for key, value in updates.items():
            if key in DEFAULT_SETTINGS:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)),
                )
    return get_all_settings(db_path)


def add_log(
    message: str,
    level: str = "info",
    book_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> None:
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO sync_logs (book_id, level, message, created_at) VALUES (?, ?, ?, ?)",
            (book_id, level, message, utc_now_iso()),
        )
        # Keep log table tidy (latest 500 entries)
        conn.execute(
            "DELETE FROM sync_logs WHERE id NOT IN "
            "(SELECT id FROM sync_logs ORDER BY id DESC LIMIT 500)"
        )


def get_logs(limit: int = 100, book_id: Optional[int] = None, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    with db_session(db_path) as conn:
        if book_id is not None:
            rows = conn.execute(
                """
                SELECT l.*, b.title AS book_title
                FROM sync_logs l
                LEFT JOIN books b ON l.book_id = b.id
                WHERE l.book_id = ?
                ORDER BY l.id DESC
                LIMIT ?
                """,
                (book_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT l.*, b.title AS book_title
                FROM sync_logs l
                LEFT JOIN books b ON l.book_id = b.id
                ORDER BY l.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def list_custom_parsers(db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM custom_parsers ORDER BY name COLLATE NOCASE ASC"
        ).fetchall()
        results: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            try:
                item["config"] = json.loads(item["config_json"])
            except (json.JSONDecodeError, TypeError):
                item["config"] = {}
            results.append(item)
        return results


def upsert_custom_parser(
    name: str,
    domains: List[str],
    config: Dict[str, Any],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    now = utc_now_iso()
    domains_csv = ", ".join(domains)
    config_json = json.dumps(config, indent=2)
    with db_session(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM custom_parsers WHERE lower(name) = lower(?)",
            (name,),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE custom_parsers
                SET name = ?, domains = ?, config_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (name, domains_csv, config_json, now, existing["id"]),
            )
            pid = existing["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO custom_parsers (name, domains, config_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, domains_csv, config_json, now, now),
            )
            pid = cur.lastrowid
        row = conn.execute("SELECT * FROM custom_parsers WHERE id = ?", (pid,)).fetchone()
        item = dict(row)
        item["config"] = config
        return item


def delete_custom_parser(parser_id: int, db_path: Optional[Path] = None) -> bool:
    with db_session(db_path) as conn:
        cur = conn.execute("DELETE FROM custom_parsers WHERE id = ?", (parser_id,))
        return cur.rowcount > 0
