from typing import Dict, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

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


class NovelCoolParser(BaseParser):
    """Ported from dteviot/WebToEpub NovelcoolParser.js."""

    site_name = "NovelCool"
    domains = ["novelcool.com"]
    description = "Supports novelcool.com (TOC, metadata, chapter cleaning, and site-name watermark removal)."

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h1.bookinfo-title")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on NovelCool page.")

        author_el = soup.select_one(".bookinfo-author a, .bookinfo-author")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"
        if author.lower().startswith("author:"):
            author = author[7:].strip() or "Unknown"

        desc_el = soup.select_one(".bk-summary-txt")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(el.get_text())
            for el in soup.select(".bk-cate-item, .bookinfo-category a")
            if collapse_ws(el.get_text())
        ]

        cover_img = soup.select_one(".bookinfo-pic img")
        cover_url = (
            urljoin(url, cover_img["src"].strip())
            if cover_img and cover_img.get("src")
            else self._fallback_cover(soup, url)
        )

        # NovelCool lists newest chapters first -> reverse to chronological order
        chapters: List[ChapterRef] = []
        seen = set()
        for a in soup.select(".chapter-item-list a[href]"):
            href = urljoin(url, a["href"].strip())
            if href in seen:
                continue
            seen.add(href)
            head = a.select_one("span.chapter-item-headtitle")
            ch_title = collapse_ws(head.get_text() if head else a.get_text()) or "Untitled Chapter"
            chapters.append(ChapterRef(source_url=href, title=ch_title))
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

    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        content = soup.select_one(".chapter-reading-section-list") or soup.select_one(".overflow-hidden")
        if content is None:
            raise ParseError(f"Could not find chapter content on NovelCool page: {url}")

        for unwanted in content.select(".chapter-end-mark, .chapter-section-report"):
            unwanted.decompose()
        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            h = soup.select_one("h2.chapter-title, h1")
            title = collapse_ws(h.get_text()) if h else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
