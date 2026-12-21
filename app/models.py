from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class AddBookRequest(BaseModel):
    url: str = Field(..., min_length=5)
    auto_sync: bool = True
    download_now: bool = True


class UpdateBookRequest(BaseModel):
    title: Optional[str] = None
    author: Optional[str] = None
    auto_sync: Optional[bool] = None


class ChapterIgnoreRequest(BaseModel):
    ignored: bool


class BulkChapterIgnoreRequest(BaseModel):
    chapter_ids: List[int]
    ignored: bool


class UpdateSettingsRequest(BaseModel):
    settings: Dict[str, str]
