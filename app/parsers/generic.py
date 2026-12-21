import re
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from app.parsers.base import (
    BaseParser,
    BookMetadata,
    ChapterContent,
    ChapterRef,
    ParseError,
    collapse_ws,
    resolve_lazy_images,
    strip_chrome_tags,
)
from app.parsers.madara import MadaraParser

CHAPTER_URL_HINT_RE = re.compile(
    r"(chapter|chap|ch[-_/]?\d+|episode|ep[-_/]?\d+|part[-_/]?\d+|/\d{3,})",
    re.IGNORECASE,
)


class SmartGenericParser(BaseParser):
    """
    Universal fallback parser inspired by WebToEpub's DefaultParser + auto-detection.
    Automatically detects Madara WordPress sites, WordPress/Fictioneer blogs, and
    arbitrary web novel sites so any WebToEpub-compatible URL works out of the box.
    """

    site_name = "Web Novel"
    domains = []
    description = "Universal auto-detecting parser for WordPress, Madara, and other web novel sites."
    is_fallback = True

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        # Auto-delegate if this unknown domain actually runs the Madara WordPress theme!
        if MadaraParser.matches_dom(soup):
            meta = MadaraParser().parse_book_page(html, url)
            host = (urlparse(url).hostname or "").lstrip("www.")
            meta.site_name = host or meta.site_name
            return meta

        host = (urlparse(url).hostname or "Web Novel").lstrip("www.")
        title = self._fallback_title(soup)
        if not title:
            raise ParseError(f"Could not extract a book title from {url}")

        author = "Unknown"
        for sel in (
            "meta[name='author']",
            "meta[property='books:author']",
            "a[rel='author']",
            ".author a",
            ".author-name",
            "[itemprop='author']",
        ):
            el = soup.select_one(sel)
            if el:
                val = el.get("content") if el.name == "meta" else el.get_text()
                val = collapse_ws(val or "")
                if val:
                    author = val
                    break

        description = self._fallback_description(soup)
        cover_url = self._fallback_cover(soup, url)

        # Find chapters using common TOC containers first, then heuristic link clustering
        chapters = self._extract_chapters_heuristic(soup, url)

        return BookMetadata(
            source_url=self.normalize_url(url),
            site_name=host,
            title=title,
            author=author,
            description=description,
            tags=[],
            cover_url=cover_url,
            chapters=chapters,
        )

    @staticmethod
    def _extract_chapters_heuristic(soup: BeautifulSoup, base_url: str) -> List[ChapterRef]:
        parsed_base = urlparse(base_url)
        base_host = (parsed_base.hostname or "").lower()

        toc_selectors = [
            "ul.list-chapter a[href]",
            "#chapters a[href]",
            ".chapter-list a[href]",
            ".chapters a[href]",
            "ol.toc a[href]",
            ".toc a[href]",
            ".eplister a[href]",
            ".entry-content a[href]",
            "article a[href]",
            "main a[href]",
        ]

        best: List[ChapterRef] = []
        for sel in toc_selectors:
            links = soup.select(sel)
            candidates: List[ChapterRef] = []
            seen = set()
            for a in links:
                href = urljoin(base_url, (a.get("href") or "").strip())
                p = urlparse(href)
                if p.scheme not in ("http", "https"):
                    continue
                if (p.hostname or "").lower() != base_host:
                    continue
                if href == base_url or href in seen:
                    continue
                text = collapse_ws(a.get_text())
                if not text or len(text) > 200:
                    continue
                # For broad containers (entry-content / article / main), require chapter-like URL or title
                if sel.startswith((".entry-content", "article", "main")):
                    if not (CHAPTER_URL_HINT_RE.search(p.path) or CHAPTER_URL_HINT_RE.search(text)):
                        continue
                seen.add(href)
                candidates.append(ChapterRef(source_url=href, title=text))
            if len(candidates) > len(best):
                best = candidates
            if len(best) >= 5 and not sel.startswith((".entry-content", "article", "main")):
                break

        return best

    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        if MadaraParser.matches_dom(soup):
            return MadaraParser().parse_chapter_page(html, url, fallback_title=fallback_title, options=options)

        content: Optional[Tag] = None
        for sel in (
            "#chr-content",
            "#chapter-content",
            "#chapter-container",
            "div.chapter-inner",
            "div.chapter-content",
            "div.reading-content",
            "div.entry-content",
            "div.post-content",
            "article .content",
            "article",
            "main",
        ):
            found = soup.select_one(sel)
            if found and len(collapse_ws(found.get_text(" "))) >= 80:
                content = found
                break

        # Final fallback: pick the <div> with the most <p> text
        if content is None:
            best_div = None
            best_len = 0
            for div in soup.find_all("div"):
                p_text = " ".join(collapse_ws(p.get_text()) for p in div.find_all("p", recursive=False))
                if len(p_text) > best_len:
                    best_len = len(p_text)
                    best_div = div
            content = best_div

        if content is None:
            raise ParseError(f"Could not locate chapter content on {url}")

        if (options or {}).get("remove_author_notes", True):
            for note in content.select(".author-note, .author-notes, .chapter-note, .an-box"):
                note.decompose()

        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            h = soup.select_one("h1.entry-title, h1.chapter-title, h1, h2")
            title = collapse_ws(h.get_text()) if h else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
