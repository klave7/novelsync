from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class AddBookRequest(BaseModel):
    url: str = Field(..., min_length=5)
    auto_sync: bool = True
    download_now: bool = False


class UpdateBookRequest(BaseModel):
    title: Optional[str] = None
    author: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[str] = None
    cover_url: Optional[str] = None
    auto_sync: Optional[bool] = None
    # Keys mapped to None remove the per-book override (revert to inheriting global setting)
    book_settings: Optional[Dict[str, Optional[str]]] = None


class ChapterIgnoreRequest(BaseModel):
    ignored: bool


class BulkChapterIgnoreRequest(BaseModel):
    chapter_ids: List[int]
    ignored: bool


class UpdateSettingsRequest(BaseModel):
    settings: Dict[str, str]


class TestCleanerRequest(BaseModel):
    sample_text: str
    site_spam_terms: str = ""
    custom_regex_removals: str = ""


class CustomParserImportRequest(BaseModel):
    config_json: str = Field(..., min_length=2)
