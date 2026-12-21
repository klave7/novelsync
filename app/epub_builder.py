import html
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ebooklib import epub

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
            display_title = f"{book['title']} — {volume_label}"
    elif volume_num is not None:
        display_title = f"{book['title']} — Vol. {volume_num}"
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
    ebook.set_identifier(f"booksync-{book['id']}{vol_suffix}-{book['source_url']}")
    ebook.set_title(display_title)
    ebook.set_language(language)
    ebook.add_author(book["author"] or "Unknown")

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


def build_epubs(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    output_dir: str,
    layout: str = "flat",
    epub_options: Optional[Dict[str, Any]] = None,
) -> List[Path]:
    """
    Generate one EPUB (or multiple EPUBs when split_by_book=True or split_every_n_chapters > 0).
    Returns the list of generated EPUB paths.
    """
    opts = epub_options or {}
    split_by_book = bool(opts.get("split_by_book", False))

    if split_by_book and chapters:
        # Group chapters in reading order by detected volume_title
        first_labeled = next(
            ((ch.get("volume_title") or "").strip() for ch in chapters if (ch.get("volume_title") or "").strip()),
            "",
        )
        if first_labeled:
            ordered_groups: List[Tuple[str, List[Dict[str, Any]]]] = []
            group_map: Dict[str, List[Dict[str, Any]]] = {}
            current_label = first_labeled
            for ch in chapters:
                lbl = (ch.get("volume_title") or "").strip()
                if lbl:
                    current_label = lbl
                if current_label not in group_map:
                    group_map[current_label] = []
                    ordered_groups.append((current_label, group_map[current_label]))
                group_map[current_label].append(ch)

            if len(ordered_groups) >= 2:
                total_vols = len(ordered_groups)
                paths: List[Path] = []
                for vol_idx, (vol_label, vol_chapters) in enumerate(ordered_groups, start=1):
                    paths.append(
                        _write_single_epub(
                            book,
                            vol_chapters,
                            output_dir=output_dir,
                            layout=layout,
                            epub_options=opts,
                            volume_num=vol_idx,
                            volume_total=total_vols,
                            volume_label=vol_label,
                        )
                    )
                return paths

    try:
        split_n = int(opts.get("split_every_n_chapters") or 0)
    except (ValueError, TypeError):
        split_n = 0

    if split_n > 0 and len(chapters) > split_n:
        chunks = [chapters[i : i + split_n] for i in range(0, len(chapters), split_n)]
        total_vols = len(chunks)
        paths = []
        for vol_idx, chunk in enumerate(chunks, start=1):
            paths.append(
                _write_single_epub(
                    book,
                    chunk,
                    output_dir=output_dir,
                    layout=layout,
                    epub_options=opts,
                    volume_num=vol_idx,
                    volume_total=total_vols,
                )
            )
        return paths

    return [
        _write_single_epub(
            book,
            chapters,
            output_dir=output_dir,
            layout=layout,
            epub_options=opts,
        )
    ]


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
