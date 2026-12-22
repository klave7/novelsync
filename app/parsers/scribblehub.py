import re
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse, urlunparse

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

SH_CHAPTER_ID_RE = re.compile(r"/chapter/(\d+)", re.IGNORECASE)


class ScribbleHubParser(BaseParser):
    """Ported from dteviot/WebToEpub ScribblehubParser.js."""

    site_name = "ScribbleHub"
    domains = ["scribblehub.com"]
    description = "Supports ScribbleHub (paginated TOC, metadata, author note stripping)."

    def normalize_url(self, url: str) -> str:
        parsed = urlparse(url.strip())
        path = parsed.path.rstrip("/") + "/"
        return urlunparse((parsed.scheme or "https", parsed.netloc or "www.scribblehub.com", path, "", "", ""))

    @staticmethod
    def _extract_toc_links(soup: BeautifulSoup, base_url: str) -> List[ChapterRef]:
        chapters: List[ChapterRef] = []
        for a in soup.select("a.toc_a[href]"):
            href = urljoin(base_url, a["href"].strip())
            m = SH_CHAPTER_ID_RE.search(href)
            chapters.append(
                ChapterRef(
                    source_url=href,
                    title=collapse_ws(a.get_text()) or "Untitled Chapter",
                    remote_id=m.group(1) if m else "",
                )
            )
        return chapters

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        base_url = self.normalize_url(url)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("div.fic_title")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on ScribbleHub page.")

        author_el = soup.select_one("span.auth_name_fic")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_el = soup.select_one("div.wi_fic_desc")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(el.get_text())
            for el in soup.select("[property='genre'], .stag")
            if collapse_ws(el.get_text())
        ]

        cover_img = soup.select_one("div.fic_image img")
        cover_url = (
            urljoin(base_url, cover_img["src"].strip())
            if cover_img and cover_img.get("src")
            else self._fallback_cover(soup, base_url)
        )

        chapters = self._extract_toc_links(soup, base_url)
        chapters.reverse()

        return BookMetadata(
            source_url=base_url,
            site_name=self.site_name,
            title=title,
            author=author,
            description=description,
            tags=list(dict.fromkeys(tags)),
            cover_url=cover_url,
            chapters=chapters,
        )

    async def fetch_additional_chapters(
        self,
        html: str,
        url: str,
        fetcher: HtmlFetcher,
    ) -> Optional[List[ChapterRef]]:
        base_url = self.normalize_url(url)
        soup = BeautifulSoup(html, "lxml")
        cnt_el = soup.select_one("span.cnt_toc")
        if not cnt_el:
            return None
        try:
            num_chapters = int(re.sub(r"[^\d]", "", cnt_el.get_text()))
        except ValueError:
            return None

        chapters = self._extract_toc_links(soup, base_url)
        if len(chapters) >= num_chapters or not chapters:
            return None

        page_idx = 2
        seen_urls = {c.source_url for c in chapters}
        # Cap at 200 TOC pages as a safety guard
        while len(chapters) < num_chapters and page_idx <= 200:
            toc_url = f"{base_url}?toc={page_idx}"
            status, page_html = await fetcher(toc_url)
            # A rate-limit/block mid-pagination must fail loudly, not save a truncated chapter list.
            self.check_bot_protection(page_html, status)
            if status >= 400:
                break
            page_soup = BeautifulSoup(page_html, "lxml")
            partial = self._extract_toc_links(page_soup, base_url)
            new_items = [c for c in partial if c.source_url not in seen_urls]
            if not new_items:
                break
            for c in new_items:
                seen_urls.add(c.source_url)
                chapters.append(c)
            page_idx += 1

        chapters.reverse()
        return chapters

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

        content = soup.select_one("div#chp_raw") or soup.select_one("div.fic_row")
        if content is None:
            raise ParseError(f"Could not find chapter content on ScribbleHub page: {url}")

        if opts.get("remove_author_notes", True):
            for note in content.select(".wi_authornotes, .p-author-note, .author-note"):
                note.decompose()

        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("div.chapter-title, h1")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
