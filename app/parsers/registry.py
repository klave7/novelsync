from typing import Dict, List, Optional
from urllib.parse import urlparse

from app.parsers.base import BaseParser
from app.parsers.royalroad import RoyalRoadParser


class ParserRegistry:
    """
    Registry of site parsers, patterned after WebToEpub's parserFactory.
    Drop new BaseParser subclasses in app/parsers/ and register them here.
    """

    def __init__(self) -> None:
        self._parsers: List[BaseParser] = []

    def register(self, parser: BaseParser) -> None:
        self._parsers.append(parser)

    def get_parser_for_url(self, url: str) -> Optional[BaseParser]:
        parsed = urlparse(url.strip())
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return None
        for parser in self._parsers:
            if parser.can_handle(hostname):
                return parser
        return None

    def list_supported_sites(self) -> List[Dict[str, object]]:
        return [
            {
                "site_name": p.site_name,
                "domains": p.domains,
                "description": p.description,
                "status": "active",
            }
            for p in self._parsers
        ]


registry = ParserRegistry()
registry.register(RoyalRoadParser())
