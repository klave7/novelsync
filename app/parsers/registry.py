from typing import Dict, List, Optional
from urllib.parse import urlparse

from app.database import list_custom_parsers
from app.parsers.ao3 import ArchiveOfOurOwnParser
from app.parsers.base import BaseParser
from app.parsers.custom_json import CustomJsonParser
from app.parsers.generic import SmartGenericParser
from app.parsers.madara import MadaraParser
from app.parsers.novelcool import NovelCoolParser
from app.parsers.novelfull import NovelFullParser
from app.parsers.ranobes import LightNovelPubParser, RanobesParser, WanderingInnParser
from app.parsers.royalroad import RoyalRoadParser
from app.parsers.scribblehub import ScribbleHubParser
from app.parsers.spacebattles import SpaceBattlesParser


class ParserRegistry:
    """
    Registry of site parsers, patterned after WebToEpub's parserFactory.
    All parsers are enabled automatically; unrecognized domains fall back
    to SmartGenericParser (auto-detecting Madara, WordPress, and common novel layouts).
    """

    def __init__(self) -> None:
        self._parsers: List[BaseParser] = []
        self._fallback: Optional[BaseParser] = None

    def register(self, parser: BaseParser) -> None:
        if parser.is_fallback:
            self._fallback = parser
        else:
            self._parsers.append(parser)

    def get_parser_for_url(self, url: str) -> Optional[BaseParser]:
        parsed = urlparse(url.strip())
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            return None

        # User-imported custom JSON parsers take priority (survive Docker updates
        # and can even override a built-in site if its markup changes).
        try:
            for item in list_custom_parsers():
                cfg = item.get("config") or {}
                if cfg:
                    cp = CustomJsonParser(cfg)
                    if cp.can_handle(hostname):
                        return cp
        except Exception:
            pass

        for parser in self._parsers:
            if parser.can_handle(hostname):
                return parser
        return self._fallback

    def list_supported_sites(self) -> List[Dict[str, object]]:
        sites = [
            {
                "site_name": p.site_name,
                "domains": p.domains,
                "description": p.description,
                "status": "active",
            }
            for p in self._parsers
        ]
        if self._fallback:
            sites.append(
                {
                    "site_name": self._fallback.site_name,
                    "domains": ["*"],
                    "description": self._fallback.description,
                    "status": "active",
                }
            )
        return sites


registry = ParserRegistry()
registry.register(RoyalRoadParser())
registry.register(ScribbleHubParser())
registry.register(NovelCoolParser())
registry.register(ArchiveOfOurOwnParser())
registry.register(SpaceBattlesParser())
registry.register(NovelFullParser())
registry.register(MadaraParser())
registry.register(RanobesParser())
registry.register(LightNovelPubParser())
registry.register(WanderingInnParser())
registry.register(SmartGenericParser())
