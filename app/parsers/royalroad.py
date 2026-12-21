import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, NavigableString, Tag

from app.book_structure import infer_volumes_from_titles
from app.parsers.base import (
    BaseParser,
    BookMetadata,
    BotProtectionError,
    ChapterContent,
    ChapterRef,
    ParseError,
)

CN_RANDOM_CLASS_RE = re.compile(r"^cn[A-Z][a-zA-Z0-9]{20,64}$")
FICTION_CHAPTER_PATH_RE = re.compile(
    r"^(/fiction/\d+(?:/[^/]+)?)(?:/chapter/\d+(?:/[^/]*)?)?/?$",
    re.IGNORECASE,
)
CHAPTER_ID_RE = re.compile(r"/chapter/(\d+)", re.IGNORECASE)
CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]+)\}", re.DOTALL)
DISPLAY_NONE_RE = re.compile(r"display\s*:\s*none\b", re.IGNORECASE)


def _extract_balanced_json(text: str, marker: str) -> Optional[Any]:
    """
    Port of WebToEpub's util.locateAndExtractJson(html, "window.chapters").
    Locates `marker`, finds the opening `[` or `{`, and parses the balanced JSON value.
    """
    idx = text.find(marker)
    if idx == -1:
        return None

    # Find the assignment '=' and first '[' or '{'
    pos = idx + len(marker)
    length = len(text)
    while pos < length and text[pos] not in "[{":
        pos += 1
    if pos >= length:
        return None

    open_ch = text[pos]
    close_ch = "]" if open_ch == "[" else "}"
    depth = 0
    in_string = False
    escape = False
    start = pos

    for i in range(pos, length):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    raw = text[start : i + 1]
                    try:
                        return json.loads(raw)
                    except json.JSONDecodeError:
                        return None
    return None


def _extract_jsonld_book(html: str) -> Optional[Dict[str, Any]]:
    pattern = re.compile(
        r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>([\s\S]*?)</script>",
        re.IGNORECASE,
    )
    for match in pattern.finditer(html):
        try:
            data = json.loads(match.group(1).strip())
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "Book":
                        return item
        except (json.JSONDecodeError, TypeError):
            continue
    return None


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class RoyalRoadParser(BaseParser):
    """
    RoyalRoad parser ported from dteviot/WebToEpub's RoyalRoadParser.js.
    Handles both legacy and Tailwind-redesigned RoyalRoad markup,
    window.chapters JSON extraction, watermark removal, and author note stripping.
    """

    site_name = "RoyalRoad"
    domains = ["royalroad.com", "royalroadl.com"]
    description = (
        "Full support for RoyalRoad (metadata, window.chapters TOC, "
        "author note stripping, comment exclusion, and anti-piracy watermark removal)."
    )

    def normalize_url(self, url: str) -> str:
        parsed = urlparse(url.strip())
        scheme = parsed.scheme or "https"
        netloc = parsed.netloc or "www.royalroad.com"
        if netloc.lower() in ("royalroad.com", "royalroadl.com", "www.royalroadl.com"):
            netloc = "www.royalroad.com"

        match = FICTION_CHAPTER_PATH_RE.match(parsed.path)
        path = match.group(1) if match else parsed.path.rstrip("/")
        return urlunparse((scheme, netloc, path, "", "", ""))

    def check_bot_protection(self, html: str, status_code: int = 200) -> None:
        if "Making sure you're not a bot!" in html or "Just a moment..." in html[:2000]:
            raise BotProtectionError(
                f"RoyalRoad requires verification for this page (HTTP {status_code}). "
                "RoyalRoad must permit automated access for NovelSync to fetch it."
            )
        super().check_bot_protection(html, status_code)

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        base_url = self.normalize_url(url)
        soup = BeautifulSoup(html, "lxml")
        jsonld = _extract_jsonld_book(html)

        title = self._extract_title(soup, jsonld)
        if not title:
            raise ParseError("Could not find book title on RoyalRoad page.")

        author = self._extract_author(soup, jsonld)
        description = self._extract_description(soup, jsonld)
        tags = self._extract_tags(soup, jsonld)
        cover_url = self._extract_cover_url(soup, base_url)
        chapters = self._extract_chapters(html, soup, base_url)

        return BookMetadata(
            source_url=base_url,
            site_name=self.site_name,
            title=title,
            author=author,
            description=description,
            tags=tags,
            cover_url=cover_url,
            chapters=chapters,
        )

    def _extract_title(self, soup: BeautifulSoup, jsonld: Optional[Dict[str, Any]]) -> str:
        el = soup.select_one("div.fic-header div.col h1") or soup.select_one("div.fic-header h1")
        if el and _collapse_ws(el.get_text()):
            return _collapse_ws(el.get_text())

        if jsonld and isinstance(jsonld.get("name"), str) and jsonld["name"].strip():
            return jsonld["name"].strip()

        og = soup.select_one("meta[property='og:title']")
        if og and og.get("content"):
            text = og["content"].strip()
            text = re.sub(r"\s*\|\s*Royal Road\s*$", "", text, flags=re.IGNORECASE)
            if text:
                return text

        h1 = soup.find("h1")
        if h1 and _collapse_ws(h1.get_text()):
            return _collapse_ws(h1.get_text())
        return ""

    def _extract_author(self, soup: BeautifulSoup, jsonld: Optional[Dict[str, Any]]) -> str:
        header_link = soup.select_one("div.fic-header a[href^='/profile/']")
        if header_link and _collapse_ws(header_link.get_text()):
            return _collapse_ws(header_link.get_text())

        meta_author = soup.select_one("meta[property='books:author']")
        if meta_author and meta_author.get("content", "").strip():
            return meta_author["content"].strip()

        legacy = soup.select_one("div.fic-header h4 span a")
        if legacy and _collapse_ws(legacy.get_text()):
            return _collapse_ws(legacy.get_text())

        if jsonld:
            author_obj = jsonld.get("author")
            if isinstance(author_obj, dict) and author_obj.get("name"):
                return str(author_obj["name"]).strip()
            if isinstance(author_obj, str) and author_obj.strip():
                return author_obj.strip()

        return "Unknown"

    def _extract_tags(self, soup: BeautifulSoup, jsonld: Optional[Dict[str, Any]]) -> List[str]:
        seen_lower = set()
        tags: List[str] = []

        def _add(raw: str) -> None:
            val = _collapse_ws(raw)
            if not val:
                return
            key = val.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                tags.append(val)

        # 1. Status / classification badges rendered in div.fiction-info / .fic-header
        #    (e.g. STUB, ONGOING, COMPLETED, HIATUS, DROPPED, INACTIVE, FAN FICTION)
        status_map = {
            "stub": "Stub",
            "ongoing": "Ongoing",
            "completed": "Completed",
            "hiatus": "Hiatus",
            "dropped": "Dropped",
            "inactive": "Inactive",
            "fan fiction": "Fan Fiction",
        }
        for el in soup.select("div.fiction-info .label, .fic-header .label"):
            t = _collapse_ws(el.get_text())
            mapped = status_map.get(t.lower())
            if mapped:
                _add(mapped)

        # 2. Genre & content tags
        for el in soup.select("a.fiction-tag, a[href*='tagsAdd='], div.fiction-info span.tags .label"):
            _add(el.get_text())

        # 3. JSON-LD genre fallback if no HTML genre tags were found
        if jsonld and isinstance(jsonld.get("genre"), list):
            for g in jsonld["genre"]:
                g_str = str(g)
                m = re.search(r"genre=([^&]+)", g_str)
                val = m.group(1).replace("_", " ") if m else g_str
                _add(val)
        return tags

    def _extract_description(self, soup: BeautifulSoup, jsonld: Optional[Dict[str, Any]]) -> str:
        if jsonld and isinstance(jsonld.get("description"), str) and jsonld["description"].strip():
            desc_soup = BeautifulSoup(jsonld["description"], "lxml")
            paras = [_collapse_ws(p.get_text()) for p in desc_soup.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                return "\n\n".join(paras)
            return _collapse_ws(desc_soup.get_text())

        desc_el = soup.select_one("div.fiction-info div.description") or soup.select_one("div.description")
        if desc_el:
            paras = [_collapse_ws(p.get_text()) for p in desc_el.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                return "\n\n".join(paras)
            text = _collapse_ws(desc_el.get_text())
            if text:
                return text

        og_el = soup.select_one("meta[property='og:description'], meta[name='description']")
        og = og_el.get("content", "").strip() if og_el else ""
        if og:
            # WebToEpub needle search for Tailwind redesign
            needle = _collapse_ws(og)[:20]
            if needle:
                candidates = soup.select(
                    "[id^='accordion-content-item'], [class*='description'], [property='description']"
                )
                best: Optional[Tag] = None
                best_len = 0
                for el in candidates:
                    txt = _collapse_ws(el.get_text())
                    if len(txt) > len(og) and needle in txt:
                        if best is None or len(txt) < best_len:
                            best = el
                            best_len = len(txt)
                if best is not None:
                    paras = [_collapse_ws(p.get_text()) for p in best.find_all("p")]
                    paras = [p for p in paras if p]
                    return "\n\n".join(paras) if paras else _collapse_ws(best.get_text())
            return og
        return ""

    def _extract_cover_url(self, soup: BeautifulSoup, base_url: str) -> str:
        og_img = soup.select_one("meta[property='og:image'], meta[name='twitter:image']")
        if og_img and og_img.get("content", "").strip():
            return urljoin(base_url, og_img["content"].strip())

        img = soup.select_one("img.thumbnail, img[data-type='cover']")
        if img and img.get("src", "").strip():
            return urljoin(base_url, img["src"].strip())

        return ""

    def _extract_chapters(self, html: str, soup: BeautifulSoup, base_url: str) -> List[ChapterRef]:
        # Primary (redesign-proof): window.chapters = [...] & optional window.volumes = [...]
        raw_chapters = _extract_balanced_json(html, "window.chapters")
        raw_volumes = _extract_balanced_json(html, "window.volumes")
        volume_map: Dict[Any, str] = {}
        if isinstance(raw_volumes, list):
            for vol in raw_volumes:
                if isinstance(vol, dict) and vol.get("id") is not None:
                    v_title = _collapse_ws(str(vol.get("title") or ""))
                    if v_title:
                        volume_map[vol["id"]] = v_title
                        volume_map[str(vol["id"])] = v_title

        parsed_base = urlparse(base_url)
        fiction_path = parsed_base.path.rstrip("/")

        if isinstance(raw_chapters, list) and len(raw_chapters) > 0:
            results: List[ChapterRef] = []
            for item in raw_chapters:
                if not isinstance(item, dict):
                    continue
                c_url = item.get("url")
                c_id = item.get("id")
                c_slug = item.get("slug", "")
                if not c_url and c_id is None:
                    continue
                if not c_url:
                    c_url = f"{fiction_path}/chapter/{c_id}/{c_slug}".rstrip("/")
                full_url = urljoin(base_url, str(c_url))
                remote_id = str(c_id) if c_id is not None else self._extract_chapter_id(full_url)
                title = _collapse_ws(str(item.get("title") or "Untitled Chapter"))
                published_at = str(item.get("date") or "")
                vol_id = item.get("volumeId")
                vol_title = ""
                if vol_id is not None:
                    vol_title = volume_map.get(vol_id) or volume_map.get(str(vol_id)) or ""
                results.append(
                    ChapterRef(
                        source_url=full_url,
                        title=title,
                        remote_id=remote_id,
                        published_at=published_at,
                        volume_title=vol_title,
                    )
                )
            if results:
                # If RoyalRoad's built-in volumes weren't used (or only 0-1 volume),
                # fall back to chapter-title Book/Volume naming detection.
                distinct_rr_vols = {c.volume_title for c in results if c.volume_title}
                if len(distinct_rr_vols) < 2:
                    inferred = infer_volumes_from_titles([c.title for c in results])
                    if any(inferred):
                        for ch_ref, v_lbl in zip(results, inferred):
                            ch_ref.volume_title = v_lbl
                return results

        # Fallback: legacy <table id="chapters">
        table = soup.select_one("table#chapters")
        if table:
            results = []
            for row in table.select("tbody tr, tr"):
                link = row.select_one("a[href*='/chapter/']")
                if not link or not link.get("href"):
                    continue
                full_url = urljoin(base_url, link["href"].strip())
                title = _collapse_ws(link.get_text()) or "Untitled Chapter"
                time_el = row.select_one("time")
                published_at = (
                    time_el.get("datetime", "") if time_el else ""
                )
                results.append(
                    ChapterRef(
                        source_url=full_url,
                        title=title,
                        remote_id=self._extract_chapter_id(full_url),
                        published_at=published_at,
                    )
                )
            if results:
                inferred = infer_volumes_from_titles([c.title for c in results])
                if any(inferred):
                    for ch_ref, v_lbl in zip(results, inferred):
                        ch_ref.volume_title = v_lbl
            return results

        return []

    @staticmethod
    def _extract_chapter_id(url: str) -> str:
        m = CHAPTER_ID_RE.search(url)
        return m.group(1) if m else ""

    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        self.check_bot_protection(html)
        opts = options or {}
        remove_author_notes = opts.get("remove_author_notes", True)
        remove_watermarks = opts.get("remove_watermarks", True)

        soup = BeautifulSoup(html, "lxml")

        # 1. Remove anti-piracy hidden watermark elements (CSS display: none rules in <style>)
        if remove_watermarks:
            self._remove_watermarks(soup)

        # 2. Remove author note blocks before/within content if configured
        if remove_author_notes:
            for note in soup.select(
                "div.author-note-portlet, div.author-note-card, div.author-note"
            ):
                note.decompose()

        # 3. Locate the story content container (div.chapter-inner excludes comments & chrome)
        chapter_inner = soup.select_one("div.chapter-inner")
        if chapter_inner is None:
            # Legacy fallback
            chapter_inner = soup.select_one("div.chapter-content")
        if chapter_inner is None:
            raise ParseError(f"Could not locate chapter content (div.chapter-inner) on {url}")

        # 4. Clean unwanted tags inside chapter content
        for bad in chapter_inner.select("script, style, iframe, noscript, form, button, input"):
            bad.decompose()

        # Remove images with missing/empty src
        for img in chapter_inner.find_all("img"):
            src = (img.get("src") or "").strip()
            if not src:
                img.decompose()
            else:
                img["src"] = urljoin(url, src)

        # Strip random RoyalRoad cn... classes from <p> elements
        for p in chapter_inner.find_all("p"):
            classes = p.get("class")
            if classes:
                cleaned_classes = [c for c in classes if not CN_RANDOM_CLASS_RE.match(c)]
                if cleaned_classes:
                    p["class"] = cleaned_classes
                else:
                    del p["class"]

        # Remove old next/previous chapter nav links & "<-->" separators
        for a in chapter_inner.select("a[href*='royalroadl.com'], a[href*='royalroad.com/fiction']"):
            text_lower = _collapse_ws(a.get_text()).lower()
            if any(k in text_lower for k in ("next", "prev", "previous", "chapter", "index", "toc")) or "royalroadl.com" in (a.get("href") or ""):
                a.decompose()

        for node in list(chapter_inner.descendants):
            if isinstance(node, NavigableString) and node.strip() == "<-->":
                node.extract()

        # 5. Determine authoritative title (prefer TOC title like WebToEpub)
        title = fallback_title.strip()
        if not title or title == "[placeholder]":
            h1 = soup.select_one("div.fic-header h1, h1")
            title = _collapse_ws(h1.get_text()) if h1 else "Untitled Chapter"

        # Serialize inner HTML of chapter_inner
        inner_html = chapter_inner.decode_contents().strip()
        plain_text = _collapse_ws(chapter_inner.get_text(" "))
        word_count = len(plain_text.split()) if plain_text else 0

        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=word_count,
        )

    @staticmethod
    def _remove_watermarks(soup: BeautifulSoup) -> None:
        """
        RoyalRoad injects <style> rules like `.cnAbCd... { display: none; }`
        to hide anti-scraping watermark paragraphs in browsers while leaving them in raw HTML.
        Parse all <style> blocks and remove elements matching any `display: none` selector.
        """
        hidden_selectors: List[str] = []
        for style_tag in soup.find_all("style"):
            css_text = style_tag.string or style_tag.get_text() or ""
            for selector_group, declarations in CSS_RULE_RE.findall(css_text):
                if DISPLAY_NONE_RE.search(declarations):
                    for sel in selector_group.split(","):
                        sel = sel.strip()
                        if sel and not sel.startswith("@"):
                            hidden_selectors.append(sel)

        for sel in hidden_selectors:
            try:
                for el in soup.select(sel):
                    el.decompose()
            except Exception:
                # Ignore any exotic CSS selector BeautifulSoup/soupsieve can't parse
                continue
