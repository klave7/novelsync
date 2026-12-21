import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

WORD_TO_NUM = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}

ROMAN_TO_NUM = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
    "XI": 11,
    "XII": 12,
    "XIII": 13,
    "XIV": 14,
    "XV": 15,
    "XVI": 16,
    "XVII": 17,
    "XVIII": 18,
    "XIX": 19,
    "XX": 20,
}

_NUM_TOKEN_PATTERN = (
    r"\d+"
    r"|XX|XIX|XVIII|XVII|XVI|XV|XIV|XIII|XII|XI|IX|VIII|VII|VI|IV|III|II|I|X|V"
    r"|Twenty|Nineteen|Eighteen|Seventeen|Sixteen|Fifteen|Fourteen|Thirteen"
    r"|Twelve|Eleven|Ten|Nine|Eight|Seven|Six|Five|Four|Three|Two|One"
)

# Explicit Book / Volume marker in chapter title, e.g.:
# "Book 1: Chapter 1", "Book #4", "[Book 2] The Storm", "Volume 3 - Ch 1", "Vol. II: Beginning", "Book One: Awakening"
EXPLICIT_BOOK_RE = re.compile(
    r"(?:^|[\[\(\-–—:\s|/])(Book|Volume|Vol\.?)\s*(?:#|No\.?\s*)?"
    r"(" + _NUM_TOKEN_PATTERN + r")"
    r"(?=$|[\]\)\s:\-–—.,|/;!?'\"’])",
    re.IGNORECASE,
)

# Shorthand prefixes at start of title: "B1C1", "B2 Ch 3", "Bk1-Ch4", "V2C10", "Vol2Ch1"
SHORTHAND_BOOK_RE = re.compile(
    r"^\s*(?:\[|\()?(B|Bk\.?|V|Vol\.?)\s*(\d{1,2})\s*(?:Ch?\.?|E|Ep\.?|\-|:|\.|/|\s)\s*\d+",
    re.IGNORECASE,
)

# Chapter number extraction for stub-gap detection
CHAPTER_NUM_RE = re.compile(
    r"(?:^|[\s:\-–—\[\(|])(?:Chapter|Ch\.?|Chap\.?|Ep\.?|Episode)\s*(\d{1,5})\b",
    re.IGNORECASE,
)
SHORTHAND_CH_NUM_RE = re.compile(
    r"^\s*(?:B|Bk\.?|V|Vol\.?)\s*\d{1,2}\s*C(?:h\.?)?\s*(\d{1,5})\b",
    re.IGNORECASE,
)
LEADING_NUM_RE = re.compile(r"^\s*(\d{1,5})\s*(?:[:.\-–—]|\s+\S)")

# Stub / Amazon KU divider notice patterns (specifically notices about stubbed/removed chapters)
STUB_NOTICE_RE = re.compile(
    r"(\bstub(bed|bing|s)?\b"
    r"|\bwhere\s+did\s+(the\s+)?chapters?\s+go\b"
    r"|\bchapters?\s+(have\s+been\s+)?removed\b)",
    re.IGNORECASE,
)

STUB_META_RE = re.compile(
    r"(\bstub(bed|bing)?\b|\bkindle\s+unlimited\b|\bamazon\s+ku\b)",
    re.IGNORECASE,
)


def _parse_book_token(token: str) -> Optional[int]:
    t = token.strip()
    if t.isdigit():
        n = int(t)
        return n if 1 <= n <= 99 else None
    low = t.lower()
    if low in WORD_TO_NUM:
        return WORD_TO_NUM[low]
    # Roman numerals only if originally uppercase (avoid matching pronoun "I" in lowercase/mixed)
    if t in ROMAN_TO_NUM:
        return ROMAN_TO_NUM[t]
    return None


def extract_book_label_from_title(title: str) -> str:
    """
    Extract a normalized book/volume label like 'Book 1' or 'Volume 2' from a chapter title,
    or '' if no book/volume indicator is present.
    """
    if not title:
        return ""

    m = EXPLICIT_BOOK_RE.search(title)
    if m:
        kind_raw = m.group(1).lower().rstrip(".")
        num = _parse_book_token(m.group(2))
        if num is not None:
            label_kind = "Volume" if kind_raw.startswith("vol") else "Book"
            return f"{label_kind} {num}"

    m2 = SHORTHAND_BOOK_RE.search(title)
    if m2:
        kind_raw = m2.group(1).lower().rstrip(".")
        num = int(m2.group(2))
        if 1 <= num <= 99:
            label_kind = "Volume" if kind_raw.startswith("v") else "Book"
            return f"{label_kind} {num}"

    return ""


def _extract_volume_kind_and_number(volume_title: str) -> Tuple[str, Optional[int]]:
    if not volume_title:
        return "Book", None
    m = EXPLICIT_BOOK_RE.search(volume_title)
    if m:
        kind_raw = m.group(1).lower().rstrip(".")
        label_kind = "Volume" if kind_raw.startswith("vol") else "Book"
        return label_kind, _parse_book_token(m.group(2))
    return "Book", None


BOOK_START_HINT_RE = re.compile(
    r"(?:\b(?:start|beginning|opening)\s+(?:of\s+)?(?:book|volume|vol\.?)\b"
    r"|\b(?:book|volume|vol\.?)\s*(?:\d+|XII|XI|IX|VIII|VII|VI|IV|III|II|I|X|V|One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|Eleven|Twelve)\s*(?:[:\-–—]\s*)?(?:start|beginning|prologue)\b"
    r"|\bprologue\b|\bchapter\s*1\b|\bch\.?\s*1\b)",
    re.IGNORECASE,
)

# Explicit end-of-book boundary markers in chapter titles, e.g.:
# "End of Book 4", "[END OF BOOK 7] Chapter 830", "Book 4 End", "Book 4 Finale", "End of Volume 2"
END_OF_BOOK_RE = re.compile(
    r"(?:"
    r"\bend\s+(?:of\s+)?(?:book|volume|vol\.?)\s*(?:\d+|XII|XI|IX|VIII|VII|VI|IV|III|II|I|X|V|One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|Eleven|Twelve)\b"
    r"|\b(?:book|volume|vol\.?)\s*(?:\d+|XII|XI|IX|VIII|VII|VI|IV|III|II|I|X|V|One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|Eleven|Twelve)\s*(?:[:\-–—]\s*)?(?:end|finale|conclusion)\b"
    r")",
    re.IGNORECASE,
)


def is_end_of_book_title(title: str) -> bool:
    """Return True if a chapter title explicitly marks the end of a book/volume."""
    return bool(title and END_OF_BOOK_RE.search(title))


def infer_volumes_from_titles(titles: Sequence[str]) -> List[str]:
    """
    Scan chapter titles in reading order to infer book/volume groupings.
    - Carries forward the current book label to subsequent unlabeled chapters.
    - Recognizes explicit "End of Book N" / "Book N End" markers:
        * Leading unlabeled chapters before "End of Book N" belong to Book N.
        * Unlabeled chapters immediately after "End of Book N" advance to Book N+1.
    - Recognizes an implicit Book 1 / Volume 1 when unlabeled chapters precede a
      confirmed Book 2+ / Volume 2+ start section (e.g. Ch 1-52 untagged, Ch 53+ tagged "Book 2").
    - Returns a list of volume titles (same length as `titles`), or all '' if fewer
      than 2 distinct books/volumes are found.
    """
    raw_labels = [extract_book_label_from_title(t) for t in titles]
    end_flags = [bool(lbl and is_end_of_book_title(t)) for lbl, t in zip(raw_labels, titles)]

    first_idx = next((i for i, lbl in enumerate(raw_labels) if lbl), None)
    if first_idx is None:
        return ["" for _ in titles]

    first_seen = raw_labels[first_idx]
    first_kind, first_num = _extract_volume_kind_and_number(first_seen)
    first_is_end = end_flags[first_idx]

    # Leading unlabeled chapters before the first marker:
    # - If the first marker is "End of Book N", those leading chapters ARE Book N.
    # - Otherwise, if the first marker is Book 2+ / Volume 2+, they are Book 1 / Volume 1.
    # - Otherwise (e.g. Prologue before Book 1), they belong to Book 1.
    implied_first_book = (
        not first_is_end
        and first_idx > 0
        and first_num is not None
        and first_num >= 2
    )
    leading_label = f"{first_kind} 1" if implied_first_book else first_seen

    filled: List[str] = []
    current = ""
    for lbl, is_end in zip(raw_labels, end_flags):
        if lbl:
            current = lbl
        assigned = current or leading_label
        filled.append(assigned)
        if is_end and lbl:
            kind, num = _extract_volume_kind_and_number(lbl)
            if num is not None:
                current = f"{kind} {num + 1}"

    distinct_final = {lbl for lbl in filled if lbl}
    if len(distinct_final) < 2:
        return ["" for _ in titles]

    # Guard against a single stray non-boundary mention (e.g. "Finding Book 2 in the Ruins"):
    # if only one raw label existed and it wasn't an End-of-Book boundary, require confirmation
    # (appears >= 2 times or has a book-start hint like "Chapter 1" / "Beginning of Book 2").
    distinct_raw = {lbl for lbl in raw_labels if lbl}
    if len(distinct_raw) < 2 and not first_is_end:
        confirmed_section = (
            raw_labels.count(first_seen) >= 2
            or bool(BOOK_START_HINT_RE.search(titles[first_idx] or ""))
        )
        if not confirmed_section:
            return ["" for _ in titles]

    return filled


def extract_chapter_number(title: str) -> Optional[int]:
    """Extract the primary chapter number from a chapter title, if present."""
    if not title:
        return None
    m = CHAPTER_NUM_RE.search(title)
    if m:
        return int(m.group(1))
    m2 = SHORTHAND_CH_NUM_RE.search(title)
    if m2:
        return int(m2.group(1))
    m3 = LEADING_NUM_RE.search(title)
    if m3:
        return int(m3.group(1))
    return None


def _find_leading_stub_cutoff(titles: Sequence[str]) -> int:
    """
    Detect a clear stub boundary near the start of a chapter list (first 15 chapters):
      1. A sequence-verified large forward chapter-number jump (>= 10 skipped from <= 20,
         e.g. Ch 5 -> Ch 180 -> Ch 181), returning the index of the first live chapter.
      2. An explicit stub/removal notice chapter (e.g. 'Book 1-3 Stubbed'), returning
         the index right after the notice.
    Returns 0 if no stub boundary is present.
    """
    if len(titles) < 3:
        return 0
    scan_limit = min(len(titles) - 1, 15)

    numbered: List[Tuple[int, int]] = []
    for idx in range(min(len(titles), scan_limit + 5)):
        num = extract_chapter_number(str(titles[idx] or ""))
        if num is not None:
            numbered.append((idx, num))

    for pos in range(len(numbered) - 1):
        prev_idx, prev_num = numbered[pos]
        curr_idx, curr_num = numbered[pos + 1]
        if curr_idx > scan_limit:
            break
        if prev_num > 20 or (curr_num - prev_num) < 10:
            continue
        for lookahead in range(pos + 2, min(pos + 4, len(numbered))):
            _, next_num = numbered[lookahead]
            if curr_num < next_num <= curr_num + 3:
                return curr_idx

    for idx in range(scan_limit):
        if STUB_NOTICE_RE.search(str(titles[idx] or "")):
            return idx + 1

    return 0


def resolve_chapter_volumes(chapters: Sequence[Dict[str, Any]]) -> List[str]:
    """
    Resolve an effective volume/book label for every chapter in reading order.
    - If chapters have explicit site-assigned volume_title values (e.g. RoyalRoad's
      built-in Books), preserve them AND never merge trailing unassigned chapters
      (e.g. ongoing Book 8 chapters not yet assigned a volume on RoyalRoad) into
      the previous finished book:
        * If an unassigned chapter's title names a book (e.g. '[START OF BOOK 8]'),
          use that label and carry it forward across subsequent unassigned chapters.
        * Otherwise, group trailing unassigned chapters under 'Ongoing'.
    - If no chapter has an explicit volume_title, fall back to infer_volumes_from_titles().
    - Never merges leading stubbed preview chapters (before a verified stub gap or stub
      notice) into the live book that follows the gap.
    """
    if not chapters:
        return []

    titles = [ch.get("title") or "" for ch in chapters]
    raw_vols = [(ch.get("volume_title") or "").strip() for ch in chapters]
    if not any(raw_vols):
        resolved = infer_volumes_from_titles(titles)
    else:
        resolved = []
        seen_explicit = False
        trailing_inferred = ""
        first_explicit_idx = next((i for i, v in enumerate(raw_vols) if v), 0)
        first_explicit = raw_vols[first_explicit_idx]
        first_kind, first_num = _extract_volume_kind_and_number(first_explicit)
        leading_fallback = (
            f"{first_kind} 1"
            if first_explicit_idx > 0 and first_num is not None and first_num >= 2
            else first_explicit
        )

        for ch, rv in zip(chapters, raw_vols):
            ch_title = ch.get("title") or ""
            if rv:
                seen_explicit = True
                trailing_inferred = ""
                resolved.append(rv)
                if is_end_of_book_title(ch_title):
                    end_lbl = extract_book_label_from_title(ch_title) or rv
                    kind, num = _extract_volume_kind_and_number(end_lbl)
                    if num is not None:
                        trailing_inferred = f"{kind} {num + 1}"
            elif not seen_explicit:
                # Leading unlabeled chapters before the first tagged book:
                # if the first tagged book is Book 2+, treat leading chapters as Book 1;
                # otherwise (e.g. Prologue before Book 1) keep them in Book 1.
                title_lbl = extract_book_label_from_title(ch_title)
                resolved.append(title_lbl or leading_fallback)
            else:
                # Unassigned chapter AFTER a tagged book — do NOT merge into the previous book!
                title_lbl = extract_book_label_from_title(ch_title)
                if title_lbl:
                    trailing_inferred = title_lbl
                resolved.append(trailing_inferred or "Ongoing")
                if title_lbl and is_end_of_book_title(ch_title):
                    kind, num = _extract_volume_kind_and_number(title_lbl)
                    if num is not None:
                        trailing_inferred = f"{kind} {num + 1}"

    # Safeguard: if stubbed preview chapters precede a verified stub gap / stub notice
    # and would otherwise be merged into the live book after the gap, separate them.
    # Only applies when all chapters before the cutoff share live_vol (i.e. no earlier
    # book boundary already separated them — prevents splitting a live book on a mid-book
    # stub announcement like "Book 4 Stubbed" posted inside Book 5).
    stub_cutoff = _find_leading_stub_cutoff(titles)
    if 0 < stub_cutoff < len(resolved):
        live_vol = resolved[stub_cutoff]
        if live_vol and all(v == live_vol for v in resolved[:stub_cutoff]):
            for i in range(stub_cutoff):
                resolved[i] = "Stub Preview"

    return resolved


def summarize_volumes(chapters: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return ordered list of detected volumes with chapter counts."""
    resolved = resolve_chapter_volumes(chapters)
    ordered: List[Dict[str, Any]] = []
    by_title: Dict[str, Dict[str, Any]] = {}
    for ch, vt in zip(chapters, resolved):
        if not vt:
            continue
        if vt not in by_title:
            entry = {"title": vt, "count": 0, "included_count": 0}
            by_title[vt] = entry
            ordered.append(entry)
        by_title[vt]["count"] += 1
        if ch.get("downloaded") and not ch.get("ignored"):
            by_title[vt]["included_count"] += 1
    return ordered


def _extract_volume_number(volume_title: str) -> Optional[int]:
    if not volume_title:
        return None
    m = EXPLICIT_BOOK_RE.search(volume_title)
    if m:
        return _parse_book_token(m.group(2))
    return None


def detect_stub_intro_chapters(
    book: Dict[str, Any],
    chapters: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Detect leftover intro/sample preview chapters at the start of a stubbed book
    (e.g., Book 1 Chapters 1-5 left online before a stub gap to Book 2+ / Chapter 62).

    Volume-aware and sequence-verified so it never sweeps into a non-stubbed live book
    or misfires on mid-book announcements / numbers in story titles.
    Never flags locally archived chapters (`downloaded == 1 and removed_upstream == 1`).

    Returns {"chapter_ids": List[int], "reason": str}.
    """
    if len(chapters) < 3:
        return {"chapter_ids": [], "reason": ""}

    def _eligible(ch: Dict[str, Any]) -> bool:
        return not (bool(ch.get("downloaded")) and bool(ch.get("removed_upstream")))

    resolved = resolve_chapter_volumes(chapters)
    vols = summarize_volumes(chapters)
    vol_counts: Dict[str, int] = {v["title"]: v["count"] for v in vols}
    has_multi_vols = len(vols) >= 2

    def _in_full_volume(idx: int) -> bool:
        vt = resolved[idx] if 0 <= idx < len(resolved) else ""
        return bool(vt and vol_counts.get(vt, 0) >= 15)

    # Signal 1 (Volume-aware): Leading partial volume(s) (<= 12 chapters each) followed by a full
    # live volume (>= 15 chapters) on a stubbed fiction (stub/KU metadata OR skipped book numbers,
    # e.g. Book 1 -> Book 4, OR explicit Stub Preview group). Never touches any chapter in the full live volume.
    if has_multi_vols and vols[0]["count"] <= 12:
        meta_blob = " ".join(
            [
                str(book.get("title") or ""),
                str(book.get("tags") or ""),
                str(book.get("description") or ""),
            ]
        )
        # Check if book numbers skip (e.g., Book 1 -> Book 3 or Book 4)
        first_vnum = _extract_volume_number(vols[0]["title"])
        next_vnum = _extract_volume_number(vols[1]["title"])
        vol_num_skipped = (
            first_vnum is not None
            and next_vnum is not None
            and (next_vnum - first_vnum) >= 2
        )

        # Collect leading partial volumes before the first full live volume
        partial_vols: List[str] = []
        found_full_after = False
        for v in vols:
            if v["count"] <= 12:
                partial_vols.append(v["title"])
            elif v["count"] >= 15:
                found_full_after = True
                break
            else:
                break

        has_stub_preview_vol = any(v == "Stub Preview" for v in partial_vols)
        if partial_vols and found_full_after and (
            STUB_META_RE.search(meta_blob) or vol_num_skipped or has_stub_preview_vol
        ):
            partial_set = set(partial_vols)
            ids = [
                int(ch["id"])
                for idx, ch in enumerate(chapters)
                if resolved[idx] in partial_set
                and _eligible(ch)
                and ch.get("id") is not None
            ]
            if ids:
                vol_desc = ", ".join(partial_vols)
                return {
                    "chapter_ids": ids,
                    "reason": f"Partial stubbed volume(s) ({vol_desc}: {len(ids)} preview chapters)",
                }

    scan_limit = min(len(chapters) - 1, 15)

    # Signal 2: Sequence-verified large forward jump in chapter numbering (>= 10 chapters skipped)
    # near the start of the TOC (e.g., Ch 4 -> Ch 62 -> Ch 63).
    numbered: List[Tuple[int, int]] = []
    for idx in range(min(len(chapters), scan_limit + 5)):
        num = extract_chapter_number(str(chapters[idx].get("title") or ""))
        if num is not None:
            numbered.append((idx, num))

    for pos in range(len(numbered) - 1):
        prev_idx, prev_num = numbered[pos]
        curr_idx, curr_num = numbered[pos + 1]
        if curr_idx > scan_limit:
            break
        # Must jump forward by >= 10 from an early chapter (<= 20)
        if prev_num > 20 or (curr_num - prev_num) < 10:
            continue
        # Never treat an internal jump inside an already-full live volume as a stub gap
        if has_multi_vols and _in_full_volume(prev_idx):
            continue
        # Confirm the post-jump numbering actually continues sequentially (filters out "100 Years Later")
        confirmed = False
        for lookahead in range(pos + 2, min(pos + 4, len(numbered))):
            _, next_num = numbered[lookahead]
            if curr_num < next_num <= curr_num + 3:
                confirmed = True
                break
        if not confirmed:
            continue

        ids = [
            int(ch["id"])
            for idx, ch in enumerate(chapters[:curr_idx])
            if _eligible(ch) and not _in_full_volume(idx) and ch.get("id") is not None
        ]
        if ids:
            return {
                "chapter_ids": ids,
                "reason": f"Chapter numbering jumps from {prev_num} to {curr_num} (stubbed gap)",
            }

    # Signal 3: Explicit stub/removal notice chapter near the very start (not inside a full live volume)
    for idx in range(scan_limit):
        ch = chapters[idx]
        if has_multi_vols and _in_full_volume(idx):
            # A stub announcement posted inside a live book is NOT a stub-intro boundary for that book
            break
        title = str(ch.get("title") or "")
        if STUB_NOTICE_RE.search(title):
            ids = [
                int(c["id"])
                for i, c in enumerate(chapters[: idx + 1])
                if _eligible(c) and not _in_full_volume(i) and c.get("id") is not None
            ]
            if ids:
                return {
                    "chapter_ids": ids,
                    "reason": f"Stub notice '{title}' at chapter #{idx + 1}",
                }

    return {"chapter_ids": [], "reason": ""}
