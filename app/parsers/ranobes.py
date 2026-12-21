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


class RanobesParser(BaseParser):
    """Ported from dteviot/WebToEpub RanobesParser.js."""

    site_name = "Ranobes"
    domains = ["ranobes.net", "ranobes.top", "ranobes.com"]
    description = "Supports Ranobes (ranobes.net, ranobes.top, ranobes.com)."

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h1.title")
        if title_el:
            for sub in title_el.select("span.subtitle, span[hidden]"):
                sub.decompose()
            title = collapse_ws(title_el.get_text())
        else:
            title = self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on Ranobes page.")

        author_el = soup.select_one("span[itemprop='creator'] a")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_el = soup.select_one("div.moreless__full, div[itemprop='description']")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(a.get_text())
            for a in soup.select("div.links[itemprop='genre'] a, .r-fullstory-spec a[href*='/tags/']")
            if collapse_ws(a.get_text())
        ]

        cover_img = soup.select_one("div.r-fullstory-poster img")
        cover_url = (
            urljoin(url, cover_img["src"].strip())
            if cover_img and cover_img.get("src")
            else self._fallback_cover(soup, url)
        )

        chapters: List[ChapterRef] = []
        seen = set()
        for a in soup.select("ul.chapters-scroll-list a[href], .cat_block a[href]"):
            href = urljoin(url, a["href"].strip())
            if href in seen:
                continue
            seen.add(href)
            t_el = a.select_one(".title")
            ch_title = collapse_ws(t_el.get_text() if t_el else a.get_text()) or "Untitled Chapter"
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

        content = soup.select_one("div#arrticle")
        if content is None:
            raise ParseError(f"Could not find chapter content (div#arrticle) on Ranobes: {url}")

        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("h1.title, div#arrticle h1, div#arrticle h2")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )


class LightNovelPubParser(BaseParser):
    """Supports LightNovelPub / LightNovelWorld / LightNovelCave / WebNovelPub / NovelFire family."""

    site_name = "LightNovelPub"
    domains = [
        "lightnovelpub.com",
        "lightnovelworld.com",
        "lightnovelcave.com",
        "webnovelpub.com",
        "novelfire.net",
        "novelfire.docsachhay.net",
    ]
    description = "Supports LightNovelPub, LightNovelWorld, LightNovelCave, WebNovelPub, and NovelFire."

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h1.novel-title, div.main-head h1")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on LightNovelPub-family page.")

        author_el = soup.select_one("div.author a span, div.author span[itemprop='author'], div.author a")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_el = soup.select_one("div.summary div.content, div.summary")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags = [
            collapse_ws(a.get_text())
            for a in soup.select("div.categories a, ul.content li a.tag")
            if collapse_ws(a.get_text())
        ]

        cover_img = soup.select_one("figure.cover img, div.fixed-img img")
        cover_url = (
            urljoin(url, (cover_img.get("data-src") or cover_img.get("src") or "").strip())
            if cover_img
            else self._fallback_cover(soup, url)
        )

        chapters: List[ChapterRef] = []
        seen = set()
        for a in soup.select("ul.chapter-list li a[href], .chapters a[href]"):
            href = urljoin(url, a["href"].strip())
            if href in seen:
                continue
            seen.add(href)
            t_el = a.select_one(".chapter-title, strong")
            ch_title = collapse_ws(t_el.get_text() if t_el else a.get_text()) or "Untitled Chapter"
            chapters.append(ChapterRef(source_url=href, title=ch_title))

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

        content = soup.select_one("div#chapter-container, div#content, div.chapter-content")
        if content is None:
            raise ParseError(f"Could not find chapter content on LightNovelPub-family page: {url}")

        for unwanted in content.select(".adsbox, .ad-container, .chapter-nav"):
            unwanted.decompose()
        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("span.chapter-title, h1, h2")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )


class WanderingInnParser(BaseParser):
    """Supports The Wandering Inn (wanderinginn.com)."""

    site_name = "The Wandering Inn"
    domains = ["wanderinginn.com"]
    description = "Supports wanderinginn.com table of contents and chapters."

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        chapters: List[ChapterRef] = []
        seen = set()
        toc = soup.select_one("div#table-of-contents, div.entry-content, main") or soup
        for a in toc.select("a[href]"):
            href = urljoin(url, a["href"].strip())
            if "wanderinginn.com/" not in href or "/table-of-contents" in href or "#" in href:
                continue
            ch_title = collapse_ws(a.get_text())
            if not ch_title or href in seen:
                continue
            seen.add(href)
            chapters.append(ChapterRef(source_url=href, title=ch_title))

        return BookMetadata(
            source_url=self.normalize_url(url),
            site_name=self.site_name,
            title="The Wandering Inn",
            author="pirateaba",
            description=self._fallback_description(soup),
            tags=["Fantasy", "LitRPG", "Web Serial"],
            cover_url=self._fallback_cover(soup, url),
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

        content = soup.select_one("div#reader-content, div.entry-content, article")
        if content is None:
            raise ParseError(f"Could not find chapter content on Wandering Inn: {url}")

        for nav in content.select("a[href*='table-of-contents'], .nav-links, .sharedaddy"):
            nav.decompose()
        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("h1.entry-title, h1")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
