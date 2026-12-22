import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data")))
DEFAULT_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", str(BASE_DIR / "output"))
DB_PATH = DATA_DIR / "novelsync.db"
LEGACY_DB_PATH = DATA_DIR / "booksync.db"
LEGACY_DB_PATHS = (DATA_DIR / "booksync.db", DATA_DIR / "novelorbit.db")
COVERS_DIR = DATA_DIR / "covers"
ERROR_LOGS_DIR = DATA_DIR / "error_logs"
EPUB_HASHES_DIR = DATA_DIR / "epub_hashes"
# Optional FlareSolverr endpoint (e.g. http://flaresolverr:8191) used to bypass Cloudflare challenges.
FLARESOLVERR_URL = os.environ.get("FLARESOLVERR_URL", "").rstrip("/")
FLARESOLVERR_TIMEOUT_MS = int(os.environ.get("FLARESOLVERR_TIMEOUT_MS", "120000"))
STATIC_DIR = Path(__file__).resolve().parent / "static"

DEFAULT_SETTINGS = {
    "output_dir": DEFAULT_OUTPUT_DIR,
    "output_layout": "flat",  # flat | book_folder | author_book_folder
    "download_on_add": "false",  # false = add book & inspect settings before downloading
    "sync_enabled": "true",
    "sync_time": "04:00",  # HH:MM 24-hour format
    "retry_on_error": "true",
    "retry_delay_minutes": "5",
    "retry_max_attempts": "3",
    "request_delay_ms": "1200",  # polite delay between chapter fetches
    "remove_author_notes": "true",
    "remove_watermarks": "true",
    "remove_site_spam": "true",
    "site_spam_terms": "",  # extra newline/comma-separated site names to detect & strip
    "remove_hyperlinks": "false",
    "remove_empty_paragraphs": "true",
    "remove_duplicate_chapter_title": "true",
    "skip_images": "false",
    "embed_chapter_images": "false",
    "include_info_page": "true",
    "include_cover": "true",
    "epub_language": "en",
    "custom_css": "",
    "custom_remove_selectors": "",
    "custom_regex_removals": "",
    "auto_rebuild_on_ignore": "true",
    "split_by_book": "false",
    "split_every_n_chapters": "0",
    "ignore_stub_intro_chapters": "false",
    "hold_epub_updates": "false",
    "auto_ignore_enabled": "false",
    "auto_ignore_patterns": (
        "\\bannouncement\\b\n"
        "\\bhiatus\\b\n"
        "\\bpatreon\\b\n"
        "\\bauthor('s)?\\s*note\\b\n"
        "\\ba/n\\b\n"
        "\\bstub(bed|bing)?\\b\n"
        "\\bkindle\\s+unlimited\\b\n"
        "\\bamazon\\s+(launch|release)\\b\n"
        "\\bschedule\\s+(update|change)\\b\n"
        "\\bdiscord\\b\n"
        "\\bupdate\\s+notice\\b\n"
        "\\bcover\\s+reveal\\b"
    ),
    "notify_enabled": "false",
    "notify_type": "discord",  # discord | ntfy | gotify | pushover | generic
    "notify_url": "",
    "notify_token": "",
    "notify_user_key": "",
    "notify_on_new_chapters": "true",
    "notify_on_stubbed": "true",
    "notify_on_error": "true",
    "flaresolverr_url": FLARESOLVERR_URL,  # e.g. http://10.16.0.10:8191 (blank = direct requests)
    # FlareSolverr tuning (see app/flaresolverr.py). Restart hook is env-only: FLARESOLVERR_RESTART_*.
    "flaresolverr_timeout_ms": str(FLARESOLVERR_TIMEOUT_MS),  # maxTimeout sent per request
    "flaresolverr_max_concurrency": "1",  # simultaneous FlareSolverr calls
    "flaresolverr_book_delay_seconds": "5",  # pause between books in a sync-all run
    "flaresolverr_max_retries": "3",  # attempts per solve (new session + exponential backoff)
    "flaresolverr_failure_threshold": "3",  # consecutive failures before pausing
    "flaresolverr_pause_minutes": "15",  # how long to pause after hitting the threshold
    "flaresolverr_min_interval_ms": "1000",  # min gap between requests to a Cloudflare-protected domain
    "flaresolverr_block_cooldown_minutes": "10",  # back-off after Cloudflare blocks/rate-limits a domain
    "user_agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}

# Settings that can be overridden per-book in books.settings_json
BOOK_OVERRIDE_KEYS = {
    "output_layout",
    "custom_filename",
    "request_delay_ms",
    "remove_author_notes",
    "remove_watermarks",
    "remove_site_spam",
    "site_spam_terms",
    "remove_hyperlinks",
    "remove_empty_paragraphs",
    "remove_duplicate_chapter_title",
    "skip_images",
    "include_info_page",
    "include_cover",
    "epub_language",
    "custom_css",
    "custom_remove_selectors",
    "custom_regex_removals",
    "auto_ignore_enabled",
    "auto_ignore_patterns",
    "chapter_range_start",
    "chapter_range_end",
    "split_every_n_chapters",
    "split_by_book",
    "ignore_stub_intro_chapters",
    "hold_epub_updates",
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    ERROR_LOGS_DIR.mkdir(parents=True, exist_ok=True)
    EPUB_HASHES_DIR.mkdir(parents=True, exist_ok=True)
    Path(DEFAULT_OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
