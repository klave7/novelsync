import difflib
import hashlib
import html as html_lib
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from app.book_structure import extract_book_label_from_title, extract_chapter_number
from app.cleaner import clean_chapter_html
from app.config import DATA_DIR
from app.database import add_log, db_session, get_all_settings, get_effective_book_settings, utc_now_iso

STAGED_IMPORTS_DIR = DATA_DIR / "tmp_imports"

FRONTMATTER_NAME_RE = re.compile(
    r"(?:^|/)(?:nav|toc|ncx|cover|titlepage|title_page|copyright|colophon|info|information|about|dedication|epigraph)\b",
    re.IGNORECASE,
)
FRONTMATTER_TITLE_RE = re.compile(
    r"^(?:table\s+of\s+contents|contents|cover|title\s*page|copyright|about\s+(?:the\s+)?(?:book|author)|information|nav(?:igation)?)$",
    re.IGNORECASE,
)


@dataclass
class ExtractedEpubChapter:
    index: int
    title: str
    content_html: str
    word_count: int
    source_href: str


def _normalize_title(title: str) -> str:
    s = (title or "").lower().strip()
    s = re.sub(r"[\u2013\u2014\-_:;|/\\.,!?\'\"`\[\]\(\)]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _flatten_toc_titles(toc_items: Any) -> Dict[str, str]:
    """Map normalized href (without fragment) -> TOC display title."""
    mapping: Dict[str, str] = {}

    def _walk(items: Any) -> None:
        if not items:
            return
        if isinstance(items, (list, tuple)):
            for entry in items:
                if isinstance(entry, tuple) and len(entry) >= 2:
                    section, children = entry[0], entry[1]
                    _walk(section)
                    _walk(children)
                else:
                    _walk(entry)
            return
        href = getattr(items, "href", None)
        title = getattr(items, "title", None)
        if href and title:
            clean_href = str(href).split("#", 1)[0].lstrip("./")
            clean_title = re.sub(r"\s+", " ", str(title)).strip()
            if clean_href and clean_title and clean_href not in mapping:
                mapping[clean_href] = clean_title
                base = Path(clean_href).name
                if base not in mapping:
                    mapping[base] = clean_title

    _walk(toc_items)
    return mapping


def _extract_epub_title(ebook: epub.EpubBook, filename: str = "") -> str:
    try:
        titles = ebook.get_metadata("DC", "title")
        if titles and titles[0] and titles[0][0]:
            return str(titles[0][0]).strip()
    except Exception:
        pass
    if filename:
        return Path(filename).stem.strip()
    return ""


def extract_chapters_from_epub(epub_path: Path, filename: str = "") -> Tuple[str, List[ExtractedEpubChapter]]:
    """
    Parse an EPUB file in spine order and extract its story chapters.
    Skips obvious front-matter/navigation/cover/info documents.
    """
    ebook = epub.read_epub(str(epub_path))
    epub_title = _extract_epub_title(ebook, filename=filename)
    toc_map = _flatten_toc_titles(ebook.toc)

    items_by_id: Dict[str, Any] = {}
    for item in ebook.get_items_of_type(ITEM_DOCUMENT):
        items_by_id[item.get_id()] = item

    ordered_items: List[Any] = []
    seen_ids = set()
    for spine_entry in ebook.spine or []:
        item_id = spine_entry[0] if isinstance(spine_entry, tuple) else spine_entry
        if item_id in items_by_id and item_id not in seen_ids:
            seen_ids.add(item_id)
            ordered_items.append(items_by_id[item_id])
    for item_id, item in items_by_id.items():
        if item_id not in seen_ids:
            ordered_items.append(item)

    extracted: List[ExtractedEpubChapter] = []
    for item in ordered_items:
        raw_name = (item.get_name() or "").lstrip("./")
        base_name = Path(raw_name).name

        try:
            raw_bytes = item.get_content()
            html_text = raw_bytes.decode("utf-8", errors="replace")
        except Exception:
            continue

        soup = BeautifulSoup(html_text, "lxml")
        body = soup.find("body") or soup

        # Determine chapter title: TOC entry > first heading > <title> > filename
        toc_title = toc_map.get(raw_name) or toc_map.get(base_name) or ""
        heading = body.find(["h1", "h2", "h3"])
        heading_text = re.sub(r"\s+", " ", heading.get_text(" ")).strip() if heading else ""
        head_title_el = soup.find("title")
        head_title = re.sub(r"\s+", " ", head_title_el.get_text(" ")).strip() if head_title_el else ""

        title = toc_title or heading_text or head_title or Path(base_name).stem

        # Strip scripts/styles/nav before counting words
        for bad in body.find_all(["script", "style", "nav"]):
            bad.decompose()

        plain_text = re.sub(r"\s+", " ", body.get_text(" ")).strip()
        word_count = len(plain_text.split()) if plain_text else 0

        # Skip empty documents, cover/nav/info/TOC pages
        if word_count == 0:
            continue
        if FRONTMATTER_TITLE_RE.match(title):
            continue
        if FRONTMATTER_NAME_RE.search(raw_name) and word_count < 400:
            continue
        # Skip NovelSync/WebToEpub info page if it contains source metadata box and little text
        if body.select_one(".book-meta-box") and word_count < 600:
            continue

        # Remove duplicate top heading if it repeats the chapter title
        if heading is not None and _normalize_title(heading_text) == _normalize_title(title):
            heading.decompose()

        inner_html = body.decode_contents().strip()
        if not inner_html:
            continue

        extracted.append(
            ExtractedEpubChapter(
                index=len(extracted),
                title=title,
                content_html=inner_html,
                word_count=word_count,
                source_href=raw_name,
            )
        )

    return epub_title, extracted


def cleanup_old_staged_imports(max_age_seconds: int = 3600) -> None:
    if not STAGED_IMPORTS_DIR.is_dir():
        return
    cutoff = time.time() - max_age_seconds
    for p in STAGED_IMPORTS_DIR.glob("*.epub"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def stage_uploaded_epub(raw_bytes: bytes, filename: str = "upload.epub") -> Tuple[str, Path]:
    cleanup_old_staged_imports()
    STAGED_IMPORTS_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    staged_path = STAGED_IMPORTS_DIR / f"{token}.epub"
    staged_path.write_bytes(raw_bytes)
    return token, staged_path


def get_staged_epub_path(token: str) -> Optional[Path]:
    if not token or not re.fullmatch(r"[a-f0-9]{32}", token):
        return None
    p = STAGED_IMPORTS_DIR / f"{token}.epub"
    return p if p.is_file() else None


HTML_TAG_RE = re.compile(r"<[^>]+>")
GENERIC_CHAPTER_TITLE_RE = re.compile(
    r"^(?:(?:chapter|ch|chap|episode|ep|part|pt)\s*)?"
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|i|ii|iii|iv|v|vi|vii|viii|ix|x)$"
    r"|^(?:prologue|epilogue|interlude|afterword|preface|introduction)$",
    re.IGNORECASE,
)


def _extract_normalized_words(html_str: str) -> List[str]:
    if not html_str:
        return []
    text = html_lib.unescape(HTML_TAG_RE.sub(" ", html_str))
    cleaned = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return cleaned.split() if cleaned else []


def _content_sha1(words: Sequence[str]) -> str:
    if len(words) < 25:
        return ""
    return hashlib.sha1(" ".join(words).encode("utf-8")).hexdigest()


def _build_shingles(words: Sequence[str], size: int = 8, max_shingles: int = 80) -> Set[str]:
    n = len(words)
    if n < size:
        return set()
    total_windows = n - size + 1
    step = max(1, total_windows // max_shingles)
    return {" ".join(words[i : i + size]) for i in range(0, total_windows, step)}


def _is_generic_chapter_title(title: str) -> bool:
    nt = _normalize_title(title)
    return bool(nt and GENERIC_CHAPTER_TITLE_RE.match(nt))


def match_epub_chapters(
    epub_chapters: Sequence[ExtractedEpubChapter],
    existing_chapters: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str]:
    """
    Match extracted EPUB chapters against existing DB chapters for a book.
    Combines text-content fingerprinting (catches renamed duplicates and prevents false
    matches when books reset chapter numbering like Book 1 Ch 1 vs Book 2 Ch 1) with
    normalized title, chapter number, and fuzzy title matching.
    Returns (match_entries, suggested_placement) where suggested_placement is 'smart', 'before', or 'after'.
    """
    by_norm_title: Dict[str, List[Dict[str, Any]]] = {}
    by_ch_num: Dict[int, List[Dict[str, Any]]] = {}
    existing_norm_pairs: List[Tuple[str, Dict[str, Any]]] = []
    by_id: Dict[int, Dict[str, Any]] = {}

    # Content-fingerprint indexes for existing downloaded chapters
    by_content_hash: Dict[str, List[Dict[str, Any]]] = {}
    shingle_index: Dict[str, Set[int]] = {}
    existing_shingles: Dict[int, Set[str]] = {}
    existing_word_counts: Dict[int, int] = {}

    for ch in existing_chapters:
        cid = int(ch["id"])
        by_id[cid] = ch
        nt = _normalize_title(ch.get("title") or "")
        if nt:
            by_norm_title.setdefault(nt, []).append(ch)
            existing_norm_pairs.append((nt, ch))
        cnum = extract_chapter_number(ch.get("title") or "")
        if cnum is not None:
            by_ch_num.setdefault(cnum, []).append(ch)

        if ch.get("downloaded") and ch.get("content_html"):
            words = _extract_normalized_words(ch.get("content_html") or "")
            existing_word_counts[cid] = len(words)
            chash = _content_sha1(words)
            if chash:
                by_content_hash.setdefault(chash, []).append(ch)
            shingles = _build_shingles(words)
            if shingles:
                existing_shingles[cid] = shingles
                for sh in shingles:
                    shingle_index.setdefault(sh, set()).add(cid)

    used_existing_ids: Set[int] = set()
    entries: List[Dict[str, Any]] = []

    def _has_contradictory_content(
        ep_words_len: int,
        ep_shingles: Set[str],
        cand: Dict[str, Any],
    ) -> bool:
        """Return True if both chapters have substantial text (>= 80 words) with zero overlap."""
        cid = int(cand["id"])
        if not cand.get("downloaded"):
            return False
        ex_len = existing_word_counts.get(cid, 0)
        if ep_words_len < 80 or ex_len < 80:
            return False
        ex_sh = existing_shingles.get(cid)
        if not ep_shingles or not ex_sh:
            return False
        return len(ep_shingles & ex_sh) == 0

    for ep in epub_chapters:
        nt = _normalize_title(ep.title)
        ep_words = _extract_normalized_words(ep.content_html)
        ep_words_len = len(ep_words)
        ep_hash = _content_sha1(ep_words)
        ep_shingles = _build_shingles(ep_words)
        ep_is_generic = _is_generic_chapter_title(ep.title)

        matched: Optional[Dict[str, Any]] = None
        match_reason = ""

        # 0a. Exact normalized text content match (catches duplicates even if renamed)
        if ep_hash and ep_hash in by_content_hash:
            for cand in by_content_hash[ep_hash]:
                if cand["id"] not in used_existing_ids:
                    matched = cand
                    match_reason = "Identical text content"
                    break

        # 0b. High-overlap text shingle match (catches renamed duplicates even with minor edits / author notes)
        if matched is None and len(ep_shingles) >= 5:
            hit_counts: Dict[int, int] = {}
            for sh in ep_shingles:
                for cid in shingle_index.get(sh, ()):
                    if cid not in used_existing_ids:
                        hit_counts[cid] = hit_counts.get(cid, 0) + 1
            if hit_counts:
                best_cid, best_hits = max(hit_counts.items(), key=lambda kv: kv[1])
                denom = max(1, min(len(ep_shingles), len(existing_shingles.get(best_cid, ()))))
                if best_hits >= 3 and (best_hits / denom) >= 0.20:
                    matched = by_id[best_cid]
                    match_reason = "Matching text content"

        # 1. Exact normalized title match (guarded against generic reset titles with totally different text)
        if matched is None and nt and nt in by_norm_title:
            for cand in by_norm_title[nt]:
                if cand["id"] in used_existing_ids:
                    continue
                if ep_is_generic and _has_contradictory_content(ep_words_len, ep_shingles, cand):
                    continue
                matched = cand
                match_reason = "Exact title match"
                break

        # 2. Unique chapter number match (guarded against per-book number resets with totally different text)
        if matched is None:
            ep_num = extract_chapter_number(ep.title)
            if ep_num is not None and len(by_ch_num.get(ep_num, [])) == 1:
                cand = by_ch_num[ep_num][0]
                if cand["id"] not in used_existing_ids:
                    if not _has_contradictory_content(ep_words_len, ep_shingles, cand):
                        matched = cand
                        match_reason = f"Chapter #{ep_num} match"

        # 3. High-confidence fuzzy title match (>= 0.86)
        if matched is None and nt and len(nt) >= 6:
            best_ratio = 0.0
            best_cand: Optional[Dict[str, Any]] = None
            for ex_nt, cand in existing_norm_pairs:
                if cand["id"] in used_existing_ids:
                    continue
                if ep_is_generic and _has_contradictory_content(ep_words_len, ep_shingles, cand):
                    continue
                ratio = difflib.SequenceMatcher(None, nt, ex_nt).ratio()
                if ratio > best_ratio:
                    best_ratio = ratio
                    best_cand = cand
            if best_cand is not None and best_ratio >= 0.86:
                matched = best_cand
                match_reason = f"Similar title ({int(round(best_ratio * 100))}%)"

        if matched is not None:
            used_existing_ids.add(matched["id"])
            if matched.get("downloaded"):
                action = "skip"
                selected = False
            else:
                action = "fill"
                selected = True
            entries.append(
                {
                    "index": ep.index,
                    "title": ep.title,
                    "word_count": ep.word_count,
                    "action": action,
                    "selected": selected,
                    "matched_chapter_id": int(matched["id"]),
                    "matched_chapter_order": int(matched.get("chapter_order") or 0),
                    "matched_chapter_title": matched.get("title") or "",
                    "match_reason": match_reason,
                }
            )
        else:
            entries.append(
                {
                    "index": ep.index,
                    "title": ep.title,
                    "word_count": ep.word_count,
                    "action": "insert",
                    "selected": True,
                    "matched_chapter_id": None,
                    "matched_chapter_order": None,
                    "matched_chapter_title": "",
                    "match_reason": "New (stub-protected archive)",
                }
            )

    # Determine suggested placement for unmatched chapters:
    # - If there are anchor matches, 'smart' places unmatched chapters around their anchors.
    # - If there are NO matches, compare chapter numbers: if EPUB ends before existing starts, 'before'.
    has_anchors = any(e["matched_chapter_id"] is not None for e in entries)
    if has_anchors:
        suggested_placement = "smart"
    else:
        ep_nums = [n for n in (extract_chapter_number(e["title"]) for e in entries) if n is not None]
        ex_nums = [n for n in (extract_chapter_number(c.get("title") or "") for c in existing_chapters) if n is not None]
        if ep_nums and ex_nums and max(ep_nums) < min(ex_nums):
            suggested_placement = "before"
        elif existing_chapters:
            # Typical stubbed-book upload: old EPUB contains earlier stubbed books
            suggested_placement = "before"
        else:
            suggested_placement = "after"

    return entries, suggested_placement


def preview_epub_import(
    book_id: int,
    epub_path: Path,
    filename: str = "",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    with db_session(db_path) as conn:
        book_row = conn.execute("SELECT id, title FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            raise ValueError("Book not found")
        existing_rows = conn.execute(
            "SELECT id, title, volume_title, chapter_order, content_html, downloaded, ignored, removed_upstream "
            "FROM chapters WHERE book_id = ? ORDER BY chapter_order ASC, id ASC",
            (book_id,),
        ).fetchall()
        existing = [dict(r) for r in existing_rows]

    epub_title, epub_chapters = extract_chapters_from_epub(epub_path, filename=filename)
    if not epub_chapters:
        raise ValueError("No readable story chapters were found inside this EPUB.")

    entries, suggested_placement = match_epub_chapters(epub_chapters, existing)

    detected_vol = (
        extract_book_label_from_title(epub_title)
        or extract_book_label_from_title(Path(filename).stem if filename else "")
    )

    new_count = sum(1 for e in entries if e["action"] == "insert")
    fill_count = sum(1 for e in entries if e["action"] == "fill")
    skip_count = sum(1 for e in entries if e["action"] == "skip")

    return {
        "book_id": book_id,
        "book_title": book_row["title"],
        "filename": filename,
        "epub_title": epub_title,
        "detected_volume_label": detected_vol,
        "suggested_placement": suggested_placement,
        "summary": {
            "total": len(entries),
            "new_count": new_count,
            "fill_count": fill_count,
            "duplicate_count": skip_count,
        },
        "chapters": entries,
    }


def commit_epub_import(
    book_id: int,
    epub_path: Path,
    selected_indices: Optional[Sequence[int]] = None,
    placement: str = "smart",
    volume_label: str = "",
    overwrite_existing: bool = False,
    filename: str = "",
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Import selected chapters from a staged EPUB into the book's SQLite chapter archive.
    - Unmatched chapters are inserted with downloaded=1, removed_upstream=1 (Stub-Protected).
    - Matched undownloaded chapters are filled in-place.
    - Matched already-downloaded chapters are skipped unless overwrite_existing=True.
    - Re-sequences chapter_order cleanly while preserving reading order.
    """
    with db_session(db_path) as conn:
        book_row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not book_row:
            raise ValueError("Book not found")
        book = dict(book_row)
        existing_rows = conn.execute(
            "SELECT id, title, volume_title, chapter_order, content_html, downloaded, ignored, removed_upstream "
            "FROM chapters WHERE book_id = ? ORDER BY chapter_order ASC, id ASC",
            (book_id,),
        ).fetchall()
        existing = [dict(r) for r in existing_rows]

    epub_title, epub_chapters = extract_chapters_from_epub(epub_path, filename=filename)
    if not epub_chapters:
        raise ValueError("No readable story chapters were found inside this EPUB.")

    entries, suggested_placement = match_epub_chapters(epub_chapters, existing)
    eff_placement = placement if placement in ("smart", "before", "after") else suggested_placement
    vol_override = (volume_label or "").strip()

    selected_set = set(int(i) for i in selected_indices) if selected_indices is not None else None
    ep_by_idx = {ep.index: ep for ep in epub_chapters}

    settings = get_all_settings(db_path)
    effective = get_effective_book_settings(book, settings)
    cleaner_opts = {
        "remove_empty_paragraphs": str(effective.get("remove_empty_paragraphs", "true")).lower() == "true",
        "remove_duplicate_chapter_title": str(effective.get("remove_duplicate_chapter_title", "true")).lower() == "true",
        "remove_hyperlinks": str(effective.get("remove_hyperlinks", "false")).lower() == "true",
        "skip_images": str(effective.get("skip_images", "false")).lower() == "true",
        "remove_site_spam": str(effective.get("remove_site_spam", "true")).lower() == "true",
        "site_spam_terms": effective.get("site_spam_terms", ""),
        "custom_remove_selectors": effective.get("custom_remove_selectors", ""),
        "custom_regex_removals": effective.get("custom_regex_removals", ""),
    }

    now = utc_now_iso()
    inserted_ids_with_pos: List[Tuple[int, int]] = []  # (ep_index, new_db_id)
    filled_count = 0
    overwritten_count = 0
    skipped_count = 0

    with db_session(db_path) as conn:
        for entry in entries:
            idx = entry["index"]
            ep = ep_by_idx[idx]
            is_selected = entry["selected"] if selected_set is None else (idx in selected_set)
            if not is_selected:
                skipped_count += 1
                continue

            cleaned_html, word_count = clean_chapter_html(
                ep.content_html,
                chapter_title=ep.title,
                options=cleaner_opts,
            )
            if not cleaned_html.strip():
                cleaned_html = ep.content_html
                word_count = ep.word_count

            matched_id = entry["matched_chapter_id"]
            if matched_id is not None:
                if entry["action"] == "skip" and not overwrite_existing:
                    skipped_count += 1
                    continue
                conn.execute(
                    """
                    UPDATE chapters
                    SET content_html = ?,
                        raw_html = CASE WHEN raw_html = '' THEN ? ELSE raw_html END,
                        word_count = ?,
                        downloaded = 1,
                        volume_title = CASE WHEN ? != '' AND volume_title = '' THEN ? ELSE volume_title END,
                        downloaded_at = ?
                    WHERE id = ? AND book_id = ?
                    """,
                    (
                        cleaned_html,
                        ep.content_html,
                        word_count,
                        vol_override,
                        vol_override,
                        now,
                        matched_id,
                        book_id,
                    ),
                )
                if entry["action"] == "skip":
                    overwritten_count += 1
                else:
                    filled_count += 1
            else:
                # Insert as Stub-Protected archived chapter (downloaded=1, removed_upstream=1)
                digest = hashlib.sha1(
                    f"{book_id}:{ep.title}:{ep.source_href}:{idx}:{word_count}".encode("utf-8")
                ).hexdigest()[:16]
                synthetic_url = f"epub-import://{book_id}/{digest}"
                # Avoid rare collision if re-importing
                existing_syn = conn.execute(
                    "SELECT id FROM chapters WHERE book_id = ? AND source_url = ?",
                    (book_id, synthetic_url),
                ).fetchone()
                if existing_syn:
                    synthetic_url = f"epub-import://{book_id}/{digest}-{uuid.uuid4().hex[:6]}"

                ch_vol = vol_override or extract_book_label_from_title(ep.title)
                cur = conn.execute(
                    """
                    INSERT INTO chapters (
                        book_id, remote_id, source_url, title, volume_title, chapter_order,
                        content_html, raw_html, word_count, downloaded, ignored,
                        removed_upstream, published_at, downloaded_at, created_at
                    )
                    VALUES (?, '', ?, ?, ?, 0, ?, ?, ?, 1, 0, 1, '', ?, ?)
                    """,
                    (
                        book_id,
                        synthetic_url,
                        ep.title,
                        ch_vol,
                        cleaned_html,
                        ep.content_html,
                        word_count,
                        now,
                        now,
                    ),
                )
                inserted_ids_with_pos.append((idx, int(cur.lastrowid)))

        # Re-sequence chapter_order cleanly if any new chapters were inserted
        if inserted_ids_with_pos:
            existing_order_ids = [int(c["id"]) for c in existing]
            if eff_placement == "before":
                final_order = [nid for _, nid in inserted_ids_with_pos] + existing_order_ids
            elif eff_placement == "after":
                final_order = existing_order_ids + [nid for _, nid in inserted_ids_with_pos]
            else:
                # Smart anchor-based placement:
                # Place each unmatched EPUB chapter right after the most recent matched anchor
                # (or before the first matched anchor if it appears earlier in the EPUB).
                anchor_by_ep_idx = {
                    e["index"]: int(e["matched_chapter_id"])
                    for e in entries
                    if e["matched_chapter_id"] is not None
                }
                if not anchor_by_ep_idx:
                    # Fallback to before/after based on suggested placement
                    if suggested_placement == "before":
                        final_order = [nid for _, nid in inserted_ids_with_pos] + existing_order_ids
                    else:
                        final_order = existing_order_ids + [nid for _, nid in inserted_ids_with_pos]
                else:
                    first_anchor_ep_idx = min(anchor_by_ep_idx.keys())
                    first_anchor_db_id = anchor_by_ep_idx[first_anchor_ep_idx]

                    before_first: List[int] = []
                    after_anchor: Dict[int, List[int]] = {}
                    last_anchor_db_id: Optional[int] = None
                    inserted_map = {ep_idx: db_id for ep_idx, db_id in inserted_ids_with_pos}

                    for e in entries:
                        ei = e["index"]
                        if ei in anchor_by_ep_idx:
                            last_anchor_db_id = anchor_by_ep_idx[ei]
                        elif ei in inserted_map:
                            nid = inserted_map[ei]
                            if last_anchor_db_id is None:
                                before_first.append(nid)
                            else:
                                after_anchor.setdefault(last_anchor_db_id, []).append(nid)

                    final_order = []
                    for ex_id in existing_order_ids:
                        if ex_id == first_anchor_db_id and before_first:
                            final_order.extend(before_first)
                            before_first = []
                        final_order.append(ex_id)
                        if ex_id in after_anchor:
                            final_order.extend(after_anchor[ex_id])
                    if before_first:
                        final_order = before_first + final_order

            for order_idx, cid in enumerate(final_order, start=1):
                conn.execute(
                    "UPDATE chapters SET chapter_order = ? WHERE id = ?",
                    (order_idx, cid),
                )

        conn.execute(
            "UPDATE books SET last_updated_at = ? WHERE id = ?",
            (now, book_id),
        )

    inserted_count = len(inserted_ids_with_pos)
    add_log(
        f"Imported EPUB '{filename or epub_title}' into '{book['title']}': "
        f"{inserted_count} new stub-protected, {filled_count} filled, "
        f"{overwritten_count} overwritten, {skipped_count} skipped.",
        level="success",
        book_id=book_id,
        db_path=db_path,
    )

    return {
        "status": "ok",
        "inserted": inserted_count,
        "filled": filled_count,
        "overwritten": overwritten_count,
        "skipped": skipped_count,
    }
