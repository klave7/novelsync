import re
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from app.parsers.base import (
    BaseParser,
    BookMetadata,
    ChapterContent,
    ChapterRef,
    HtmlFetcher,
    ParseError,
    collapse_ws,
    resolve_lazy_images,
    strip_chrome_tags,
)

AO3_WORK_RE = re.compile(r"/works/(\d+)", re.IGNORECASE)
AO3_CHAP_RE = re.compile(r"/chapters/(\d+)", re.IGNORECASE)


def _with_ao3_flags(url: str) -> str:
    parsed = urlparse(url)
    qs = dict(parse_qsl(parsed.query))
    qs["view_adult"] = "true"
    qs["view_full_work"] = "false"
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", urlencode(qs), ""))


class ArchiveOfOurOwnParser(BaseParser):
    """Ported from dteviot/WebToEpub ArchiveOfOurOwnParser.js."""

    site_name = "Archive of Our Own"
    domains = ["archiveofourown.org", "ao3.org"]
    description = "Supports AO3 works (single & multi-chapter via /navigate, author notes stripping)."

    def normalize_url(self, url: str) -> str:
        parsed = urlparse(url.strip())
        m = AO3_WORK_RE.search(parsed.path)
        if m:
            base = f"https://archiveofourown.org/works/{m.group(1)}"
            return _with_ao3_flags(base)
        return url.strip()

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        base_url = self.normalize_url(url)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h2.title.heading, h2.heading")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find work title on AO3 page.")

        authors = [collapse_ws(a.get_text()) for a in soup.select("a[rel='author']") if collapse_ws(a.get_text())]
        author = ", ".join(dict.fromkeys(authors)) if authors else "Anonymous"

        desc_el = soup.select_one("div.summary blockquote")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(a.get_text())
            for a in soup.select(".meta .tags a, dd.freeform a, dd.fandom a")
            if collapse_ws(a.get_text())
        ]

        # Single-chapter fallback; multi-chapter works are expanded via /navigate in fetch_additional_chapters
        chapters = [ChapterRef(source_url=base_url, title=title, remote_id="1")]
        nav_links = soup.select("ol.chapter a[href]")
        if nav_links:
            chapters = []
            for a in nav_links:
                href = _with_ao3_flags(urljoin(base_url, a["href"].strip()))
                cm = AO3_CHAP_RE.search(href)
                chapters.append(
                    ChapterRef(
                        source_url=href,
                        title=collapse_ws(a.get_text()) or "Untitled Chapter",
                        remote_id=cm.group(1) if cm else "",
                    )
                )

        return BookMetadata(
            source_url=base_url,
            site_name=self.site_name,
            title=title,
            author=author,
            description=description,
            tags=list(dict.fromkeys(tags))[:25],
            cover_url="",
            chapters=chapters,
        )

    async def fetch_additional_chapters(
        self,
        html: str,
        url: str,
        fetcher: HtmlFetcher,
    ) -> Optional[List[ChapterRef]]:
        base_url = self.normalize_url(url)
        m = AO3_WORK_RE.search(base_url)
        if not m:
            return None
        soup = BeautifulSoup(html, "lxml")
        if soup.select_one("li.chapter") is None and soup.select_one("ul#chapter_index") is None:
            return None

        nav_url = f"https://archiveofourown.org/works/{m.group(1)}/navigate?view_adult=true"
        status, nav_html = await fetcher(nav_url)
        if status >= 400:
            return None

        nav_soup = BeautifulSoup(nav_html, "lxml")
        chapters: List[ChapterRef] = []
        for a in nav_soup.select("ol.chapter a[href]"):
            href = _with_ao3_flags(urljoin(nav_url, a["href"].strip()))
            cm = AO3_CHAP_RE.search(href)
            chapters.append(
                ChapterRef(
                    source_url=href,
                    title=collapse_ws(a.get_text()) or "Untitled Chapter",
                    remote_id=cm.group(1) if cm else "",
                )
            )
        return chapters or None

    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        self.check_bot_protection(html)
        opts = options or {}
        soup = BeautifulSoup(html, "lxml")

        container = soup.select_one("div#chapters") or soup.select_one("div.userstuff")
        if container is None:
            raise ParseError(f"Could not find chapter content on AO3 page: {url}")

        if opts.get("remove_author_notes", True):
            for note in container.select("div.notes.module, div.end.notes, .summary.module"):
                note.decompose()

        for landmark in container.select("h3.landmark.heading"):
            landmark.decompose()

        strip_chrome_tags(container)
        resolve_lazy_images(container, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("h3.title, h2.title.heading")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = container.decode_contents().strip()
        plain = collapse_ws(container.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
