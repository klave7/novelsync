import re
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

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


class NovelFullParser(BaseParser):
    """
    Ported from dteviot/WebToEpub NovelfullParser.js.
    Covers 35+ NovelFull / NovelBin / AllNovel / ReadNovelFull / FreeWebNovel mirror domains.
    """

    site_name = "NovelFull"
    domains = [
        "allnovel.org",
        "allnovelbin.net",
        "allnovelfull.app",
        "allnovelfull.com",
        "allnovelfull.net",
        "allnovelnext.com",
        "all-novelfull.net",
        "boxnovel.com",
        "boxnovelfull.com",
        "freewebnovel.com",
        "freewn.com",
        "novel-bin.com",
        "novel-bin.net",
        "novel-bin.org",
        "novel-next.com",
        "novelactive.org",
        "novelbin.com",
        "novelbin.me",
        "novelbin.net",
        "novelbin.org",
        "noveldrama.org",
        "novelfull.com",
        "novelfull.net",
        "novelfullbook.com",
        "novelfulll.com",
        "novellume.com",
        "novelmax.net",
        "novelnext.com",
        "novelnext.dramanovels.io",
        "novelnext.net",
        "novelnextz.com",
        "novelping.com",
        "noveltrust.net",
        "novelusb.com",
        "novelusb.net",
        "novelxo.net",
        "novlove.com",
        "readnovelfull.com",
        "readnovelfull.me",
        "topnovelfull.com",
        "zinnovel.net",
    ]
    description = "Supports NovelFull, NovelBin, AllNovel, ReadNovelFull, FreeWebNovel, BoxNovel, and mirrors."

    @staticmethod
    def _extract_toc_links(soup: BeautifulSoup, base_url: str) -> List[ChapterRef]:
        chapters: List[ChapterRef] = []
        links = soup.select("ul.list-chapter a[href]")
        if not links:
            tpl = soup.find("template")
            if tpl:
                links = tpl.select("li a[href]")
        if not links:
            links = soup.select("#list-chapter a[href], .ul-list5 a[href]")
        for a in links:
            href = urljoin(base_url, a["href"].strip())
            title = collapse_ws(a.get("title") or a.get_text()) or "Untitled Chapter"
            chapters.append(ChapterRef(source_url=href, title=title))
        return chapters

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h3.title, h1.tit, h1.title")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find book title on NovelFull-family page.")

        author = "Unknown"
        for li in soup.select("ul.info-meta li, div.info div"):
            txt = collapse_ws(li.get_text(" "))
            if "author" in txt.lower():
                a_links = [collapse_ws(a.get_text()) for a in li.select("a") if collapse_ws(a.get_text())]
                if a_links:
                    author = ", ".join(a_links)
                    break

        desc_el = soup.select_one("div.desc-text, div.inner, div.txt")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        tags: List[str] = []
        for li in soup.select("ul.info-meta li, div.info div"):
            if "genre" in li.get_text().lower() or "tag" in li.get_text().lower():
                for a in li.select("a"):
                    t = collapse_ws(a.get_text())
                    if t:
                        tags.append(t)

        cover_img = soup.select_one("div.book img, div.books img, div.pic img")
        cover_url = (
            urljoin(url, (cover_img.get("data-src") or cover_img.get("src") or "").strip())
            if cover_img
            else self._fallback_cover(soup, url)
        )

        chapters = self._extract_toc_links(soup, url)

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
        soup = BeautifulSoup(html, "lxml")
        last_link = soup.select_one("li.last a[href]")
        if not last_link:
            return None

        last_href = urljoin(url, last_link["href"].strip())
        limit_str = last_link.get("data-page")
        parsed = urlparse(last_href)
        qs = parse_qs(parsed.query)
        page_is_one_indexed = False

        if limit_str is None:
            if "page" in qs:
                limit_str = qs["page"][0]
                page_is_one_indexed = True
            elif "page_num" in qs:
                limit_str = qs["page_num"][0]
        try:
            limit = int(limit_str) if page_is_one_indexed else int(limit_str) + 1
        except (TypeError, ValueError):
            return None

        if limit <= 1:
            return None

        chapters = self._extract_toc_links(soup, url)
        seen = {c.source_url for c in chapters}
        host = (parsed.hostname or "").lower()

        for i in range(2, min(limit, 150) + 1):
            if "novelfulll.com" in host:
                query = urlencode({"page_num": i})
            else:
                query = urlencode({"page": i, "per-page": 50})
            toc_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", query, ""))
            status, page_html = await fetcher(toc_url)
            # A rate-limit/block mid-pagination must fail loudly, not save a truncated chapter list.
            self.check_bot_protection(page_html, status)
            if status >= 400:
                break
            page_soup = BeautifulSoup(page_html, "lxml")
            partial = self._extract_toc_links(page_soup, url)
            added = 0
            for c in partial:
                if c.source_url not in seen:
                    seen.add(c.source_url)
                    chapters.append(c)
                    added += 1
            if added == 0:
                break

        return chapters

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
            soup.select_one("#chr-content")
            or soup.select_one("#chapter-content")
            or soup.select_one("div.txt")
        )
        if content is None:
            raise ParseError(f"Could not find chapter content on NovelFull-family page: {url}")

        for unwanted in content.select(".ads, .unlock-buttons, .chapter-nav, .btn-group"):
            unwanted.decompose()
        strip_chrome_tags(content)
        resolve_lazy_images(content, url)

        title = fallback_title.strip()
        if not title:
            t_el = soup.select_one("a.chr-title, span.chr-text, h2, h1")
            title = collapse_ws(t_el.get_text()) if t_el else "Untitled Chapter"

        inner_html = content.decode_contents().strip()
        plain = collapse_ws(content.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
