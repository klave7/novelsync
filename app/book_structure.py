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
}

# Explicit Book / Volume marker in chapter title, e.g.:
# "Book 1: Chapter 1", "[Book 2] The Storm", "Volume 3 - Ch 1", "Vol. II: Beginning", "Book One: Awakening"
EXPLICIT_BOOK_RE = re.compile(
    r"(?:^|[\[\(\-–—:\s|/])(Book|Volume|Vol\.?)\s*"
    r"(\d+|XII|XI|IX|VIII|VII|VI|IV|III|II|I|X|V|One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|Eleven|Twelve)"
    r"(?=$|[\]\)\s:\-–—.,|/])",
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

# Stub / Amazon KU divider notice patterns
STUB_NOTICE_RE = re.compile(
    r"(\bstub(bed|bing|s)?\b"
    r"|\bkindle\s+unlimited\b"
    r"|\bamazon\b.*\b(launch|release|available|stub|ku)\b"
    r"|\bbook\s*\d+\s*(is\s+)?(now\s+)?(on\s+amazon|stubbed|removed|published)\b"
    r"|\bwhere\s+did\s+(the\s+)?chapters?\s+go\b"
    r"|\bchapters?\s+removed\b)",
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


def infer_volumes_from_titles(titles: Sequence[str]) -> List[str]:
    """
    Scan chapter titles in reading order to infer book/volume groupings.
    - Carries forward the current book label to subsequent unlabeled chapters.
    - Returns a list of volume titles (same length as `titles`), or all '' if fewer
      than 2 distinct books/volumes are found.
    """
    raw_labels = [extract_book_label_from_title(t) for t in titles]
    distinct = {lbl for lbl in raw_labels if lbl}
    if len(distinct) < 2:
        return ["" for _ in titles]

    filled: List[str] = []
    current = ""
    first_seen = next((lbl for lbl in raw_labels if lbl), "")
    for lbl in raw_labels:
        if lbl:
            current = lbl
        filled.append(current or first_seen)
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


def summarize_volumes(chapters: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return ordered list of detected volumes with chapter counts."""
    ordered: List[Dict[str, Any]] = []
    by_title: Dict[str, Dict[str, Any]] = {}
    for ch in chapters:
        vt = (ch.get("volume_title") or "").strip()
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


def detect_stub_intro_chapters(
    book: Dict[str, Any],
    chapters: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Detect leftover intro/sample preview chapters at the start of a stubbed book
    (e.g., Book 1 Chapters 1-5 left online before a stub gap to Book 2 / Chapter 62).

    Never flags locally archived chapters (`downloaded == 1 and removed_upstream == 1`)
    that BookSync preserved before stubbing.

    Returns {"chapter_ids": List[int], "reason": str}.
    """
    if len(chapters) < 3:
        return {"chapter_ids": [], "reason": ""}

    # Only consider chapters that are NOT locally archived pre-stub downloads
    def _eligible(ch: Dict[str, Any]) -> bool:
        return not (bool(ch.get("downloaded")) and bool(ch.get("removed_upstream")))

    scan_limit = min(len(chapters) - 1, 30)

    # Signal 1: Explicit stub / KU divider chapter near the start of the TOC
    for idx in range(scan_limit):
        title = str(chapters[idx].get("title") or "")
        if STUB_NOTICE_RE.search(title):
            # Include all eligible chapters up to and including the stub notice
            ids = [
                int(ch["id"])
                for ch in chapters[: idx + 1]
                if _eligible(ch) and ch.get("id") is not None
            ]
            if ids:
                return {
                    "chapter_ids": ids,
                    "reason": f"Stub notice '{title}' at chapter #{idx + 1}",
                }

    # Signal 2: Large forward jump in chapter numbering (>= 10 chapters skipped) near the start
    prev_num: Optional[int] = None
    prev_idx: Optional[int] = None
    for idx in range(scan_limit + 1):
        num = extract_chapter_number(str(chapters[idx].get("title") or ""))
        if num is None:
            continue
        if prev_num is not None and prev_idx is not None:
            gap = num - prev_num
            if gap >= 10 and idx <= 25:
                ids = [
                    int(ch["id"])
                    for ch in chapters[:idx]
                    if _eligible(ch) and ch.get("id") is not None
                ]
                if ids:
                    return {
                        "chapter_ids": ids,
                        "reason": f"Chapter numbering jumps from {prev_num} to {num} (stubbed gap)",
                    }
        prev_num = num
        prev_idx = idx

    # Signal 3: Book metadata mentions stub / KU AND first detected volume is a tiny sample (<= 12 ch)
    meta_blob = " ".join(
        [
            str(book.get("title") or ""),
            str(book.get("tags") or ""),
            str(book.get("description") or ""),
        ]
    )
    if STUB_META_RE.search(meta_blob):
        vols = summarize_volumes(chapters)
        if len(vols) >= 2 and vols[0]["count"] <= 12 and any(v["count"] >= 15 for v in vols[1:]):
            first_vol = vols[0]["title"]
            ids = [
                int(ch["id"])
                for ch in chapters
                if (ch.get("volume_title") or "").strip() == first_vol
                and _eligible(ch)
                and ch.get("id") is not None
            ]
            if ids:
                return {
                    "chapter_ids": ids,
                    "reason": f"Partial first volume '{first_vol}' ({len(ids)} preview chapters) on a stubbed fiction",
                }

    return {"chapter_ids": [], "reason": ""}
