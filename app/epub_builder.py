import hashlib
import html
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ebooklib import epub

from app.book_structure import EXPLICIT_BOOK_RE, _NUM_TOKEN_PATTERN, _parse_book_token, resolve_chapter_volumes
from app.config import EPUB_HASHES_DIR

PART_NUM_RE = re.compile(r"\bPart\s*(?:#|No\.?\s*)?0*(\d+)\b", re.IGNORECASE)
CHAPTER_RANGE_SUFFIX_RE = re.compile(r"\s*[-–—]\s*Chapters?\s+\d+(?:\s*[-–—]\s*\d+)?\s*$", re.IGNORECASE)
EXTENDED_SERIES_NUM_RE = re.compile(
    r"(?:^|[\[\(\-–—:\s|/])(?:Arc|Part|Act|Season|Tome|Saga|Year|Cycle|Story|Installment)\s*(?:#|No\.?\s*)?"
    r"(" + _NUM_TOKEN_PATTERN + r")"
    r"(?=$|[\]\)\s:\-–—.,|/;!?'\"’])",
    re.IGNORECASE,
)
LEADING_SERIES_NUM_RE = re.compile(
    r"^\s*(?:#|No\.?\s*)?(" + _NUM_TOKEN_PATTERN + r")(?:\s*(?:[:.\-–—\)]|$))",
    re.IGNORECASE,
)
TRAILING_SERIES_NUM_RE = re.compile(r"(?:^|\s)(?:#)?0*(\d{1,2})\s*$")


def extract_series_number(label: str) -> Optional[int]:
    """
    Extract the book/series number from a volume label or title, ignoring trailing
    '- Chapters X - Y' spans. Handles:
      - 'Book 4', 'Book #4', 'Book IV', 'Book Four', 'Volume 4', 'Vol. 4'
      - 'Arc 4', 'Part 4', 'Act 4', 'Season 4', 'Tome 4', 'Saga 4', 'Year 4'
      - '4: The Reckoning', '4 - The Reckoning', 'IV: Awakening', '04. Title'
      - 'He Who Fights With Monsters 4'
    """
    if not label:
        return None
    base = CHAPTER_RANGE_SUFFIX_RE.sub("", label).strip()
    if not base or base.lower() in ("ongoing", "stub preview"):
        return None
    # Do not confuse bare "Chapters 1 - 50" with a book number
    if re.match(r"^Chapters?\s+\d+", base, re.IGNORECASE):
        return None

    m = EXPLICIT_BOOK_RE.search(base)
    if m:
        num = _parse_book_token(m.group(2))
        if num is not None:
            return num

    m2 = EXTENDED_SERIES_NUM_RE.search(base)
    if m2:
        num = _parse_book_token(m2.group(1))
        if num is not None:
            return num

    m3 = LEADING_SERIES_NUM_RE.match(base)
    if m3:
        num = _parse_book_token(m3.group(1))
        if num is not None:
            return num

    m4 = TRAILING_SERIES_NUM_RE.search(base)
    if m4:
        num = int(m4.group(1))
        if 1 <= num <= 99:
            return num

    return None


def _resolve_series_index(
    volume_label: str,
    volume_num: Optional[int],
    sub_part_num: Optional[int] = None,
) -> str:
    """
    Determine the numeric series index for a split EPUB:
    - 'Book 4: Nightmares - Chapters 101 - 150' -> '4' (or '4.2' if sub_part_num=2)
    - 'Arc 4 - Chapters 101 - 150'              -> '4'
    - '4: The Reckoning - Chapters 101 - 150'   -> '4'
    - 'Chapters 1 - 50'                         -> '1' (via volume_num)
    - Fallback                                  -> str(volume_num)
    """
    if volume_label:
        bnum = extract_series_number(volume_label)
        if bnum is not None:
            if sub_part_num is not None:
                return f"{bnum}.{sub_part_num}"
            # Only append ".Part" sub-index when Book/Volume was explicitly named separately from Part
            if EXPLICIT_BOOK_RE.search(volume_label):
                pm = PART_NUM_RE.search(volume_label)
                if pm:
                    return f"{bnum}.{int(pm.group(1))}"
            return str(bnum)
    if volume_num is not None:
        if sub_part_num is not None:
            return f"{volume_num}.{sub_part_num}"
        return str(volume_num)
    return ""


def _chapter_range_label(chapters: List[Dict[str, Any]], fallback_start: int = 1) -> str:
    """Format chapter span as 'Chapters X - Y' using chapter_order when available."""
    if not chapters:
        return f"Chapters {fallback_start} - {fallback_start}"
    first_ord = chapters[0].get("chapter_order")
    last_ord = chapters[-1].get("chapter_order")
    start_num = int(first_ord) if first_ord is not None else fallback_start
    end_num = int(last_ord) if last_ord is not None else (start_num + len(chapters) - 1)
    return f"Chapters {start_num} - {end_num}"

INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

EPUB_CSS = """
body {
    font-family: Georgia, "Times New Roman", serif;
    line-height: 1.65;
    margin: 1em;
    color: #1a1a1a;
}
h1, h2, h3 {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.25;
    margin-top: 1.2em;
    margin-bottom: 0.6em;
}
h1.chapter-title {
    font-size: 1.5em;
    border-bottom: 1px solid #cccccc;
    padding-bottom: 0.35em;
    margin-bottom: 1em;
}
p {
    margin: 0.7em 0;
    text-indent: 0;
}
hr {
    border: none;
    border-top: 1px solid #bbbbbb;
    margin: 1.5em auto;
    width: 40%;
}
table {
    border-collapse: collapse;
    margin: 1em auto;
    width: 95%;
    font-size: 0.92em;
}
th, td {
    border: 1px solid #888888;
    padding: 0.45em 0.65em;
    text-align: left;
}
blockquote {
    margin: 1em 1.5em;
    padding-left: 0.8em;
    border-left: 3px solid #999999;
    font-style: italic;
}
.book-meta-box {
    margin-top: 1em;
}
.book-meta-tags {
    font-size: 0.9em;
    color: #555555;
}
"""


def sanitize_filename(name: str, fallback: str = "Untitled") -> str:
    cleaned = INVALID_FILENAME_RE.sub("", name or "").strip().rstrip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:140] or fallback


def resolve_epub_path(
    output_dir: str,
    layout: str,
    title: str,
    author: str,
    custom_filename: str = "",
    volume_num: Optional[int] = None,
    volume_label: str = "",
) -> Path:
    base = Path(output_dir)
    raw_name = (custom_filename or "").strip()
    if raw_name.lower().endswith(".epub"):
        raw_name = raw_name[:-5].strip()
    safe_filename = sanitize_filename(raw_name or title, "Untitled Book")
    if volume_label:
        safe_vol = sanitize_filename(volume_label, f"Vol {volume_num or 1:02d}")
        if safe_vol.lower().startswith(safe_filename.lower()):
            safe_filename = safe_vol
        else:
            safe_filename = sanitize_filename(f"{safe_filename} - {safe_vol}", safe_filename)
    elif volume_num is not None:
        safe_filename = f"{safe_filename} - Vol {volume_num:02d}"
    safe_title = sanitize_filename(title, "Untitled Book")
    safe_author = sanitize_filename(author, "Unknown Author")

    if layout == "author_book_folder":
        return base / safe_author / safe_title / f"{safe_filename}.epub"
    if layout == "author_folder":
        return base / safe_author / f"{safe_filename}.epub"
    if layout == "book_folder":
        return base / safe_title / f"{safe_filename}.epub"
    # Default: flat
    return base / f"{safe_filename}.epub"


def _write_single_epub(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    output_dir: str,
    layout: str = "flat",
    epub_options: Optional[Dict[str, Any]] = None,
    volume_num: Optional[int] = None,
    volume_total: Optional[int] = None,
    volume_label: str = "",
    sub_part_num: Optional[int] = None,
) -> Path:
    """
    Generate a single EPUB (or one book/volume of a split EPUB) atomically.
    """
    opts = epub_options or {}
    custom_filename = str(opts.get("custom_filename") or "")
    include_info_page = bool(opts.get("include_info_page", True))
    include_cover = bool(opts.get("include_cover", True))
    language = str(opts.get("epub_language") or "en").strip() or "en"
    custom_css = str(opts.get("custom_css") or "").strip()

    if volume_label:
        if volume_label.lower().startswith((book["title"] or "").lower()):
            display_title = volume_label
        else:
            display_title = f"{book['title']} - {volume_label}"
    elif volume_num is not None:
        display_title = f"{book['title']} - Vol. {volume_num}"
    else:
        display_title = book["title"]

    target_path = resolve_epub_path(
        output_dir,
        layout,
        book["title"],
        book["author"],
        custom_filename=custom_filename,
        volume_num=volume_num,
        volume_label=volume_label,
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)

    ebook = epub.EpubBook()
    if volume_label:
        vol_slug = re.sub(r"[^a-z0-9]+", "-", volume_label.lower()).strip("-") or f"vol{volume_num or 1}"
        vol_suffix = f"-{vol_slug}"
    elif volume_num is not None:
        vol_suffix = f"-vol{volume_num}"
    else:
        vol_suffix = ""
    ebook.set_identifier(f"novelsync-{book['id']}{vol_suffix}-{book['source_url']}")
    ebook.set_title(display_title)
    ebook.set_language(language)
    ebook.add_author(book["author"] or "Unknown")

    # Series metadata for split EPUBs (both Calibre/EPUB2 and EPUB3 belongs-to-collection)
    if volume_num is not None or volume_label:
        series_name = (book.get("title") or "").strip()
        series_index = _resolve_series_index(volume_label, volume_num, sub_part_num=sub_part_num)
        if series_name and series_index:
            ebook.add_metadata(
                None,
                "meta",
                "",
                {"name": "calibre:series", "content": series_name},
            )
            ebook.add_metadata(
                None,
                "meta",
                "",
                {"name": "calibre:series_index", "content": series_index},
            )
            ebook.add_metadata(
                None,
                "meta",
                series_name,
                {"property": "belongs-to-collection", "id": "series-collection"},
            )
            ebook.add_metadata(
                None,
                "meta",
                "series",
                {"refines": "#series-collection", "property": "collection-type"},
            )
            ebook.add_metadata(
                None,
                "meta",
                series_index,
                {"refines": "#series-collection", "property": "group-position"},
            )

    if book.get("description"):
        ebook.add_metadata("DC", "description", book["description"])
    if book.get("source_url"):
        ebook.add_metadata("DC", "source", book["source_url"])

    tags_raw = book.get("tags") or ""
    tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
    for tag in tags:
        ebook.add_metadata("DC", "subject", tag)

    # Stylesheet
    full_css = EPUB_CSS + (f"\n/* Custom CSS */\n{custom_css}\n" if custom_css else "")
    css_item = epub.EpubItem(
        uid="style_main",
        file_name="style/main.css",
        media_type="text/css",
        content=full_css.encode("utf-8"),
    )
    ebook.add_item(css_item)

    # Cover image
    cover_path_str = book.get("cover_path") or ""
    has_cover = False
    if include_cover and cover_path_str and Path(cover_path_str).is_file():
        cover_file = Path(cover_path_str)
        ext = cover_file.suffix.lower() or ".jpg"
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            ext = ".jpg"
        cover_bytes = cover_file.read_bytes()
        ebook.set_cover(f"cover{ext}", cover_bytes)
        has_cover = True

        # For BookOrbit folder-per-book layouts, also place a cover sidecar
        if layout in ("book_folder", "author_book_folder"):
            sidecar_ext = ".png" if ext == ".png" else ".jpg"
            sidecar_path = target_path.parent / f"cover{sidecar_ext}"
            try:
                shutil.copyfile(cover_file, sidecar_path)
            except OSError:
                pass

    spine: List[Any] = ["cover", "nav"] if has_cover else ["nav"]
    toc_entries: List[Any] = []

    # Book Info / Title Page
    if include_info_page:
        esc_title = html.escape(display_title)
        esc_author = html.escape(book["author"] or "Unknown")
        esc_source = html.escape(book.get("source_url") or "")
        if volume_label and volume_num is not None and volume_total is not None:
            vol_line = f"<p><strong>Book / Volume:</strong> {html.escape(volume_label)} ({volume_num} of {volume_total})</p>"
        elif volume_num is not None and volume_total is not None:
            vol_line = f"<p><strong>Volume:</strong> {volume_num} of {volume_total}</p>"
        else:
            vol_line = ""
        desc_paragraphs = "".join(
            f"<p>{html.escape(p.strip())}</p>"
            for p in (book.get("description") or "").split("\n")
            if p.strip()
        )
        tags_html = (
            f'<p class="book-meta-tags"><strong>Tags:</strong> {html.escape(", ".join(tags))}</p>'
            if tags
            else ""
        )

        info_html = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>{esc_title}</title>
  <link rel="stylesheet" type="text/css" href="style/main.css" />
</head>
<body>
  <div class="book-meta-box">
    <h1>{esc_title}</h1>
    <p><strong>Author:</strong> {esc_author}</p>
    {vol_line}
    {tags_html}
    <p><strong>Source:</strong> {esc_source}</p>
    <p><strong>Chapters Included:</strong> {len(chapters)}</p>
    <hr />
    {desc_paragraphs}
  </div>
</body>
</html>
"""
        info_page = epub.EpubHtml(
            title="Information",
            file_name="info.xhtml",
            lang=language,
        )
        info_page.content = info_html.encode("utf-8")
        info_page.add_item(css_item)
        ebook.add_item(info_page)
        spine.append(info_page)
        toc_entries.append(info_page)

    for idx, ch in enumerate(chapters, start=1):
        ch_title = ch["title"] or f"Chapter {idx}"
        esc_ch_title = html.escape(ch_title)
        body_html = ch.get("content_html") or "<p><em>(Empty chapter)</em></p>"

        chapter_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>{esc_ch_title}</title>
  <link rel="stylesheet" type="text/css" href="style/main.css" />
</head>
<body>
  <h1 class="chapter-title">{esc_ch_title}</h1>
  <div class="chapter-body">
    {body_html}
  </div>
</body>
</html>
"""
        epub_ch = epub.EpubHtml(
            title=ch_title,
            file_name=f"chap_{idx:05d}.xhtml",
            lang=language,
        )
        epub_ch.content = chapter_xhtml.encode("utf-8")
        epub_ch.add_item(css_item)
        ebook.add_item(epub_ch)
        spine.append(epub_ch)
        toc_entries.append(epub_ch)

    ebook.toc = tuple(toc_entries)
    ebook.spine = spine
    ebook.add_item(epub.EpubNcx())
    ebook.add_item(epub.EpubNav())

    # Atomic write
    tmp_path = target_path.with_name(f".{target_path.name}.tmp")
    epub.write_epub(str(tmp_path), ebook, {})
    os.replace(str(tmp_path), str(target_path))

    return target_path


def _compute_volume_fingerprint(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    epub_options: Dict[str, Any],
    volume_num: Optional[int],
    volume_total: Optional[int],
    volume_label: str,
    sub_part_num: Optional[int] = None,
) -> str:
    """Deterministic SHA-256 fingerprint of an EPUB's contents & metadata."""
    h = hashlib.sha256()
    cover_sig = ""
    cover_path_str = book.get("cover_path") or ""
    if bool(epub_options.get("include_cover", True)) and cover_path_str:
        cp = Path(cover_path_str)
        if cp.is_file():
            st = cp.stat()
            cover_sig = f"{cp.name}:{st.st_size}:{int(st.st_mtime)}"

    header = {
        "title": book.get("title", ""),
        "author": book.get("author", ""),
        "description": book.get("description", ""),
        "tags": book.get("tags", ""),
        "source_url": book.get("source_url", ""),
        "cover": cover_sig,
        "include_info_page": bool(epub_options.get("include_info_page", True)),
        "include_cover": bool(epub_options.get("include_cover", True)),
        "epub_language": str(epub_options.get("epub_language") or "en"),
        "custom_css": str(epub_options.get("custom_css") or ""),
        "volume_num": volume_num,
        "volume_total": volume_total,
        "volume_label": volume_label,
        "series_index": _resolve_series_index(volume_label, volume_num, sub_part_num=sub_part_num)
        if (volume_num is not None or volume_label)
        else "",
    }
    h.update(json.dumps(header, sort_keys=True).encode("utf-8"))
    for ch in chapters:
        h.update(b"\x00")
        h.update(str(ch.get("title") or "").encode("utf-8"))
        h.update(b"\x01")
        h.update(str(ch.get("content_html") or "").encode("utf-8"))
    return h.hexdigest()


def _load_hash_map(book_id: Any, hash_dir: Path) -> Dict[str, str]:
    path = hash_dir / f"book_{book_id}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_hash_map(book_id: Any, hash_dir: Path, mapping: Dict[str, str]) -> None:
    try:
        hash_dir.mkdir(parents=True, exist_ok=True)
        path = hash_dir / f"book_{book_id}.json"
        path.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
    except OSError:
        pass


def _remove_stale_epub_and_empty_dirs(old_path: Path, output_root: Optional[Path] = None) -> None:
    """Remove an obsolete EPUB file and prune any empty book/author subfolders under output_root."""
    try:
        old_path.unlink(missing_ok=True)
    except OSError:
        return

    if output_root is None:
        return
    try:
        root_resolved = output_root.resolve()
        parent = old_path.parent.resolve()
    except OSError:
        return

    while parent != root_resolved and root_resolved in parent.parents:
        try:
            entries = list(parent.iterdir())
        except OSError:
            break
        # If only a cover sidecar remains with no EPUBs/subfolders, remove the orphaned sidecar too
        if entries and all(p.is_file() and p.name in ("cover.jpg", "cover.png") for p in entries):
            for p in entries:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            entries = []
        if not entries:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        else:
            break


def cleanup_book_epubs(
    book_id: Any,
    epub_path: str = "",
    output_dir: str = "",
    hash_dir: Optional[Path] = None,
) -> int:
    """Delete all generated EPUB files (including all split volumes) for a book."""
    active_hash_dir = hash_dir or EPUB_HASHES_DIR
    stored_hashes = _load_hash_map(book_id, active_hash_dir)
    candidates = set(stored_hashes.keys())
    if epub_path:
        candidates.add(epub_path)

    output_root = Path(output_dir) if output_dir else None
    removed = 0
    for path_str in candidates:
        p = Path(path_str)
        if p.is_file():
            _remove_stale_epub_and_empty_dirs(p, output_root=output_root)
            removed += 1

    try:
        (active_hash_dir / f"book_{book_id}.json").unlink(missing_ok=True)
    except OSError:
        pass
    return removed


def scan_library_cleanup(
    books: List[Dict[str, Any]],
    output_dir: str,
    hash_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Scan output_dir and identify obsolete/superseded/unlinked EPUBs and empty folders
    with plain-English explanations for user-confirmed cleanup. Does not modify disk.
    """
    output_root = Path(output_dir)
    if not output_root.is_dir():
        return {
            "output_dir": str(output_root),
            "items": [],
            "recommended_count": 0,
            "total_bytes": 0,
        }

    root_resolved = output_root.resolve()
    active_hash_dir = hash_dir or EPUB_HASHES_DIR

    # Gather all currently active EPUB paths across all monitored books
    active_paths = set()
    book_matchers: List[Tuple[str, str, Dict[str, Any]]] = []
    for b in books:
        hmap = _load_hash_map(b["id"], active_hash_dir)
        if hmap:
            for p_str in hmap.keys():
                try:
                    active_paths.add(Path(p_str).resolve())
                except OSError:
                    pass
        elif b.get("epub_path"):
            try:
                active_paths.add(Path(b["epub_path"]).resolve())
            except OSError:
                pass

        safe_title = sanitize_filename(b.get("title") or "", "Untitled Book").lower()
        overrides = b.get("book_settings") or {}
        raw_custom = str(overrides.get("custom_filename") or "").strip()
        if raw_custom.lower().endswith(".epub"):
            raw_custom = raw_custom[:-5].strip()
        safe_custom = sanitize_filename(raw_custom, "").lower() if raw_custom else ""
        book_matchers.append((safe_title, safe_custom, b))

    def _match_book(stem_lower: str) -> Optional[Dict[str, Any]]:
        best_book: Optional[Dict[str, Any]] = None
        best_len = 0
        for safe_title, safe_custom, b in book_matchers:
            for prefix in (safe_custom, safe_title):
                if not prefix:
                    continue
                if stem_lower == prefix or stem_lower.startswith(prefix + " - "):
                    if len(prefix) > best_len:
                        best_len = len(prefix)
                        best_book = b
        return best_book

    split_marker_re = re.compile(r"\s-\s(?:chapters\s+\d+|vol\.?\s*\d+|book\s+|part\s+\d+)", re.IGNORECASE)
    items: List[Dict[str, Any]] = []

    for epub_file in sorted(output_root.rglob("*.epub")):
        if not epub_file.is_file() or epub_file.name.startswith("."):
            continue
        try:
            resolved = epub_file.resolve()
            rel_posix = resolved.relative_to(root_resolved).as_posix()
            size_bytes = epub_file.stat().st_size
        except (OSError, ValueError):
            continue

        if resolved in active_paths:
            continue

        stem_lower = epub_file.stem.lower()
        matched = _match_book(stem_lower)
        if matched is not None:
            if split_marker_re.search(epub_file.stem):
                category = "superseded_split"
                reason = (
                    f"Superseded split EPUB for '{matched['title']}' — replaced by a newer "
                    "chapter range or updated split/folder settings."
                )
            else:
                category = "old_layout_epub"
                reason = (
                    f"Previous EPUB for '{matched['title']}' left behind in an older folder "
                    "or unsplit layout after rebuilding."
                )
            items.append(
                {
                    "path": rel_posix,
                    "kind": "file",
                    "category": category,
                    "book_title": matched["title"],
                    "size_bytes": size_bytes,
                    "recommended": True,
                    "reason": reason,
                }
            )
        else:
            items.append(
                {
                    "path": rel_posix,
                    "kind": "file",
                    "category": "orphaned_epub",
                    "book_title": "",
                    "size_bytes": size_bytes,
                    "recommended": False,
                    "reason": (
                        "Not linked to any book currently in NovelSync (may be from a deleted "
                        "book or a file you placed here manually)."
                    ),
                }
            )

    # Find empty subdirectories (or directories containing only orphaned cover sidecars)
    all_dirs = [p for p in output_root.rglob("*") if p.is_dir()]
    all_dirs.sort(key=lambda p: len(p.parts), reverse=True)
    for d in all_dirs:
        try:
            entries = [e for e in d.iterdir() if not e.name.startswith(".")]
            rel_posix = d.resolve().relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            continue
        if not entries or all(e.is_file() and e.name in ("cover.jpg", "cover.png") for e in entries):
            reason = (
                "Empty folder left behind after moving or removing EPUBs."
                if not entries
                else "Folder contains only a leftover cover image with no EPUBs remaining."
            )
            items.append(
                {
                    "path": rel_posix,
                    "kind": "dir",
                    "category": "empty_dir",
                    "book_title": "",
                    "size_bytes": 0,
                    "recommended": True,
                    "reason": reason,
                }
            )

    order_rank = {"old_layout_epub": 0, "superseded_split": 1, "empty_dir": 2, "orphaned_epub": 3}
    items.sort(key=lambda it: (order_rank.get(it["category"], 9), it["path"].lower()))

    return {
        "output_dir": str(output_root),
        "items": items,
        "recommended_count": sum(1 for it in items if it["recommended"]),
        "total_bytes": sum(it["size_bytes"] for it in items),
    }


def execute_library_cleanup(
    rel_paths: List[str],
    output_dir: str,
) -> Dict[str, Any]:
    """Delete only the user-confirmed relative paths strictly inside output_dir."""
    output_root = Path(output_dir)
    if not output_root.is_dir():
        return {"deleted_files": 0, "deleted_dirs": 0, "freed_bytes": 0}

    root_resolved = output_root.resolve()
    deleted_files = 0
    deleted_dirs = 0
    freed_bytes = 0

    file_targets: List[Path] = []
    dir_targets: List[Path] = []
    for raw_rel in rel_paths:
        if not raw_rel or not isinstance(raw_rel, str):
            continue
        try:
            candidate = (output_root / raw_rel).resolve()
        except OSError:
            continue
        if candidate == root_resolved or root_resolved not in candidate.parents:
            continue
        if candidate.is_file():
            file_targets.append(candidate)
        elif candidate.is_dir():
            dir_targets.append(candidate)

    for f in file_targets:
        try:
            freed_bytes += f.stat().st_size
        except OSError:
            pass
        _remove_stale_epub_and_empty_dirs(f, output_root=output_root)
        deleted_files += 1

    dir_targets.sort(key=lambda p: len(p.parts), reverse=True)
    for d in dir_targets:
        if not d.exists():
            continue
        try:
            entries = [e for e in d.iterdir() if not e.name.startswith(".")]
            if entries and all(e.is_file() and e.name in ("cover.jpg", "cover.png") for e in entries):
                for e in entries:
                    e.unlink(missing_ok=True)
                entries = []
            if not entries:
                d.rmdir()
                deleted_dirs += 1
        except OSError:
            pass

    return {
        "deleted_files": deleted_files,
        "deleted_dirs": deleted_dirs,
        "freed_bytes": freed_bytes,
    }


def build_epubs(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    output_dir: str,
    layout: str = "flat",
    epub_options: Optional[Dict[str, Any]] = None,
    hash_dir: Optional[Path] = None,
    force_rewrite: bool = False,
) -> List[Path]:
    """
    Generate one EPUB (or multiple EPUBs when split_by_book=True and/or split_every_n_chapters > 0).
    Skips rewriting any existing volume EPUB whose content fingerprint hasn't changed (unless
    force_rewrite=True), so BookOrbit doesn't reset progress on completed volumes.
    Returns the list of generated/verified EPUB paths.
    """
    opts = epub_options or {}
    split_by_book = bool(opts.get("split_by_book", False))
    try:
        split_n = int(opts.get("split_every_n_chapters") or 0)
    except (ValueError, TypeError):
        split_n = 0

    # Build list of (volume_label, volume_num, volume_total, sub_part_num, vol_chapters) specs
    specs: List[Tuple[str, Optional[int], Optional[int], Optional[int], List[Dict[str, Any]]]] = []

    if split_by_book and chapters:
        resolved_vols = resolve_chapter_volumes(chapters)
        if any(resolved_vols):
            ordered_groups: List[Tuple[str, List[Dict[str, Any]]]] = []
            group_map: Dict[str, List[Dict[str, Any]]] = {}
            for ch, lbl in zip(chapters, resolved_vols):
                key_lbl = lbl or "Ongoing"
                if key_lbl not in group_map:
                    group_map[key_lbl] = []
                    ordered_groups.append((key_lbl, group_map[key_lbl]))
                group_map[key_lbl].append(ch)

            if len(ordered_groups) >= 2:
                # Track highest explicit book number seen so an 'Ongoing' trailing group
                # gets series_index = prev_book_num + 1 (e.g. 8 after Book 7)
                expanded: List[Tuple[str, Optional[int], Optional[int], List[Dict[str, Any]]]] = []
                cursor = 1
                last_explicit_book_num: Optional[int] = None
                for vol_label, vol_chapters in ordered_groups:
                    bnum_here = extract_series_number(vol_label)
                    if bnum_here is not None:
                        last_explicit_book_num = bnum_here
                        fallback_idx: Optional[int] = None
                    elif last_explicit_book_num is not None:
                        last_explicit_book_num += 1
                        fallback_idx = last_explicit_book_num
                    else:
                        fallback_idx = None

                    if split_n > 0 and len(vol_chapters) > split_n:
                        sub_chunks = [
                            vol_chapters[i : i + split_n]
                            for i in range(0, len(vol_chapters), split_n)
                        ]
                        for part_idx, sub_chunk in enumerate(sub_chunks, start=1):
                            ch_range = _chapter_range_label(sub_chunk, fallback_start=cursor)
                            expanded.append((f"{vol_label} - {ch_range}", fallback_idx, part_idx, sub_chunk))
                            cursor += len(sub_chunk)
                    else:
                        ch_range = _chapter_range_label(vol_chapters, fallback_start=cursor)
                        expanded.append((f"{vol_label} - {ch_range}", fallback_idx, None, vol_chapters))
                        cursor += len(vol_chapters)
                total_vols = len(expanded)
                for vol_idx, (vol_label, fallback_idx, sub_part_num, vol_chapters) in enumerate(expanded, start=1):
                    eff_vol_num = fallback_idx if fallback_idx is not None else vol_idx
                    specs.append((vol_label, eff_vol_num, total_vols, sub_part_num, vol_chapters))

    if not specs:
        if split_n > 0 and len(chapters) > split_n:
            chunks = [chapters[i : i + split_n] for i in range(0, len(chapters), split_n)]
            total_vols = len(chunks)
            cursor = 1
            for vol_idx, chunk in enumerate(chunks, start=1):
                ch_range = _chapter_range_label(chunk, fallback_start=cursor)
                specs.append((ch_range, vol_idx, total_vols, None, chunk))
                cursor += len(chunk)
        else:
            specs.append(("", None, None, None, chapters))

    active_hash_dir = hash_dir or EPUB_HASHES_DIR
    stored_hashes = _load_hash_map(book["id"], active_hash_dir)
    new_hashes: Dict[str, str] = {}
    custom_filename = str(opts.get("custom_filename") or "")

    paths: List[Path] = []
    for vol_label, vol_num, vol_total, sub_part_num, vol_chapters in specs:
        target_path = resolve_epub_path(
            output_dir,
            layout,
            book["title"],
            book["author"],
            custom_filename=custom_filename,
            volume_num=vol_num,
            volume_label=vol_label,
        )
        # Note: exclude vol_total from fingerprint when volume is unchanged so adding Book 3
        # doesn't unnecessarily rewrite Book 1 and Book 2 on disk!
        fp = _compute_volume_fingerprint(
            book,
            vol_chapters,
            opts,
            volume_num=vol_num,
            volume_total=None,
            volume_label=vol_label,
            sub_part_num=sub_part_num,
        )
        key = str(target_path)
        if not force_rewrite and target_path.is_file() and stored_hashes.get(key) == fp:
            new_hashes[key] = fp
            paths.append(target_path)
            continue

        written = _write_single_epub(
            book,
            vol_chapters,
            output_dir=output_dir,
            layout=layout,
            epub_options=opts,
            volume_num=vol_num,
            volume_total=vol_total,
            volume_label=vol_label,
            sub_part_num=sub_part_num,
        )
        new_hashes[str(written)] = fp
        paths.append(written)

    if new_hashes != stored_hashes:
        _save_hash_map(book["id"], active_hash_dir, new_hashes)

    return paths


def build_epub(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    output_dir: str,
    layout: str = "flat",
    epub_options: Optional[Dict[str, Any]] = None,
) -> Path:
    """Backwards-compatible wrapper returning the primary (first) EPUB path."""
    paths = build_epubs(book, chapters, output_dir=output_dir, layout=layout, epub_options=epub_options)
    return paths[0]
