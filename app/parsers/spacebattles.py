import re
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse, urlunparse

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

THREAD_PATH_RE = re.compile(r"^(/threads/[^/]+)", re.IGNORECASE)


class SpaceBattlesParser(BaseParser):
    """
    Ported from dteviot/WebToEpub SpacebattlesParser.js.
    Supports XenForo threadmark forums: SpaceBattles, SufficientVelocity,
    QuestionableQuesting, and AlternateHistory.
    """

    site_name = "SpaceBattles / XenForo"
    domains = [
        "forums.spacebattles.com",
        "forums.sufficientvelocity.com",
        "alternatehistory.com",
        "forum.questionablequesting.com",
        "questionablequesting.com",
    ]
    description = "Supports XenForo threadmarked fictions (SpaceBattles, SufficientVelocity, QQ, AlternateHistory)."

    def normalize_url(self, url: str) -> str:
        parsed = urlparse(url.strip())
        m = THREAD_PATH_RE.match(parsed.path)
        if m:
            path = m.group(1).rstrip("/") + "/threadmarks"
            return urlunparse((parsed.scheme or "https", parsed.netloc, path, "", "", ""))
        return url.strip()

    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        self.check_bot_protection(html)
        base_url = self.normalize_url(url)
        soup = BeautifulSoup(html, "lxml")

        title_el = soup.select_one("h1.p-title-value")
        title = collapse_ws(title_el.get_text()) if title_el else self._fallback_title(soup)
        if not title:
            raise ParseError("Could not find thread title on XenForo page.")

        author_el = soup.select_one("a.username")
        author = collapse_ws(author_el.get_text()) if author_el else "Unknown"

        desc_el = soup.select_one("article.threadmarkListingHeader-extraInfoChild")
        description = collapse_ws(desc_el.get_text("\n")) if desc_el else self._fallback_description(soup)

        cover_img = soup.select_one(".threadmarkListingHeader-icon img")
        cover_url = (
            urljoin(base_url, cover_img["src"].strip())
            if cover_img and cover_img.get("src")
            else self._fallback_cover(soup, base_url)
        )

        chapters: List[ChapterRef] = []
        seen = set()
        for a in soup.select("div.structItem--threadmark a[href]"):
            if a.find("date") or a.find("time"):
                continue
            href = urljoin(base_url, a["href"].strip())
            path = urlparse(href).path
            if path.startswith("/awards/award"):
                continue
            if href in seen:
                continue
            seen.add(href)
            ch_title = collapse_ws(a.get_text()) or "Untitled Threadmark"
            post_id = urlparse(href).fragment or path.rstrip("/").split("/")[-1]
            chapters.append(ChapterRef(source_url=href, title=ch_title, remote_id=post_id))

        return BookMetadata(
            source_url=base_url,
            site_name=self.site_name,
            title=title,
            author=author,
            description=description,
            tags=[],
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
        parsed = urlparse(url)
        post_id = parsed.fragment or parsed.path.rstrip("/").split("/")[-1]

        article = soup.select_one(f"article.hasThreadmark[data-content='{post_id}']")
        if article is None and post_id:
            anchor = soup.find(id=post_id)
            if anchor:
                article = anchor.find_parent("article") or anchor.parent
        if article is None:
            article = soup.select_one("article.hasThreadmark") or soup.select_one("article.message")

        body = article.select_one("article.message-body .bbWrapper, article.message-body") if article else None
        if body is None:
            raise ParseError(f"Could not locate threadmark post '{post_id}' on {url}")

        strip_chrome_tags(body)
        resolve_lazy_images(body, url)

        title = fallback_title.strip()
        if not title and article:
            label = article.select_one("span.threadmarkLabel")
            title = collapse_ws(label.get_text()) if label else "Untitled Chapter"

        inner_html = body.decode_contents().strip()
        plain = collapse_ws(body.get_text(" "))
        return ChapterContent(
            title=title,
            content_html=inner_html,
            word_count=len(plain.split()) if plain else 0,
        )
