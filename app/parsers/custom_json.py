from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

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


class CustomJsonParser(BaseParser):
    """
    Declarative JSON-configured site parser imported via the Settings UI.
    Stored in SQLite (custom_parsers table) so it persists across Docker updates.
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.site_name = str(config.get("name") or "Custom Site").strip()
        raw_domains = config.get("domains") or []
        self.domains = [
            str(d).strip().lower().lstrip("www.")
            for d in raw_domains
            if str(d).strip()
        ]
        self.description = str(
            config.get("description") or f"Custom imported parser for {', '.join(self.domains)}"
        )
        self.is_fallback = False

    def _extract_links_from_soup(self, soup: BeautifulSoup, base_url: str) -> List[ChapterRef]:
        link_sel = str(self.config.get("chapter_link_selector") or "").strip()
        if not link_sel:
            return []
        sub_title_sel = str(self.config.get("chapter_title_selector") or "").strip()

        chapters: List[ChapterRef] = []
        seen = set()
        for el in soup.select(link_sel):
            a = el if el.name == "a" else el.find("a")
            if not a or not a.get("href"):
                continue
            href = urljoin(base_url, a["href"].strip())
            if href in seen:
                continue
            seen.add(href)
            if sub_title_sel:
                t_node = a.select_one(sub_title_sel)
                ch_title = collapse_ws(t_node.get_text() if t_node else a.get_text())
            else:
                ch_title = collapse_ws(a.get("title") or a.get_text())
            chapters.append(ChapterRef(source_url=href, title=ch_title or "Untitled Chapter"))
        return chapters

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_sel = str(self.config.get("title_selector") or "").strip()
        title_el = soup.select_one(title_sel) if title_sel else None
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError(f"Could not find book title on {self.site_name} page.")

        author_sel = str(self.config.get("author_selector") or "").strip()
        author_el = soup.select_one(author_sel) if author_sel else None
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_sel = str(self.config.get("description_selector") or "").strip()
        desc_el = soup.select_one(desc_sel) if desc_sel else None
        description = (
            collapse_ws(desc_el.get_text("\n"))
            if desc_el
            else self._fallback_description(soup)
        )

        tags_sel = str(self.config.get("tags_selector") or "").strip()
        tags = (
            [collapse_ws(el.get_text()) for el in soup.select(tags_sel) if collapse_ws(el.get_text())]
            if tags_sel
            else []
        )

        cover_sel = str(self.config.get("cover_selector") or "").strip()
        cover_el = soup.select_one(cover_sel) if cover_sel else None
        cover_url = ""
        if cover_el:
            img = cover_el if cover_el.name == "img" else cover_el.find("img")
            if img:
                raw_src = (img.get("data-src") or img.get("src") or "").strip()
                if raw_src:
                    cover_url = urljoin(url, raw_src)
        if not cover_url:
            cover_url = self._fallback_cover(soup, url)

        chapters = self._extract_links_from_soup(soup, url)
        if bool(self.config.get("reverse_chapters", False)):
            chapters.reverse()

        return BookMetadata(
            source_url=self.normalize_url(url),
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
        next_sel = str(self.config.get("toc_next_page_selector") or "").strip()
        if not next_sel:
            return None

        soup = BeautifulSoup(html, "lxml")
        next_el = soup.select_one(next_sel)
        if not next_el or not next_el.get("href"):
            return None

        chapters = self._extract_links_from_soup(soup, url)
        seen_chapters = {c.source_url for c in chapters}
        seen_pages = {url}
        next_url = urljoin(url, next_el["href"].strip())

        page_count = 0
        while next_url and next_url not in seen_pages and page_count < 150:
            seen_pages.add(next_url)
            page_count += 1
            status, page_html = await fetcher(next_url)
            # A rate-limit/block mid-pagination must fail loudly, not save a truncated chapter list.
            self.check_bot_protection(page_html, status)
            if status >= 400:
                break
            page_soup = BeautifulSoup(page_html, "lxml")
            partial = self._extract_links_from_soup(page_soup, next_url)
            added = 0
            for c in partial:
                if c.source_url not in seen_chapters:
                    seen_chapters.add(c.source_url)
                    chapters.append(c)
                    added += 1
            if added == 0:
                break
            nxt = page_soup.select_one(next_sel)
            next_url = urljoin(next_url, nxt["href"].strip()) if (nxt and nxt.get("href")) else ""

        if bool(self.config.get("reverse_chapters", False)):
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

        content_sel = str(self.config.get("content_selector") or "").strip()
        content = soup.select_one(content_sel) if content_sel else None
        if content is None:
            raise ParseError(
                f"Custom parser '{self.site_name}' could not find content matching '{content_sel}' on {url}"
            )

        for sel in self.config.get("remove_selectors") or []:
            sel_s = str(sel).strip()
            if sel_s:
                for bad in content.select(sel_s):
                    bad.decompose()

        if opts.get("remove_author_notes", True):
            for sel in self.config.get("author_note_selectors") or []:
                sel_s = str(sel).strip()
                if sel_s:
                    for note in content.select(sel_s):
                        note.decompose()

        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_sel = str(self.config.get("chapter_page_title_selector") or "h1, h2").strip()
            t_el = soup.select_one(t_sel) if t_sel else None
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
