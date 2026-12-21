import re
import unicodedata
from typing import Dict, List, Optional, Sequence, Tuple

from bs4 import BeautifulSoup, NavigableString, Tag

# Built-in aggregator/scraper site names commonly embedded into chapter text
DEFAULT_SITE_SPAM_TERMS: List[str] = [
    "novelcool.com",
    "novelcool",
    "novelfull.com",
    "novelfull",
    "readnovelfull",
    "freewebnovel",
    "boxnovel",
    "lightnovelpub",
    "lightnovelworld",
    "webnovelpub",
    "novelbin",
    "novelbjn",
    "allnovel",
    "ranobes",
    "readlightnovel",
    "wuxiaworld.site",
    "wuxiaworld.co",
    "mtlnovel",
    "comrademao",
    "panda-novel",
    "pandanovel",
    "novelsonline",
    "vipnovel",
    "1stkissnovel",
    "noveltop1",
    "mvlempyr",
]

# Phrases that indicate an entire short paragraph is an injected site watermark/plug
SPAM_FRAMING_RE = re.compile(
    r"(read\s+(more|at|on|latest|the\s+latest|this\s+chapter|for\s+free)"
    r"|updated\s+(by|at|on)"
    r"|visit\s+"
    r"|find\s+(the\s+)?original"
    r"|this\s+(story|novel|chapter)\s+(was|has\s+been|is)\s+(stolen|taken|pilfered|hosted|published|updated)"
    r"|report\s+it\s+if\s+you\s+see"
    r"|source\s*:"
    r"|best\s+novel\s+reading"
    r"|you(\s*are|'re)\s+reading\s+(on|at)"
    r"|follow\s+current\s+novels\s+on"
    r"|new\s+chapters?\s+are\s+published\s+on)",
    re.IGNORECASE,
)

# Homoglyph / lookalike map (Cyrillic, Greek, Latin lookalikes, and leetspeak)
CONFUSABLE_MAP: Dict[str, str] = {
    # Cyrillic
    "\u0430": "a", "\u0410": "a",  # а, А
    "\u0432": "b", "\u0412": "b",  # в, В
    "\u0441": "c", "\u0421": "c",  # с, С
    "\u0501": "d", "\u0500": "d",  # ԁ, Ԁ
    "\u0435": "e", "\u0415": "e",  # е, Е
    "\u0451": "e", "\u0401": "e",  # ё, Ё
    "\u04bb": "h", "\u04ba": "h",  # һ, Һ
    "\u043d": "h", "\u041d": "h",  # н, Н
    "\u0456": "i", "\u0406": "i",  # і, І
    "\u0458": "j", "\u0408": "j",  # ј, Ј
    "\u043a": "k", "\u041a": "k",  # к, К
    "\u043c": "m", "\u041c": "m",  # м, М
    "\u043e": "o", "\u041e": "o",  # о, О
    "\u0440": "p", "\u0420": "p",  # р, Р
    "\u0455": "s", "\u0405": "s",  # ѕ, Ѕ
    "\u0442": "t", "\u0422": "t",  # т, Т
    "\u0443": "y", "\u0423": "y",  # у, У
    "\u0475": "v", "\u0474": "v",  # ѵ, Ѵ
    "\u0445": "x", "\u0425": "x",  # х, Х
    "\u051b": "q", "\u051a": "q",  # ԛ, Ԛ
    "\u051d": "w", "\u051c": "w",  # ԝ, Ԝ
    # Greek
    "\u03b1": "a", "\u0391": "a",  # α, Α
    "\u03b2": "b", "\u0392": "b",  # β, Β
    "\u03b5": "e", "\u0395": "e",  # ε, Ε
    "\u03b9": "i", "\u0399": "i",  # ι, Ι
    "\u03ba": "k", "\u039a": "k",  # κ, Κ
    "\u03bc": "m", "\u039c": "m",  # μ, Μ
    "\u03bd": "v", "\u039d": "n",  # ν, Ν
    "\u03bf": "o", "\u039f": "o",  # ο, Ο
    "\u03c1": "p", "\u03a1": "p",  # ρ, Ρ
    "\u03c4": "t", "\u03a4": "t",  # τ, Τ
    "\u03c5": "u", "\u03a5": "y",  # υ, Υ
    "\u03c7": "x", "\u03a7": "x",  # χ, Χ
    # Armenian / Latin lookalikes
    "\u0578": "n",  # ո
    "\u0585": "o",  # օ
    "\u0131": "i",  # ı (dotless i)
    "\u0237": "j",  # ȷ (dotless j)
    "\u0261": "g",  # ɡ
    "\u026a": "i",  # ɪ
    "\u0274": "n",  # ɴ
    "\u0280": "r",  # ʀ
    "\u028f": "y",  # ʏ
    "\u0299": "b",  # ʙ
    "\u029c": "h",  # ʜ
    "\u029f": "l",  # ʟ
    "\u1d00": "a",  # ᴀ
    "\u1d04": "c",  # ᴄ
    "\u1d05": "d",  # ᴅ
    "\u1d07": "e",  # ᴇ
    "\u1d0b": "k",  # ᴋ
    "\u1d0d": "m",  # ᴍ
    "\u1d0f": "o",  # ᴏ
    "\u1d18": "p",  # ᴘ
    "\u1d1b": "t",  # ᴛ
    "\u1d1c": "u",  # ᴜ
    "\u1d20": "v",  # ᴠ
    "\u1d21": "w",  # ᴡ
    "\u1d22": "z",  # ᴢ
    # Common leetspeak / symbol substitutions
    "0": "o",
    "1": "l",
    "3": "e",
    "4": "a",
    "5": "s",
    "7": "t",
    "@": "a",
    "$": "s",
    "!": "i",
    "|": "l",
}

# Characters that may wrap an inline injected watermark like (n.o.v.e.l.c.o.o.l) or [novelcool.com]
WRAPPER_OPEN = set("([<{«【「『*_-~ \t")
WRAPPER_CLOSE = set(")]>}»】」』*_-~ \t.,;:")

# Invisible / zero-width / soft-hyphen characters to strip from chapter text
INVISIBLE_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]+")


def _normalize_char(ch: str) -> str:
    """Normalize a single Unicode character to lowercase ASCII letters if possible."""
    if ch in CONFUSABLE_MAP:
        return CONFUSABLE_MAP[ch]
    decomposed = unicodedata.normalize("NFKD", ch)
    out = []
    for c in decomposed:
        cat = unicodedata.category(c)
        if cat in ("Mn", "Me", "Cf"):
            continue
        low = c.lower()
        low = CONFUSABLE_MAP.get(low, low)
        if "a" <= low <= "z":
            out.append(low)
    return "".join(out)


def build_normalized_index(text: str) -> Tuple[str, List[int]]:
    """
    Build a stripped lowercase-letter-only string from `text`,
    along with a parallel list mapping each normalized char index back to its
    character index in the original `text`.
    """
    norm_chars: List[str] = []
    orig_indices: List[int] = []
    for idx, ch in enumerate(text):
        mapped = _normalize_char(ch)
        for mc in mapped:
            norm_chars.append(mc)
            orig_indices.append(idx)
    return "".join(norm_chars), orig_indices


def parse_spam_terms(raw_terms: str, include_defaults: bool = True) -> List[str]:
    """Parse newline/comma-separated custom site spam terms and normalize them."""
    terms: List[str] = []
    seen = set()

    raw_list: List[str] = []
    if raw_terms:
        for line in re.split(r"[\r\n,]+", raw_terms):
            t = line.strip()
            if t:
                raw_list.append(t)
    if include_defaults:
        raw_list.extend(DEFAULT_SITE_SPAM_TERMS)

    for term in raw_list:
        norm, _ = build_normalized_index(term)
        # Require at least 5 normalized letters to avoid accidental matches on normal words
        if len(norm) >= 5 and norm not in seen:
            seen.add(norm)
            terms.append(norm)

    # Sort longest first so e.g. "novelcoolcom" matches before "novelcool"
    terms.sort(key=len, reverse=True)
    return terms


def _find_obfuscated_spans(text: str, normalized_terms: Sequence[str]) -> List[Tuple[int, int]]:
    """
    Find original character spans `(start, end)` in `text` that match any normalized
    site-spam term, even if obfuscated with zero-width chars, homoglyphs, fullwidth,
    punctuation, or spaces between letters.
    """
    if not text or not normalized_terms:
        return []

    norm, orig_indices = build_normalized_index(text)
    if not norm:
        return []

    spans: List[Tuple[int, int]] = []
    for term in normalized_terms:
        start_pos = 0
        t_len = len(term)
        while True:
            hit = norm.find(term, start_pos)
            if hit == -1:
                break
            orig_start = orig_indices[hit]
            orig_end = orig_indices[hit + t_len - 1] + 1
            raw_slice = text[orig_start:orig_end]

            # Sanity guard: if a match spans way too many characters (e.g. > 3.5x term length),
            # it might be accidental letters scattered across unrelated words.
            if len(raw_slice) <= max(t_len * 3 + 12, 45):
                # Expand slightly to consume wrapping brackets/parens like (n.o.v.e.l.c.o.o.l)
                s, e = orig_start, orig_end
                while s > 0 and text[s - 1] in "([<{«【「『*_~":
                    s -= 1
                while e < len(text) and text[e] in ")]>}»】」』*_~":
                    e += 1
                spans.append((s, e))

            start_pos = hit + t_len

    if not spans:
        return []

    # Merge overlapping spans
    spans.sort()
    merged: List[Tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def strip_obfuscated_site_spam_from_text(
    text: str,
    normalized_terms: Sequence[str],
) -> Tuple[str, bool]:
    """
    Remove obfuscated site-name watermarks from a plain text string.
    Returns `(cleaned_text, changed)`.
    If the entire text is a short watermark/promo line, returns `("", True)`.
    """
    spans = _find_obfuscated_spans(text, normalized_terms)
    if not spans:
        return text, False

    # If the whole block is a promo/attribution line OR has almost no real text outside the spam, drop it
    stripped_len = len(text.strip())
    span_len = sum(e - s for s, e in spans)
    if (stripped_len <= 240 and SPAM_FRAMING_RE.search(text)) or (stripped_len - span_len) < 12:
        return "", True

    # Otherwise, surgically excise only the obfuscated site-name spans inside the sentence
    parts: List[str] = []
    cursor = 0
    for s, e in spans:
        parts.append(text[cursor:s])
        cursor = e
    parts.append(text[cursor:])
    cleaned = "".join(parts)
    # Collapse double spaces left behind by inline excision
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, True


def _strip_obfuscated_spam_from_soup(
    soup: BeautifulSoup,
    normalized_terms: Sequence[str],
) -> int:
    """
    Walk paragraph-like blocks in `soup` and remove obfuscated site-name watermarks,
    including those split across inline `<span>` tags.
    Returns number of blocks modified/removed.
    """
    if not normalized_terms:
        return 0

    changed_blocks = 0
    # Inspect leaf-ish block elements (p, div without nested p/div, li, blockquote, h3-h6)
    blocks = soup.find_all(["p", "div", "li", "blockquote", "h3", "h4", "h5", "h6"])
    for block in blocks:
        if block.parent is None:
            continue
        # Skip container divs that wrap other paragraphs/divs
        if block.name == "div" and block.find(["p", "div", "table", "ul", "ol"]):
            continue

        full_text = block.get_text()
        if not full_text or not full_text.strip():
            continue

        spans = _find_obfuscated_spans(full_text, normalized_terms)
        if not spans:
            continue

        changed_blocks += 1
        stripped_len = len(full_text.strip())
        span_len = sum(e - s for s, e in spans)
        # Case 1: entire paragraph is a promo/attribution notice OR almost nothing remains outside the spam
        if (stripped_len <= 240 and SPAM_FRAMING_RE.search(full_text)) or (
            stripped_len - span_len
        ) < 12:
            block.decompose()
            continue

        # Case 2: inline watermark injected inside a real story paragraph.
        # Walk text nodes with cumulative offsets to excise matching character ranges
        # even if the watermark was split across multiple <span> elements!
        text_nodes = [n for n in block.descendants if isinstance(n, NavigableString)]
        offset = 0
        for node in text_nodes:
            node_text = str(node)
            node_len = len(node_text)
            node_start = offset
            node_end = offset + node_len
            offset = node_end

            # Check overlap with any spam span
            cuts: List[Tuple[int, int]] = []
            for s, e in spans:
                ov_s = max(s, node_start)
                ov_e = min(e, node_end)
                if ov_s < ov_e:
                    cuts.append((ov_s - node_start, ov_e - node_start))
            if not cuts:
                continue

            parts = []
            c_pos = 0
            for cs, ce in cuts:
                parts.append(node_text[c_pos:cs])
                c_pos = ce
            parts.append(node_text[c_pos:])
            new_text = re.sub(r"[ \t]{2,}", " ", "".join(parts))
            node.replace_with(NavigableString(new_text))

        # If paragraph became empty after excision, remove it
        if not block.get_text().strip() and not block.find("img"):
            block.decompose()

    return changed_blocks


def _norm_title_cmp(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def clean_chapter_html(
    content_html: str,
    chapter_title: str = "",
    options: Optional[Dict[str, object]] = None,
) -> Tuple[str, int]:
    """
    Apply WebToEpub-style content cleaning options to chapter HTML.
    Can be run both at download time AND when rebuilding an EPUB after changing settings!

    Supported options:
      - remove_site_spam (bool, default True)
      - site_spam_terms (str, custom newline/comma-separated terms)
      - remove_hyperlinks (bool, default False)
      - remove_empty_paragraphs (bool, default True)
      - remove_duplicate_chapter_title (bool, default True)
      - skip_images (bool, default False)
      - custom_remove_selectors (str, comma/newline CSS selectors)
      - custom_regex_removals (str, one regex per line)
    """
    opts = options or {}
    if not content_html:
        return "", 0

    soup = BeautifulSoup(f"<div id='__root'>{content_html}</div>", "lxml")
    root = soup.find(id="__root")
    if root is None:
        return content_html, len(content_html.split())

    # 1. Strip zero-width / invisible characters from all text nodes
    for node in list(root.descendants):
        if isinstance(node, NavigableString):
            cleaned_txt = INVISIBLE_CHARS_RE.sub("", str(node))
            if cleaned_txt != str(node):
                node.replace_with(NavigableString(cleaned_txt))

    # 2. Custom CSS selector removals
    custom_selectors = str(opts.get("custom_remove_selectors") or "").strip()
    if custom_selectors:
        for sel in re.split(r"[\r\n,]+", custom_selectors):
            sel = sel.strip()
            if not sel:
                continue
            try:
                for el in root.select(sel):
                    el.decompose()
            except Exception:
                continue

    # 3. Skip images (WebToEpub option)
    if bool(opts.get("skip_images", False)):
        for img in root.find_all("img"):
            img.decompose()

    # 4. Remove hyperlinks (keeps link text, unwraps <a> tags)
    if bool(opts.get("remove_hyperlinks", False)):
        for a in root.find_all("a"):
            a.unwrap()

    # 5. Smart obfuscated site-name / aggregator watermark removal
    if bool(opts.get("remove_site_spam", True)):
        custom_terms = str(opts.get("site_spam_terms") or "")
        norm_terms = parse_spam_terms(custom_terms, include_defaults=True)
        _strip_obfuscated_spam_from_soup(root, norm_terms)

    # 6. Custom regex removals (applied per text node)
    custom_regex_raw = str(opts.get("custom_regex_removals") or "").strip()
    if custom_regex_raw:
        compiled: List[re.Pattern] = []
        for line in custom_regex_raw.splitlines():
            pat = line.strip()
            if not pat:
                continue
            try:
                compiled.append(re.compile(pat, re.IGNORECASE))
            except re.error:
                continue
        if compiled:
            for node in list(root.descendants):
                if isinstance(node, NavigableString):
                    txt = str(node)
                    new_txt = txt
                    for rx in compiled:
                        new_txt = rx.sub("", new_txt)
                    if new_txt != txt:
                        node.replace_with(NavigableString(new_txt))

    # 7. Remove duplicate chapter title at the very start of the chapter body
    if bool(opts.get("remove_duplicate_chapter_title", True)) and chapter_title:
        target_cmp = _norm_title_cmp(chapter_title)
        if len(target_cmp) >= 4:
            for child in list(root.children):
                if isinstance(child, NavigableString):
                    if not child.strip():
                        continue
                    break
                if isinstance(child, Tag):
                    if child.name in ("h1", "h2", "h3", "p", "div"):
                        first_cmp = _norm_title_cmp(child.get_text())
                        if first_cmp and first_cmp == target_cmp:
                            child.decompose()
                    break

    # 8. Remove empty paragraphs / divs left behind
    if bool(opts.get("remove_empty_paragraphs", True)):
        for tag in list(root.find_all(["p", "div", "span"])):
            if tag.parent is None:
                continue
            if tag.find(["img", "hr", "table", "br"]):
                continue
            text_stripped = tag.get_text().replace("\xa0", "").strip()
            if not text_stripped:
                tag.decompose()

    cleaned_html = root.decode_contents().strip()
    plain = re.sub(r"\s+", " ", root.get_text(" ")).strip()
    word_count = len(plain.split()) if plain else 0
    return cleaned_html, word_count
