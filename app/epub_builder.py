import html
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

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
) -> Path:
    base = Path(output_dir)
    raw_name = (custom_filename or "").strip()
    if raw_name.lower().endswith(".epub"):
        raw_name = raw_name[:-5].strip()
    safe_filename = sanitize_filename(raw_name or title, "Untitled Book")
    safe_title = sanitize_filename(title, "Untitled Book")
    safe_author = sanitize_filename(author, "Unknown Author")

    if layout == "author_book_folder":
        return base / safe_author / safe_title / f"{safe_filename}.epub"
    if layout == "book_folder":
        return base / safe_title / f"{safe_filename}.epub"
    # Default: flat
    return base / f"{safe_filename}.epub"


def build_epub(
    book: Dict[str, Any],
    chapters: List[Dict[str, Any]],
    output_dir: str,
    layout: str = "flat",
    epub_options: Optional[Dict[str, Any]] = None,
) -> Path:
    """
    Generate an EPUB from the book metadata and all included (downloaded & non-ignored) chapters.
    Writes atomically to avoid leaving a partial file for BookOrbit to scan.
    """
    opts = epub_options or {}
    custom_filename = str(opts.get("custom_filename") or "")
    include_info_page = bool(opts.get("include_info_page", True))
    include_cover = bool(opts.get("include_cover", True))
    language = str(opts.get("epub_language") or "en").strip() or "en"
    custom_css = str(opts.get("custom_css") or "").strip()

    target_path = resolve_epub_path(
        output_dir, layout, book["title"], book["author"], custom_filename=custom_filename
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)

    ebook = epub.EpubBook()
    ebook.set_identifier(f"novelorbit-{book['id']}-{book['source_url']}")
    ebook.set_title(book["title"])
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
        esc_title = html.escape(book["title"])
        esc_author = html.escape(book["author"] or "Unknown")
        esc_source = html.escape(book.get("source_url") or "")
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
