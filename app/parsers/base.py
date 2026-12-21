from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import re
from typing import Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

HtmlFetcher = Callable[[str], Awaitable[Tuple[int, str]]]


class ParseError(Exception):
    """Raised when a page cannot be parsed by a site parser."""


class BotProtectionError(ParseError):
    """Raised when the target site presents a bot challenge or blocks access (e.g. 403)."""


@dataclass
class ChapterRef:
    source_url: str
    title: str
    remote_id: str = ""
    published_at: str = ""
    volume_title: str = ""


@dataclass
class BookMetadata:
    source_url: str
    site_name: str
    title: str
    author: str = "Unknown"
    description: str = ""
    tags: List[str] = field(default_factory=list)
    cover_url: str = ""
    chapters: List[ChapterRef] = field(default_factory=list)


@dataclass
class ChapterContent:
    title: str
    content_html: str
    word_count: int = 0


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def resolve_lazy_images(container: Tag, base_url: str) -> None:
    """Resolve common lazy-loaded image attributes and drop empty <img> tags."""
    for img in container.find_all("img"):
        src = (
            img.get("src")
            or img.get("data-src")
            or img.get("data-lazy-src")
            or img.get("data-original")
            or ""
        ).strip()
        if not src or src.startswith("data:image/gif;base64,R0lGOD"):
            # Try data-src if placeholder gif was in src
            alt_src = (
                img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-original")
                or ""
            ).strip()
            src = alt_src if alt_src else ""
        if not src:
            img.decompose()
        else:
            img["src"] = urljoin(base_url, src)


def strip_chrome_tags(container: Tag) -> None:
    """Remove scripts, styles, iframes, forms, and common share/ad chrome."""
    for bad in container.select(
        "script, style, iframe, noscript, form, button, input, svg, "
        ".sharedaddy, .addtoany_share_save_container, .code-block, .ads, .adsbygoogle"
    ):
        bad.decompose()


class BaseParser(ABC):
    """
    Base class for web novel site parsers, modeled after WebToEpub's Parser.
    Subclasses declare `site_name`, `domains`, and implement book/chapter extraction.
    """

    site_name: str = "Generic"
    domains: List[str] = []
    description: str = ""
    is_fallback: bool = False

    def can_handle(self, hostname: str) -> bool:
        if self.is_fallback:
            return True
        host = hostname.lower().lstrip("www.")
        for domain in self.domains:
            d = domain.lower().lstrip("www.")
            if host == d or host.endswith("." + d):
                return True
        return False

    def normalize_url(self, url: str) -> str:
        return url.strip()

    def check_bot_protection(self, html: str, status_code: int = 200) -> None:
        if status_code in (403, 429, 503):
            raise BotProtectionError(
                f"{self.site_name} returned HTTP {status_code} (rate-limited or bot protection)."
            )

    @abstractmethod
    def parse_book_page(self, html: str, url: str) -> BookMetadata:
        """Parse the book's table-of-contents / info page."""

    async def fetch_additional_chapters(
        self,
        html: str,
        url: str,
        fetcher: HtmlFetcher,
    ) -> Optional[List[ChapterRef]]:
        """
        Optional hook for sites with paginated or separate TOC pages
        (e.g., ScribbleHub, NovelFull, AO3, Ranobes).
        Return a complete ChapterRef list to replace the initial page's list, or None.
        """
        return None

    @abstractmethod
    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        """Parse and clean a single chapter page into EPUB-ready HTML."""

    @staticmethod
    def _fallback_title(soup: BeautifulSoup) -> str:
        og = soup.select_one("meta[property='og:title']")
        if og and og.get("content", "").strip():
            return collapse_ws(og["content"])
        h1 = soup.find("h1")
        if h1 and collapse_ws(h1.get_text()):
            return collapse_ws(h1.get_text())
        if soup.title and collapse_ws(soup.title.get_text()):
            return collapse_ws(soup.title.get_text())
        return ""

    @staticmethod
    def _fallback_cover(soup: BeautifulSoup, base_url: str) -> str:
        og = soup.select_one("meta[property='og:image'], meta[name='twitter:image']")
        if og and og.get("content", "").strip():
            return urljoin(base_url, og["content"].strip())
        return ""

    @staticmethod
    def _fallback_description(soup: BeautifulSoup) -> str:
        og = soup.select_one("meta[property='og:description'], meta[name='description']")
        if og and og.get("content", "").strip():
            return collapse_ws(og["content"])
        return ""
