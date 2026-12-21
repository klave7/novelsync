import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data")))
DEFAULT_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", str(BASE_DIR / "output"))
DB_PATH = DATA_DIR / "novelorbit.db"
COVERS_DIR = DATA_DIR / "covers"
# Optional FlareSolverr endpoint (e.g. http://flaresolverr:8191) used to bypass Cloudflare challenges.
FLARESOLVERR_URL = os.environ.get("FLARESOLVERR_URL", "").rstrip("/")
FLARESOLVERR_TIMEOUT_MS = int(os.environ.get("FLARESOLVERR_TIMEOUT_MS", "60000"))
STATIC_DIR = Path(__file__).resolve().parent / "static"

DEFAULT_SETTINGS = {
    "output_dir": DEFAULT_OUTPUT_DIR,
    "output_layout": "flat",  # flat | book_folder | author_book_folder
    "sync_enabled": "true",
    "sync_time": "04:00",  # HH:MM 24-hour format
    "request_delay_ms": "1200",  # polite delay between chapter fetches
    "remove_author_notes": "true",
    "remove_watermarks": "true",
    "embed_chapter_images": "false",
    "auto_rebuild_on_ignore": "true",
    "flaresolverr_url": FLARESOLVERR_URL,  # e.g. http://10.16.0.10:8191 (blank = direct requests)
    "user_agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    Path(DEFAULT_OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
