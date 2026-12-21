from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Dict, List, Optional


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


class BaseParser(ABC):
    """
    Base class for web novel site parsers, modeled after WebToEpub's Parser.
    Subclasses declare `site_name`, `domains`, and implement book/chapter extraction.
    """

    site_name: str = "Generic"
    domains: List[str] = []
    description: str = ""

    def can_handle(self, hostname: str) -> bool:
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

    @abstractmethod
    def parse_chapter_page(
        self,
        html: str,
        url: str,
        fallback_title: str = "",
        options: Optional[Dict[str, bool]] = None,
    ) -> ChapterContent:
        """Parse and clean a single chapter page into EPUB-ready HTML."""
