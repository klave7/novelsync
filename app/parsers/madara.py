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


class MadaraParser(BaseParser):
    """
    Ported from dteviot/WebToEpub MadaraParser.js.
    Handles WordPress Madara-theme novel sites (powers dozens of WebToEpub sites).
    """

    site_name = "Madara WordPress"
    domains = [
        "wuxiaworld.site",
        "listnovel.com",
        "morenovel.net",
        "nightcomic.com",
        "mangasushi.net",
        "indratranslations.com",
        "kdtnovels.com",
        "1stkissnovel.org",
        "vipnovel.com",
        "zinnovel.com",
        "novelmultiverse.com",
        "sleepytranslations.com",
        "translatinotaku.net",
        "foxaholic.com",
        "hostednovel.com",
    ]
    description = "Supports WordPress Madara-theme novel sites (wuxiaworld.site, vipnovel, foxaholic, etc.)."

    @staticmethod
    def matches_dom(soup: BeautifulSoup) -> bool:
        return bool(soup.select("li.wp-manga-chapter a") or soup.select("div.reading-content"))

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("div.post-title h1, h1")
        if title_el:
            # Remove badge spans inside Madara titles (e.g. "HOT", "NEW")
            for badge in title_el.select("span.manga-title-badges"):
                badge.decompose()
            title = collapse_ws(title_el.get_text())
        else:
            title = self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on Madara page.")

        author_el = soup.select_one("div.author-content a")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_el = soup.select_one("div.summary__content, div.manga-summary, div.excerpt-content")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(a.get_text())
            for a in soup.select("div.genres-content a[rel='tag'], div.tags-content a")
            if collapse_ws(a.get_text())
        ]

        cover_img = soup.select_one("div.summary_image img")
        cover_url = (
            urljoin(url, (cover_img.get("data-src") or cover_img.get("src") or "").strip())
            if cover_img
            else self._fallback_cover(soup, url)
        )

        # Madara lists newest chapters first -> reverse to chronological
        chapters: List[ChapterRef] = []
        seen = set()
        for a in soup.select("li.wp-manga-chapter a[href]"):
            href = (a.get("href") or "").strip()
            if not href or href == "#":
                continue
            full_url = urljoin(url, href)
            if full_url in seen:
                continue
            seen.add(full_url)
            chapters.append(
                ChapterRef(
                    source_url=full_url,
                    title=collapse_ws(a.get_text()) or "Untitled Chapter",
                )
            )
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

        content = (
            soup.select_one(".reading-content .text-left")
            or soup.select_one("div.reading-content")
            or soup.select_one("div.entry-content")
        )
        if content is None:
            raise ParseError(f"Could not find chapter content on Madara page: {url}")

        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("ol.breadcrumb li.active, h3.chapter-name, h1")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
