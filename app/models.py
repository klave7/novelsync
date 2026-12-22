from typing import Any, Dict, List, Optional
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
    sync_time: Optional[str] = None
    completed: Optional[bool] = None
    metadata_locked: Optional[bool] = None
    # Keys mapped to None remove the per-book override (revert to inheriting global setting)
    book_settings: Optional[Dict[str, Optional[str]]] = None


class ChapterIgnoreRequest(BaseModel):
    ignored: bool


class BulkChapterIgnoreRequest(BaseModel):
    chapter_ids: List[int]
    ignored: bool


class RefetchChaptersRequest(BaseModel):
    chapter_ids: List[int]


class BackupImportRequest(BaseModel):
    payload: Dict[str, Any]
    import_settings: bool = False
    import_parsers: bool = True
    import_books: bool = True


class UpdateSettingsRequest(BaseModel):
    settings: Dict[str, str]


class TestCleanerRequest(BaseModel):
    sample_text: str
    site_spam_terms: str = ""
    custom_regex_removals: str = ""


class CustomParserImportRequest(BaseModel):
    config_json: str = Field(..., min_length=2)


class CleanLibraryRequest(BaseModel):
    paths: List[str] = Field(default_factory=list)


class ImportEpubCommitRequest(BaseModel):
    import_token: str = Field(..., min_length=8)
    selected_indices: List[int] = Field(default_factory=list)
    placement: str = "smart"  # smart | before | after
    volume_label: str = ""
    overwrite_existing: bool = False
    rebuild_epub: bool = True
    filename: str = ""
