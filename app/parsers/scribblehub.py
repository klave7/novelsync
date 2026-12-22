from datetime import datetime, timedelta, timezone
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
RELATIVE_AGE_RE = re.compile(
    r"^\s*(\d+)\s+(second|sec|s|minute|min|m|hour|hr|h|day|d|week|wk|w|month|mo|year|yr|y)s?\s+ago\s*$",
    re.IGNORECASE,
)


def _parse_sh_date(raw: str, now: Optional[datetime] = None) -> str:
    """Parse a ScribbleHub TOC date string (title attr or text) into ISO-8601 UTC."""
    text = collapse_ws(raw)
    if not text:
        return ""

    # Already ISO-8601 (e.g. 2025-11-18T16:15:00Z or 2025-11-18)
    try:
        iso_cand = re.sub(r"\.(\d{6})\d+", r".\1", text.replace("Z", "+00:00"))
        dt = datetime.fromisoformat(iso_cand)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass

    # Standard ScribbleHub title & display formats
    # e.g. "Dec 21, 2026 04:15 PM", "Dec 21, 2026 16:15", "Dec 21, 2026", "December 21, 2026"
    for fmt in (
        "%b %d, %Y %I:%M %p",
        "%b %d, %Y %I:%M:%S %p",
        "%B %d, %Y %I:%M %p",
        "%B %d, %Y %I:%M:%S %p",
        "%b %d, %Y %H:%M",
        "%b %d, %Y %H:%M:%S",
        "%B %d, %Y %H:%M",
        "%b %d, %Y",
        "%B %d, %Y",
        "%d %b %Y",
        "%d %B %Y",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
    ):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue

    # Relative age fallback (e.g. "2 hours ago", "3 days ago", "yesterday", "just now")
    ref_now = now or datetime.now(timezone.utc)
    low = text.lower()
    if low in ("just now", "today"):
        return ref_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if low == "yesterday":
        return (ref_now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    m = RELATIVE_AGE_RE.match(text)
    if m:
        qty = int(m.group(1))
        unit = m.group(2).lower()
        if unit in ("second", "sec", "s"):
            delta = timedelta(seconds=qty)
        elif unit in ("minute", "min", "m"):
            delta = timedelta(minutes=qty)
        elif unit in ("hour", "hr", "h"):
            delta = timedelta(hours=qty)
        elif unit in ("day", "d"):
            delta = timedelta(days=qty)
        elif unit in ("week", "wk", "w"):
            delta = timedelta(weeks=qty)
        elif unit in ("month", "mo"):
            delta = timedelta(days=qty * 30)
        else:
            delta = timedelta(days=qty * 365)
        return (ref_now - delta).strftime("%Y-%m-%dT%H:%M:%SZ")

    return ""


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

            published_at = ""
            row = a.find_parent("li") or a.parent
            if row is not None:
                date_el = (
                    row.select_one("span.fic_date_pub")
                    or row.select_one("time[datetime]")
                    or row.select_one("time")
                    or row.select_one(".toc_date, .chapter-date")
                )
                if date_el is not None:
                    for cand in (
                        date_el.get("datetime"),
                        date_el.get("title"),
                        date_el.get_text(" "),
                    ):
                        if cand:
                            parsed = _parse_sh_date(str(cand))
                            if parsed:
                                published_at = parsed
                                break

            chapters.append(
                ChapterRef(
                    source_url=href,
                    title=collapse_ws(a.get_text()) or "Untitled Chapter",
                    remote_id=m.group(1) if m else "",
                    published_at=published_at,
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
