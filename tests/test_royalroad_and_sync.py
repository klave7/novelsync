import zipfile
from functools import partial
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.database import db_session, init_db, update_settings
from app.epub_builder import resolve_epub_path
from app.parsers.base import BotProtectionError, ChapterRef
from app.parsers.royalroad import RoyalRoadParser
from app.sync_engine import merge_remote_chapters, rebuild_book_epub

SAMPLE_BOOK_URL = "https://www.royalroad.com/fiction/63759/super-supportive"

SAMPLE_FICTION_HTML = """<!DOCTYPE html>
<html>
<head>
  <title>Super Supportive | Royal Road</title>
  <meta property="og:title" content="Super Supportive" />
  <meta property="og:image" content="https://www.royalroadcdn.com/public/covers-large/63759-super-supportive.jpg" />
  <meta property="books:author" content="Sleyca" />
  <meta property="og:description" content="Alden is a young man in a world of superheroes." />
  <script type="application/ld+json">
  {
    "@type": "Book",
    "name": "Super Supportive",
    "author": {"@type": "Person", "name": "Sleyca"},
    "description": "<p>Alden is a young man in a world of superheroes and alien wizards.</p><p>He just wants to be a good sidekick.</p>",
    "genre": ["Sci-fi", "Superhero", "Slice of Life"]
  }
  </script>
</head>
<body>
  <div class="fic-header">
    <div class="col">
      <h1>Super Supportive</h1>
      <a href="/profile/336108">Sleyca</a>
    </div>
  </div>
  <div class="fiction-info">
    <a class="fiction-tag" href="/fictions/search?tagsAdd=sci_fi">Sci-fi</a>
    <a class="fiction-tag" href="/fictions/search?tagsAdd=super_heroes">Super Heroes</a>
  </div>
  <script>
    window.chapters = [
      {"id": 1089001, "title": "Chapter 1: The Wish", "slug": "chapter-1-the-wish", "url": "/fiction/63759/super-supportive/chapter/1089001/chapter-1-the-wish", "date": "2023-02-01T00:00:00Z"},
      {"id": 1089002, "title": "Announcement: Quick Hiatus", "slug": "announcement-quick-hiatus", "url": "/fiction/63759/super-supportive/chapter/1089002/announcement-quick-hiatus", "date": "2023-02-02T00:00:00Z"},
      {"id": 1089003, "title": "Chapter 2: The System", "slug": "chapter-2-the-system", "url": "/fiction/63759/super-supportive/chapter/1089003/chapter-2-the-system", "date": "2023-02-03T00:00:00Z"}
    ];
  </script>
</body>
</html>
"""

SAMPLE_CHAPTER_HTML = """<!DOCTYPE html>
<html>
<head>
  <title>Chapter 1: The Wish - Super Supportive | Royal Road</title>
  <style>
    .cnXyZ12345678901234567890123456789012345678901 { display: none; }
    .normal-class { font-weight: bold; }
  </style>
</head>
<body>
  <div class="page-content-wrapper">
    <div class="portlet-body">
      <div class="author-note-portlet">
        <div class="author-note"><p>Support me on Patreon! Top author note.</p></div>
      </div>
      <div class="chapter-inner chapter-content">
        <p class="cnAbC12345678901234567890123456789012345678901">Alden looked up at the twilight sky.</p>
        <p class="cnXyZ12345678901234567890123456789012345678901">This story has been stolen from Royal Road. Report it if you see it elsewhere.</p>
        <p>The Artonans had arrived fifty years ago.</p>
        <p><a href="https://www.royalroadl.com/fiction/63759/prev">Previous Chapter</a> &lt;--&gt; <a href="https://www.royalroad.com/fiction/63759/super-supportive/chapter/1089002">Next Chapter</a></p>
      </div>
      <div class="author-note-card">
        <p>Bottom author note — thanks for reading!</p>
      </div>
    </div>
    <div id="comments" class="comments-section">
      <p>Reader Comment: First! Love this chapter!</p>
    </div>
  </div>
</body>
</html>
"""


def test_royalroad_url_normalization():
    parser = RoyalRoadParser()
    assert (
        parser.normalize_url("https://royalroadl.com/fiction/63759/super-supportive/chapter/1089001/chapter-1")
        == "https://www.royalroad.com/fiction/63759/super-supportive"
    )
    assert (
        parser.normalize_url("https://www.royalroad.com/fiction/63759/super-supportive/")
        == "https://www.royalroad.com/fiction/63759/super-supportive"
    )


def test_royalroad_parse_book_page():
    parser = RoyalRoadParser()
    meta = parser.parse_book_page(SAMPLE_FICTION_HTML, SAMPLE_BOOK_URL)
    assert meta.title == "Super Supportive"
    assert meta.author == "Sleyca"
    assert "Sci-fi" in meta.tags
    assert "Super Heroes" in meta.tags
    assert "alien wizards" in meta.description
    assert meta.cover_url.endswith("63759-super-supportive.jpg")
    assert len(meta.chapters) == 3
    assert meta.chapters[0].remote_id == "1089001"
    assert meta.chapters[0].title == "Chapter 1: The Wish"
    assert meta.chapters[0].source_url == (
        "https://www.royalroad.com/fiction/63759/super-supportive/chapter/1089001/chapter-1-the-wish"
    )


def test_royalroad_chapter_cleaning():
    parser = RoyalRoadParser()
    ch = parser.parse_chapter_page(
        SAMPLE_CHAPTER_HTML,
        "https://www.royalroad.com/fiction/63759/super-supportive/chapter/1089001/chapter-1-the-wish",
        fallback_title="Chapter 1: The Wish",
        options={"remove_author_notes": True, "remove_watermarks": True},
    )
    assert ch.title == "Chapter 1: The Wish"
    assert "Alden looked up at the twilight sky." in ch.content_html
    assert "The Artonans had arrived fifty years ago." in ch.content_html
    # Watermark, author notes, comments, random class, nav links must all be gone
    assert "stolen from Royal Road" not in ch.content_html
    assert "Patreon" not in ch.content_html
    assert "Bottom author note" not in ch.content_html
    assert "Reader Comment" not in ch.content_html
    assert "cnAbC" not in ch.content_html
    assert "<-->" not in ch.content_html
    assert ch.word_count > 10


def test_royalroad_bot_protection_detection():
    parser = RoyalRoadParser()
    bot_html = "<html><head><title>Making sure you're not a bot!</title></head><body></body></html>"
    with pytest.raises(BotProtectionError):
        parser.parse_book_page(bot_html, SAMPLE_BOOK_URL)


@pytest.mark.parametrize(
    ("headers", "html", "provider"),
    [
        ({"cf-mitigated": "challenge"}, "Verification required", "Cloudflare"),
        ({}, "<title>Just a moment...</title>", "RoyalRoad"),
    ],
)
def test_add_book_reports_upstream_challenge(tmp_path, monkeypatch, headers, html, provider):
    import app.database as db
    from app.main import app

    db_path = tmp_path / "challenge.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)
    init_db(db_path)

    def respond(request):
        assert str(request.url) == SAMPLE_BOOK_URL
        return httpx.Response(403, headers=headers, text=html)

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport))

    client = TestClient(app)
    try:
        response = client.post("/api/books", json={"url": SAMPLE_BOOK_URL})
        assert response.status_code == 502
        assert f"{provider} requires verification for this page (HTTP 403)" in response.json()["detail"]
        assert client.get("/api/books").json() == []
    finally:
        client.close()


def test_stub_protection_ignore_and_epub_build(tmp_path: Path):
    db_path = tmp_path / "test.db"
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    init_db(db_path)
    update_settings({"output_dir": str(out_dir), "output_layout": "flat"}, db_path)

    # Insert a book
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, description, tags, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', 'Great story.', 'Sci-fi', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        )
        book_id = cur.lastrowid

    # Day 1: 3 chapters published
    day1 = [
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/101/ch1", "Chapter 1", "101"),
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/102/an", "Announcement: Hiatus", "102"),
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/103/ch2", "Chapter 2", "103"),
    ]
    stats1 = merge_remote_chapters(book_id, day1, db_path=db_path)
    assert stats1["added"] == 3

    # Simulate downloading all 3 chapters
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE chapters SET downloaded = 1, content_html = '<p>Content for ' || title || '</p>', word_count = 100 WHERE book_id = ?",
            (book_id,),
        )
        # User ignores Chapter 2 ("Announcement: Hiatus")
        conn.execute(
            "UPDATE chapters SET ignored = 1 WHERE book_id = ? AND remote_id = '102'",
            (book_id,),
        )

    # Day 2: Author stubs Chapter 1 (removes it for Amazon KU) and posts Chapter 3!
    day2 = [
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/102/an", "Announcement: Hiatus", "102"),
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/103/ch2", "Chapter 2", "103"),
        ChapterRef(f"{SAMPLE_BOOK_URL}/chapter/104/ch3", "Chapter 3", "104"),
    ]
    stats2 = merge_remote_chapters(book_id, day2, db_path=db_path)
    assert stats2["added"] == 1
    assert stats2["newly_removed_upstream"] == 1

    # Simulate downloading the newly added Chapter 3
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE chapters SET downloaded = 1, content_html = '<p>Content for Chapter 3</p>', word_count = 120 WHERE book_id = ? AND remote_id = '104'",
            (book_id,),
        )
        rows = conn.execute(
            "SELECT remote_id, chapter_order, downloaded, ignored, removed_upstream FROM chapters WHERE book_id = ? ORDER BY chapter_order",
            (book_id,),
        ).fetchall()

    # Verify Chapter 1 is still there (marked removed_upstream=1), Announcement is still ignored, Chapter 3 is appended
    assert [(r["remote_id"], r["downloaded"], r["ignored"], r["removed_upstream"]) for r in rows] == [
        ("101", 1, 0, 1),
        ("102", 1, 1, 0),
        ("103", 1, 0, 0),
        ("104", 1, 0, 0),
    ]

    # Build EPUB and inspect its contents
    epub_path = rebuild_book_epub(book_id, db_path=db_path)
    assert epub_path is not None
    assert epub_path == out_dir / "Super Supportive.epub"
    assert epub_path.is_file()

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        chap_files = sorted(n for n in names if "chap_" in n and n.endswith(".xhtml"))
        # Only 3 chapters included (Chapter 1 [stub-protected!], Chapter 2, Chapter 3) — Announcement excluded!
        assert len(chap_files) == 3
        all_text = "\n".join(zf.read(f).decode("utf-8") for f in chap_files)
        assert "Content for Chapter 1" in all_text
        assert "Content for Chapter 2" in all_text
        assert "Content for Chapter 3" in all_text
        assert "Announcement: Hiatus" not in all_text


def test_output_layouts():
    assert resolve_epub_path("/output", "flat", "Super Supportive", "Sleyca") == Path(
        "/output/Super Supportive.epub"
    )
    assert resolve_epub_path("/output", "author_folder", "Super Supportive", "Sleyca") == Path(
        "/output/Sleyca/Super Supportive.epub"
    )
    assert resolve_epub_path("/output", "book_folder", "Super Supportive", "Sleyca") == Path(
        "/output/Super Supportive/Super Supportive.epub"
    )
    assert resolve_epub_path("/output", "author_book_folder", "Super Supportive", "Sleyca") == Path(
        "/output/Sleyca/Super Supportive/Super Supportive.epub"
    )


def test_fastapi_endpoints_smoke(tmp_path: Path, monkeypatch):
    import app.config as cfg
    import app.database as db
    import app.main as main_mod

    db_file = tmp_path / "api_test.db"
    out_dir = tmp_path / "api_out"
    out_dir.mkdir()
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "DB_PATH", db_file)
    monkeypatch.setattr(cfg, "COVERS_DIR", tmp_path / "covers")
    monkeypatch.setattr(db, "DB_PATH", db_file)

    with TestClient(main_mod.app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "NovelSync" in r.text

        r = client.get("/api/books")
        assert r.status_code == 200
        assert r.json() == []

        r = client.get("/api/settings")
        assert r.status_code == 200
        data = r.json()
        assert data["settings"]["output_layout"] == "flat"
        assert any(s["site_name"] == "RoyalRoad" for s in data["supported_sites"])

        r = client.put(
            "/api/settings",
            json={"settings": {"output_dir": str(out_dir), "sync_time": "05:30"}},
        )
        assert r.status_code == 200
        assert r.json()["settings"]["sync_time"] == "05:30"

        r = client.get("/api/status")
        assert r.status_code == 200
        assert "next_sync_at" in r.json()

        r = client.post(
            "/api/tools/test-cleaner",
            json={
                "sample_text": "He stepped forward (ｎ.о.ｖ.е.ｌ.с.о.о.ｌ.с.о.ｍ) into the night.\nRead more at n\u200bo\u200bv\u200be\u200bl\u200bc\u200bo\u200bo\u200bl.com!",
                "site_spam_terms": "",
            },
        )
        assert r.status_code == 200
        cleaned = r.json()["cleaned_html"]
        assert "He stepped forward" in cleaned
        assert "into the night." in cleaned
        assert "Read more" not in cleaned
        assert "novelcool" not in cleaned.lower()


def test_obfuscated_site_spam_cleaner():
    from app.cleaner import clean_chapter_html

    html_in = """
    <h2>Chapter 5: The Duel</h2>
    <p>Alden drew his breath carefully.</p>
    <p>Visit ｎｏｖｅｌｃｏｏｌ．ｃｏｍ for the best novel reading experience!</p>
    <p>The knight raised his blade (n.o.v.e.l.c.o.o.l.c.o.m) and charged forward.</p>
    <p>She whispered quietly, "<span>n</span><span>\u200bo</span><span>v</span><span>е</span><span>l</span><span>c</span><span>0</span><span>0</span><span>l</span>" before vanishing.</p>
    <p>Read latest chapters at c\u0443b\u0435rn\u043ev\u0435ls.net!</p>
    <p>Click <a href="https://example.com">this spell</a> to see.</p>
    <p><img src="https://example.com/pic.png" /></p>
    <p>&nbsp;</p>
    <div class="ad-banner">Buy coins now!</div>
    """

    cleaned, wc = clean_chapter_html(
        html_in,
        chapter_title="Chapter 5: The Duel",
        options={
            "remove_site_spam": True,
            "site_spam_terms": "cybernovels.net",
            "remove_hyperlinks": True,
            "remove_empty_paragraphs": True,
            "remove_duplicate_chapter_title": True,
            "skip_images": True,
            "custom_remove_selectors": ".ad-banner",
        },
    )

    assert "Chapter 5: The Duel" not in cleaned  # duplicate title stripped
    assert "Alden drew his breath carefully." in cleaned
    assert "The knight raised his blade" in cleaned
    assert "and charged forward." in cleaned
    assert "n.o.v.e.l.c.o.o.l" not in cleaned
    assert "best novel reading experience" not in cleaned
    assert "c00l" not in cleaned
    assert "cybernovels" not in cleaned.lower()
    assert "Buy coins now!" not in cleaned
    assert "<a " not in cleaned
    assert "this spell" in cleaned  # link text preserved
    assert "<img" not in cleaned  # images skipped
    assert "&nbsp;" not in cleaned
    assert wc > 10


def test_per_book_settings_and_reclean_rebuild(tmp_path: Path):
    import json
    from app.models import AddBookRequest

    # Default AddBookRequest should NOT download immediately
    req = AddBookRequest(url=SAMPLE_BOOK_URL)
    assert req.download_now is False

    db_path = tmp_path / "perbook.db"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    init_db(db_path)
    update_settings({"output_dir": str(out_dir), "output_layout": "flat"}, db_path)

    overrides = {
        "custom_filename": "Super Supportive Custom",
        "include_info_page": "false",
        "custom_css": "p { text-indent: 1.5em; }",
        "site_spam_terms": "mybadsite.org",
    }
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, settings_json, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', ?, '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL, json.dumps(overrides)),
        )
        book_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO chapters (book_id, remote_id, source_url, title, chapter_order, content_html, word_count, downloaded, created_at)
            VALUES (?, '1', ?, 'Ch 1', 1, '<p>Real prose.</p><p>Read at m.y.b.a.d.s.i.t.e.o.r.g</p>', 10, 1, '2026-01-01T00:00:00Z')
            """,
            (book_id, f"{SAMPLE_BOOK_URL}/chapter/1"),
        )

    epub_path = rebuild_book_epub(book_id, db_path=db_path, reclean=True)
    assert epub_path == out_dir / "Super Supportive Custom.epub"
    assert epub_path.is_file()

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        assert not any("info.xhtml" in n for n in names)
        css_name = next(n for n in names if n.endswith("main.css"))
        assert "text-indent: 1.5em;" in zf.read(css_name).decode("utf-8")
        ch_name = next(n for n in names if "chap_00001.xhtml" in n)
        ch_text = zf.read(ch_name).decode("utf-8")
        assert "Real prose." in ch_text
        assert "m.y.b.a.d.s.i.t.e" not in ch_text


def test_multi_site_parser_registry_and_parsing():
    from app.parsers import registry

    # Dedicated parsers match their domains
    assert registry.get_parser_for_url("https://www.royalroad.com/fiction/63759/super-supportive").site_name == "RoyalRoad"
    assert registry.get_parser_for_url("https://www.scribblehub.com/series/12345/my-book/").site_name == "ScribbleHub"
    assert registry.get_parser_for_url("https://www.novelcool.com/novel/My-Novel.html").site_name == "NovelCool"
    assert registry.get_parser_for_url("https://archiveofourown.org/works/123456").site_name == "Archive of Our Own"
    assert registry.get_parser_for_url("https://forums.spacebattles.com/threads/worm.12345/").site_name == "SpaceBattles / XenForo"
    assert registry.get_parser_for_url("https://novelfull.com/my-book.html").site_name == "NovelFull"
    assert registry.get_parser_for_url("https://novelbin.com/b/my-book").site_name == "NovelFull"
    assert registry.get_parser_for_url("https://wuxiaworld.site/novel/my-book/").site_name == "Madara WordPress"
    assert registry.get_parser_for_url("https://ranobes.top/novels/123-book.html").site_name == "Ranobes"
    assert registry.get_parser_for_url("https://www.lightnovelpub.com/novel/my-book").site_name == "LightNovelPub"
    assert registry.get_parser_for_url("https://wanderinginn.com/table-of-contents/").site_name == "The Wandering Inn"
    # Unknown novel site falls back to SmartGenericParser instead of failing
    assert registry.get_parser_for_url("https://some-indie-novel-blog.example/book").is_fallback is True

    # NovelCool book & chapter parse (including reverse order & report-element stripping)
    nc = registry.get_parser_for_url("https://www.novelcool.com/novel/Test.html")
    nc_meta = nc.parse_book_page(
        """
        <html><body>
          <h1 class="bookinfo-title">Star Forge</h1>
          <div class="bookinfo-author"><a href="/a/1">Nova</a></div>
          <div class="bk-summary-txt">A sci-fi epic.</div>
          <div class="chapter-item-list">
            <a href="/chapter/2"><span class="chapter-item-headtitle">Ch 2</span></a>
            <a href="/chapter/1"><span class="chapter-item-headtitle">Ch 1</span></a>
          </div>
        </body></html>
        """,
        "https://www.novelcool.com/novel/Test.html",
    )
    assert nc_meta.title == "Star Forge"
    assert nc_meta.author == "Nova"
    assert [c.title for c in nc_meta.chapters] == ["Ch 1", "Ch 2"]

    nc_ch = nc.parse_chapter_page(
        """
        <html><body>
          <div class="chapter-reading-section-list">
            <p>The stars burned bright.</p>
            <div class="chapter-end-mark">END</div>
            <div class="chapter-section-report">Report error</div>
          </div>
        </body></html>
        """,
        "https://www.novelcool.com/chapter/1",
        fallback_title="Ch 1",
    )
    assert "The stars burned bright." in nc_ch.content_html
    assert "Report error" not in nc_ch.content_html

    # ScribbleHub author note stripping
    sh = registry.get_parser_for_url("https://www.scribblehub.com/series/1/test/")
    sh_ch = sh.parse_chapter_page(
        """
        <html><body>
          <div id="chp_raw">
            <div class="wi_authornotes"><p>Author note here</p></div>
            <p>Chapter text begins.</p>
          </div>
        </body></html>
        """,
        "https://www.scribblehub.com/read/1/chapter/10/",
        fallback_title="Chapter 1",
        options={"remove_author_notes": True},
    )
    assert "Chapter text begins." in sh_ch.content_html
    assert "Author note here" not in sh_ch.content_html

    # Site icons exist
    assert Path("app/static/icon.png").is_file()
    assert Path("app/static/favicon.png").is_file()
    assert Path("app/static/apple-touch-icon.png").is_file()


def test_custom_json_parser_import_and_usage(tmp_path: Path, monkeypatch):
    import app.config as cfg
    import app.database as db
    import app.main as main_mod
    from app.parsers import registry

    db_file = tmp_path / "custom_parser.db"
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "DB_PATH", db_file)
    monkeypatch.setattr(db, "DB_PATH", db_file)

    fenced_json = """```json
    {
      "name": "GalaxyReads",
      "domains": ["galaxyreads.example"],
      "title_selector": "h1.story-name",
      "author_selector": ".story-writer",
      "description_selector": ".story-blurb",
      "chapter_link_selector": "ul.toc-list a",
      "reverse_chapters": true,
      "content_selector": "div.story-body",
      "remove_selectors": [".promo-box"],
      "author_note_selectors": [".an-block"],
      "watermark_terms": ["galaxyreads.example"]
    }
    ```"""

    with TestClient(main_mod.app) as client:
        r = client.post("/api/custom-parsers", json={"config_json": fenced_json})
        assert r.status_code == 200
        saved = r.json()
        assert saved["name"] == "GalaxyReads"
        assert saved["domains"] == "galaxyreads.example"

        # Registry now resolves galaxyreads.example to our imported CustomJsonParser
        parser = registry.get_parser_for_url("https://www.galaxyreads.example/book/42")
        assert parser is not None
        assert parser.site_name == "GalaxyReads"

        meta = parser.parse_book_page(
            """
            <html><body>
              <h1 class="story-name">Orbit Drifter</h1>
              <span class="story-writer">Captain K</span>
              <div class="story-blurb">Drifting through the stars.</div>
              <ul class="toc-list">
                <li><a href="/book/42/ch2">Chapter 2</a></li>
                <li><a href="/book/42/ch1">Chapter 1</a></li>
              </ul>
            </body></html>
            """,
            "https://www.galaxyreads.example/book/42",
        )
        assert meta.title == "Orbit Drifter"
        assert meta.author == "Captain K"
        assert [c.title for c in meta.chapters] == ["Chapter 1", "Chapter 2"]

        ch = parser.parse_chapter_page(
            """
            <html><body>
              <div class="story-body">
                <div class="an-block">Author note to strip</div>
                <p>The thrusters ignited.</p>
                <div class="promo-box">Join Discord</div>
              </div>
            </body></html>
            """,
            "https://www.galaxyreads.example/book/42/ch1",
            fallback_title="Chapter 1",
            options={"remove_author_notes": True},
        )
        assert "The thrusters ignited." in ch.content_html
        assert "Author note to strip" not in ch.content_html
        assert "Join Discord" not in ch.content_html

        # Delete custom parser
        r_del = client.delete(f"/api/custom-parsers/{saved['id']}")
        assert r_del.status_code == 200
        assert client.get("/api/custom-parsers").json() == []


def test_sync_retry_and_stuck_chapter_diagnostic_log(tmp_path: Path, monkeypatch):
    import asyncio
    import app.config as cfg
    import app.database as db
    import app.main as main_mod
    import app.sync_engine as sync_engine

    db_file = tmp_path / "retry_test.db"
    out_dir = tmp_path / "out"
    logs_dir = tmp_path / "error_logs"
    out_dir.mkdir()
    logs_dir.mkdir()

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg, "DB_PATH", db_file)
    monkeypatch.setattr(cfg, "ERROR_LOGS_DIR", logs_dir)
    monkeypatch.setattr(db, "DB_PATH", db_file)
    monkeypatch.setattr(main_mod, "ERROR_LOGS_DIR", logs_dir)

    init_db(db_file)
    update_settings(
        {
            "output_dir": str(out_dir),
            "retry_on_error": "true",
            "retry_delay_minutes": "5",
            "retry_max_attempts": "2",
            "flaresolverr_url": "",
        },
        db_file,
    )

    with db_session(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        )
        book_id = cur.lastrowid

    # Fake fetch_html: TOC succeeds, but chapter 1 returns broken HTML missing div.chapter-inner
    async def fake_fetch_html(_client, url: str):
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        return 200, "<html><body><div class='broken-layout'>Unexpected site change!</div></body></html>"

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch_html)

    # 1. First failure -> schedules retry 1/2 instead of dumping final log
    async def _run_first():
        res = await sync_engine.sync_book(book_id, db_path=db_file, retry_attempt=0, error_logs_dir=logs_dir)
        retry_info = sync_engine.sync_progress.get_retry(book_id)
        sync_engine.sync_progress.cancel_retry(book_id)
        return res, retry_info

    res1, retry_info = asyncio.run(_run_first())
    assert res1["status"] == "error"
    assert res1["retry_scheduled"] is True
    assert retry_info is not None
    assert retry_info["attempt"] == 1
    assert retry_info["max_attempts"] == 2
    assert res1["error_log_path"] == ""

    # 2. Final attempt exhausted (retry_attempt=2 == max_attempts) with zero progress -> dumps diagnostic log!
    res2 = asyncio.run(
        sync_engine.sync_book(book_id, db_path=db_file, retry_attempt=2, error_logs_dir=logs_dir)
    )
    assert res2["status"] == "error"
    assert res2["retry_scheduled"] is False
    assert res2["error_log_path"] != ""

    dumped_path = Path(res2["error_log_path"])
    assert dumped_path.is_file()
    log_text = dumped_path.read_text(encoding="utf-8")
    assert "NovelSync Diagnostic Troubleshooting Log" in log_text
    assert "Chapter 1: The Wish" in log_text
    assert "Unexpected site change!" in log_text

    # 3. Verify downloadable via REST API
    with TestClient(main_mod.app) as client:
        r_book = client.get(f"/api/books/{book_id}")
        assert r_book.status_code == 200
        assert r_book.json()["has_error_log"] is True

        r_dl = client.get(f"/api/books/{book_id}/error-log")
        assert r_dl.status_code == 200
        assert "Chapter 1: The Wish" in r_dl.text

        r_list = client.get("/api/error-logs")
        assert r_list.status_code == 200
        assert any(f["filename"] == dumped_path.name for f in r_list.json())

        r_by_name = client.get(f"/api/error-logs/{dumped_path.name}")
        assert r_by_name.status_code == 200
        assert "Unexpected site change!" in r_by_name.text

        # Path traversal guard
        assert client.get("/api/error-logs/..%2Fsecret.log").status_code in (400, 404)




def test_auto_ignore_rules_and_apply_on_demand(tmp_path):
    from app.parsers.base import ChapterRef
    from app.sync_engine import (
        apply_auto_ignore_to_book,
        compile_auto_ignore_patterns,
        merge_remote_chapters,
    )

    db_file = tmp_path / "auto_ignore.db"
    init_db(db_file)

    with db_session(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Test Novel', 'Author', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        )
        book_id = cur.lastrowid

    refs = [
        ChapterRef(remote_id="1", title="Chapter 1: Beginning", source_url="https://example.com/c1"),
        ChapterRef(remote_id="2", title="Hiatus Announcement — See you next month!", source_url="https://example.com/c2"),
        ChapterRef(remote_id="3", title="Chapter 2: The Journey", source_url="https://example.com/c3"),
        ChapterRef(remote_id="4", title="Patreon Launch & Cover Reveal", source_url="https://example.com/c4"),
    ]
    compiled = compile_auto_ignore_patterns("\\bannouncement\\b\n\\bpatreon\\b")
    stats = merge_remote_chapters(book_id, refs, db_path=db_file, auto_ignore_patterns=compiled)
    assert stats["added"] == 4
    assert stats["auto_ignored"] == 2

    # Add a new non-story chapter without auto-ignore, then run apply_auto_ignore_to_book
    refs2 = refs + [
        ChapterRef(remote_id="5", title="Author's Note: Schedule Update", source_url="https://example.com/c5"),
    ]
    merge_remote_chapters(book_id, refs2, db_path=db_file, auto_ignore_patterns=None)
    newly_ignored = apply_auto_ignore_to_book(book_id, db_path=db_file)
    assert newly_ignored == 1

    with db_session(db_file) as conn:
        rows = conn.execute("SELECT title, ignored FROM chapters WHERE book_id = ? ORDER BY chapter_order", (book_id,)).fetchall()
        assert [r["ignored"] for r in rows] == [0, 1, 0, 1, 1]


def test_chapter_range_and_volume_splitting(tmp_path):
    from app.epub_builder import build_epubs

    book = {
        "id": 99,
        "title": "Mega Epic",
        "author": "Prolific Author",
        "source_url": "https://example.com/mega",
        "description": "Long novel.",
        "tags": "Fantasy",
        "cover_path": "",
    }
    chapters = [
        {"title": f"Chapter {i}", "content_html": f"<p>Body of chapter {i}.</p>"}
        for i in range(1, 6)
    ]
    paths = build_epubs(
        book,
        chapters,
        output_dir=str(tmp_path),
        layout="flat",
        epub_options={"split_every_n_chapters": 2},
    )
    assert len(paths) == 3
    assert paths[0].name == "Mega Epic - Chapters 1 - 2.epub"
    assert paths[1].name == "Mega Epic - Chapters 3 - 4.epub"
    assert paths[2].name == "Mega Epic - Chapters 5 - 5.epub"
    for p in paths:
        assert p.is_file() and p.stat().st_size > 100


def test_per_book_sync_time_cover_upload_and_backup_roundtrip(tmp_path, monkeypatch):
    import io
    from fastapi.testclient import TestClient
    from PIL import Image
    import app.database as db_mod
    import app.main as main_mod
    import app.scheduler as sched_mod

    db_file = tmp_path / "qol.db"
    covers_dir = tmp_path / "covers"
    init_db(db_file)
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(main_mod, "DB_PATH", db_file)
    monkeypatch.setattr(main_mod, "COVERS_DIR", covers_dir)
    monkeypatch.setattr(main_mod, "DATA_DIR", tmp_path)

    with db_session(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Original Title', 'Original Author', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        )
        book_id = cur.lastrowid

    with TestClient(main_mod.app) as client:
        # 1. Set manual sync_time & edit title -> auto-locks metadata & schedules per-book job
        r = client.patch(
            f"/api/books/{book_id}",
            json={"title": "Clean Title", "sync_time": "14:30", "completed": False},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["title"] == "Clean Title"
        assert body["sync_time"] == "14:30"
        assert body["metadata_locked"] == 1
        assert body["next_sync_at"] is not None
        assert book_id in sched_mod.sync_scheduler.list_book_schedules()

        # Invalid sync_time rejected
        assert client.patch(f"/api/books/{book_id}", json={"sync_time": "99:99"}).status_code == 400

        # 2. Upload custom cover
        buf = io.BytesIO()
        Image.new("RGB", (60, 90), color=(99, 102, 241)).save(buf, format="PNG")
        buf.seek(0)
        r_cov = client.post(
            f"/api/books/{book_id}/cover",
            files={"file": ("cover.png", buf.read(), "image/png")},
        )
        assert r_cov.status_code == 200
        assert r_cov.json()["has_cover"] is True

        # 3. Export JSON backup & SQLite DB backup
        r_exp = client.get("/api/backup/export")
        assert r_exp.status_code == 200
        bundle = r_exp.json()
        assert bundle["format"] == "novelsync-backup-v1"
        assert len(bundle["books"]) == 1
        assert bundle["books"][0]["sync_time"] == "14:30"

        r_db = client.get("/api/backup/database")
        assert r_db.status_code == 200
        assert r_db.content[:15] == b"SQLite format 3"

        # 4. Delete book and re-import from backup bundle
        assert client.delete(f"/api/books/{book_id}").status_code == 200
        assert len(client.get("/api/books").json()) == 0

        r_imp = client.post(
            "/api/backup/import",
            json={"payload": bundle, "import_books": True, "import_parsers": True, "import_settings": False},
        )
        assert r_imp.status_code == 200
        assert r_imp.json()["books_imported"] == 1
        restored = client.get("/api/books").json()[0]
        assert restored["title"] == "Clean Title"
        assert restored["sync_time"] == "14:30"


def test_cancel_sync_and_refetch_chapters(tmp_path, monkeypatch):
    import asyncio
    import app.sync_engine as sync_engine

    db_file = tmp_path / "cancel_refetch.db"
    out_dir = tmp_path / "out"
    init_db(db_file)
    update_settings({"output_dir": str(out_dir), "request_delay_ms": "10"}, db_path=db_file)

    with db_session(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        )
        book_id = cur.lastrowid

    fetch_count = {"n": 0}

    async def fake_fetch_html(_client, url: str):
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        fetch_count["n"] += 1
        # Request cancel right after fetching the first chapter
        if fetch_count["n"] == 1:
            sync_engine.sync_progress.request_cancel(book_id)
        return 200, SAMPLE_CHAPTER_HTML

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch_html)
    res = asyncio.run(sync_engine.sync_book(book_id, db_path=db_file, schedule_retries=False))
    assert res["status"] == "cancelled"
    assert res["downloaded"] == 1

    # Verify raw_html was stored for the downloaded chapter, then refetch it with updated text
    with db_session(db_file) as conn:
        ch = conn.execute("SELECT * FROM chapters WHERE book_id = ? AND downloaded = 1", (book_id,)).fetchone()
        assert ch is not None
        assert ch["raw_html"] != ""
        ch_id = ch["id"]

    async def fake_refetch_html(_client, _url: str):
        return 200, SAMPLE_CHAPTER_HTML.replace("Alden looked up at the twilight sky", "Alden revised the twilight sky")

    monkeypatch.setattr(sync_engine, "fetch_html", fake_refetch_html)
    ref_res = asyncio.run(sync_engine.refetch_chapters(book_id, [ch_id], db_path=db_file))
    assert ref_res["refetched"] == 1
    with db_session(db_file) as conn:
        ch2 = conn.execute("SELECT content_html, raw_html FROM chapters WHERE id = ?", (ch_id,)).fetchone()
        assert "Alden revised the twilight sky" in ch2["content_html"]
        assert "Alden revised the twilight sky" in ch2["raw_html"]


def test_webhook_notifier_dispatch(monkeypatch):
    import asyncio
    import app.notifier as notifier_mod

    sent = []

    def respond(request):
        sent.append((str(request.url), request.content.decode("utf-8", errors="ignore")))
        return httpx.Response(204)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", partial(real, transport=httpx.MockTransport(respond)))

    ok, detail = asyncio.run(
        notifier_mod.send_test_notification(
            {"notify_type": "discord", "notify_url": "https://discord.com/api/webhooks/123/abc"}
        )
    )
    assert ok is True
    assert "discord" in detail
    assert len(sent) == 1
    assert "NovelSync Test Notification" in sent[0][1]


def test_global_sync_queue_runs_books_strictly_sequentially(tmp_path, monkeypatch):
    import asyncio
    import app.sync_engine as sync_engine

    db_file = tmp_path / "serial.db"
    out_dir = tmp_path / "out"
    init_db(db_file)
    update_settings({"output_dir": str(out_dir), "request_delay_ms": "10"}, db_path=db_file)

    with db_session(db_file) as conn:
        b1 = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Book One', 'Author A', '2026-01-01T00:00:00Z')
            """,
            ("https://www.royalroad.com/fiction/10001/book-one",),
        ).lastrowid
        b2 = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Book Two', 'Author B', '2026-01-01T00:00:00Z')
            """,
            ("https://www.royalroad.com/fiction/10002/book-two",),
        ).lastrowid

    active = {"count": 0, "max_concurrent": 0}

    async def fake_fetch_html(_client, url: str):
        active["count"] += 1
        active["max_concurrent"] = max(active["max_concurrent"], active["count"])
        await asyncio.sleep(0.03)
        active["count"] -= 1
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        return 200, SAMPLE_CHAPTER_HTML

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch_html)

    async def _run_both():
        return await asyncio.gather(
            sync_engine.sync_book(b1, db_path=db_file, schedule_retries=False),
            sync_engine.sync_book(b2, db_path=db_file, schedule_retries=False),
        )

    res1, res2 = asyncio.run(_run_both())
    assert res1["status"] == "ok"
    assert res2["status"] == "ok"
    assert active["max_concurrent"] == 1


def test_royalroad_builtin_volumes_and_split_by_book_epubs(tmp_path):
    from app.epub_builder import build_epubs

    rr_volumes_html = """
    <html>
    <head>
      <meta property="og:title" content="Arcane Saga | Royal Road" />
      <meta property="books:author" content="Test Author" />
    </head>
    <body>
      <div class="fic-header"><h1>Arcane Saga</h1></div>
      <script>
        window.volumes = [
          {"id": 10, "title": "Book 1: The Spark", "order": 0},
          {"id": 20, "title": "Book 2: The Flame", "order": 1}
        ];
        window.chapters = [
          {"id": 1, "volumeId": 10, "title": "Chapter 1", "slug": "ch-1", "url": "/fiction/999/arcane-saga/chapter/1/ch-1"},
          {"id": 2, "volumeId": 10, "title": "Chapter 2", "slug": "ch-2", "url": "/fiction/999/arcane-saga/chapter/2/ch-2"},
          {"id": 3, "volumeId": 20, "title": "Chapter 3", "slug": "ch-3", "url": "/fiction/999/arcane-saga/chapter/3/ch-3"},
          {"id": 4, "volumeId": 20, "title": "Chapter 4", "slug": "ch-4", "url": "/fiction/999/arcane-saga/chapter/4/ch-4"}
        ];
      </script>
    </body>
    </html>
    """
    parser = RoyalRoadParser()
    meta = parser.parse_book_page(rr_volumes_html, "https://www.royalroad.com/fiction/999/arcane-saga")
    assert [c.volume_title for c in meta.chapters] == [
        "Book 1: The Spark",
        "Book 1: The Spark",
        "Book 2: The Flame",
        "Book 2: The Flame",
    ]

    book = {
        "id": 42,
        "title": "Arcane Saga",
        "author": "Test Author",
        "source_url": "https://www.royalroad.com/fiction/999/arcane-saga",
        "description": "Epic.",
        "tags": "Fantasy",
        "cover_path": "",
    }
    ch_dicts = [
        {"title": c.title, "volume_title": c.volume_title, "content_html": f"<p>Text of {c.title}</p>"}
        for c in meta.chapters
    ]
    paths = build_epubs(
        book,
        ch_dicts,
        output_dir=str(tmp_path),
        layout="flat",
        epub_options={"split_by_book": True},
    )
    assert len(paths) == 2
    assert paths[0].name == "Arcane Saga - Book 1 The Spark - Chapters 1 - 2.epub"
    assert paths[1].name == "Arcane Saga - Book 2 The Flame - Chapters 3 - 4.epub"
    assert all(p.is_file() and p.stat().st_size > 100 for p in paths)


def test_title_based_book_detection_and_stub_intro_ignore(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.database as db_mod
    import app.main as main_mod
    from app.book_structure import detect_stub_intro_chapters, infer_volumes_from_titles

    # 1. Title-based carry-forward book detection
    inferred = infer_volumes_from_titles([
        "Book 1: Prologue",
        "Chapter 1: Awakening",
        "Chapter 2: Training",
        "Book 2: Rising Storm",
        "Chapter 55: Departure",
    ])
    assert inferred == ["Book 1", "Book 1", "Book 1", "Book 2", "Book 2"]

    # 2. Stubbed intro detection via numbering gap (Ch 1-4 -> Ch 62)
    gap_chapters = [
        {"id": 1, "title": "Chapter 1: Intro", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 2, "title": "Chapter 2: Sample", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 3, "title": "Chapter 3: Preview", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 4, "title": "Chapter 62: Book 2 Begins", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 5, "title": "Chapter 63: Next", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
    ]
    det = detect_stub_intro_chapters({"title": "Stubbed Story", "tags": "", "description": ""}, gap_chapters)
    assert det["chapter_ids"] == [1, 2, 3]
    assert "3 to 62" in det["reason"]

    # 3. Locally archived chapters (downloaded=1, removed_upstream=1) must NEVER be flagged as stub intros
    gap_chapters[0]["downloaded"] = 1
    gap_chapters[0]["removed_upstream"] = 1
    det2 = detect_stub_intro_chapters({"title": "Stubbed Story", "tags": "", "description": ""}, gap_chapters)
    assert det2["chapter_ids"] == [2, 3]

    # 4. End-to-end API: enabling ignore_stub_intro_chapters in per-book settings ignores detected intros
    db_file = tmp_path / "stub_intros.db"
    init_db(db_file)
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)

    with db_session(db_file) as conn:
        bid = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES ('https://www.royalroad.com/fiction/555/stub-test', 'RoyalRoad', 'Stub Test', 'Author', '2026-01-01T00:00:00Z')
            """
        ).lastrowid
        for order, title in enumerate(
            [
                "Prologue",
                "Chapter 1: First",
                "Book 1 Stubbed — Now on Kindle Unlimited!",
                "Chapter 55: Book 2 Start",
                "Chapter 56: Continuing",
            ],
            start=1,
        ):
            conn.execute(
                """
                INSERT INTO chapters (book_id, source_url, title, chapter_order, created_at)
                VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')
                """,
                (bid, f"https://www.royalroad.com/fiction/555/stub-test/chapter/{order}", title, order),
            )

    with TestClient(main_mod.app) as client:
        b = client.get(f"/api/books/{bid}").json()
        assert b["stub_intro_count"] == 3
        assert b["stub_intro_unignored_count"] == 3

        # Toggle per-book setting on -> immediately ignores those 3 stub intro chapters
        r = client.patch(
            f"/api/books/{bid}",
            json={"book_settings": {"ignore_stub_intro_chapters": "true"}},
        )
        assert r.status_code == 200
        assert r.json()["stub_intro_unignored_count"] == 0
        assert r.json()["ignored_chapters"] == 3


def test_stub_intro_no_false_positives_on_live_books():
    from app.book_structure import detect_stub_intro_chapters

    # 1. Non-stubbed book with a misleading number in a chapter title ("100 Years Later")
    non_stubbed_chapters = [
        {"id": 1, "title": "Chapter 1: Start", "volume_title": "", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 2, "title": "Chapter 2: Journey", "volume_title": "", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 3, "title": "100 Years Later", "volume_title": "", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 4, "title": "Chapter 3: Return", "volume_title": "", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
        {"id": 5, "title": "Chapter 4: Home", "volume_title": "", "downloaded": 0, "ignored": 0, "removed_upstream": 0},
    ]
    res_clean = detect_stub_intro_chapters({"title": "Normal Novel", "tags": "", "description": ""}, non_stubbed_chapters)
    assert res_clean["chapter_ids"] == []

    # 2. Bog Standard Isekai-style multi-book stub:
    # Book 1 has 4 stub preview chapters; Book 5 is a full live book (20 chapters) that ALSO
    # contains a mid-book "Book 4 Stubbed" announcement. Only Book 1's 4 chapters should be flagged!
    bsi_chapters = [
        {"id": i, "title": f"Chapter {i}", "volume_title": "Book 1: Scarred", "downloaded": 0, "ignored": 0, "removed_upstream": 0}
        for i in range(1, 5)
    ]
    for j in range(1, 21):
        title = "Book 4 Stubbed — Now on Amazon!" if j == 4 else f"Chapter {j}"
        bsi_chapters.append(
            {"id": 100 + j, "title": title, "volume_title": "Book 5: Current", "downloaded": 0, "ignored": 0, "removed_upstream": 0}
        )
    res_bsi = detect_stub_intro_chapters(
        {"title": "Bog Standard Isekai", "tags": "Stub, LitRPG", "description": "Books 1-4 on Kindle Unlimited."},
        bsi_chapters,
    )
    assert res_bsi["chapter_ids"] == [1, 2, 3, 4]

    # 3. Non-stubbed multi-book series where Book 1 is full (20 chapters) -> 0 flagged
    full_series = [
        {"id": i, "title": f"Chapter {i}", "volume_title": "Book 1", "downloaded": 0, "ignored": 0, "removed_upstream": 0}
        for i in range(1, 21)
    ] + [
        {"id": 100 + i, "title": f"Chapter {20 + i}", "volume_title": "Book 2", "downloaded": 0, "ignored": 0, "removed_upstream": 0}
        for i in range(1, 21)
    ]
    res_full = detect_stub_intro_chapters(
        {"title": "Full Unstubbed Series", "tags": "LitRPG", "description": ""},
        full_series,
    )
    assert res_full["chapter_ids"] == []


def test_immutable_volumes_combinable_split_and_hold_epub_updates(tmp_path, monkeypatch):
    import asyncio
    import os
    import time
    from app.epub_builder import build_epubs
    import app.sync_engine as sync_engine

    out_dir = tmp_path / "out"
    hash_dir = tmp_path / "hashes"
    book = {
        "id": 77,
        "title": "Steady Progress",
        "author": "Author",
        "source_url": "https://www.royalroad.com/fiction/777/steady-progress",
        "description": "Desc",
        "tags": "Fantasy",
        "cover_path": "",
    }
    # Book 1 has 3 chapters, Book 2 has 1 chapter; split_by_book=True + split_every_n_chapters=2
    # -> Book 1 - Part 01 (2 ch), Book 1 - Part 02 (1 ch), Book 2 (1 ch)
    chapters = [
        {"title": "Ch 1", "volume_title": "Book 1", "content_html": "<p>One</p>"},
        {"title": "Ch 2", "volume_title": "Book 1", "content_html": "<p>Two</p>"},
        {"title": "Ch 3", "volume_title": "Book 1", "content_html": "<p>Three</p>"},
        {"title": "Ch 4", "volume_title": "Book 2", "content_html": "<p>Four</p>"},
    ]
    paths1 = build_epubs(
        book,
        chapters,
        output_dir=str(out_dir),
        layout="flat",
        epub_options={"split_by_book": True, "split_every_n_chapters": 2},
        hash_dir=hash_dir,
    )
    assert [p.name for p in paths1] == [
        "Steady Progress - Book 1 - Chapters 1 - 2.epub",
        "Steady Progress - Book 1 - Chapters 3 - 3.epub",
        "Steady Progress - Book 2 - Chapters 4 - 4.epub",
    ]

    # Verify Series metadata (both Calibre/EPUB2 and EPUB3 belongs-to-collection) in content.opf
    with zipfile.ZipFile(paths1[0], "r") as zf:
        opf0 = zf.read("EPUB/content.opf").decode("utf-8")
        assert 'name="calibre:series" content="Steady Progress"' in opf0
        assert 'name="calibre:series_index" content="1.1"' in opf0
        assert 'property="belongs-to-collection"' in opf0
        assert ">1.1<" in opf0
    with zipfile.ZipFile(paths1[1], "r") as zf:
        opf1 = zf.read("EPUB/content.opf").decode("utf-8")
        assert 'name="calibre:series_index" content="1.2"' in opf1
    with zipfile.ZipFile(paths1[2], "r") as zf:
        opf2 = zf.read("EPUB/content.opf").decode("utf-8")
        assert 'name="calibre:series_index" content="2"' in opf2

    # Set an older mtime on Book 1 Part 01 so we can prove it is NOT rewritten when Book 2 grows
    old_mtime = time.time() - 3600
    os.utime(paths1[0], (old_mtime, old_mtime))
    mtime_before = paths1[0].stat().st_mtime_ns

    # Add a new chapter to Book 2 and rebuild (force_rewrite=False)
    chapters.append({"title": "Ch 5", "volume_title": "Book 2", "content_html": "<p>Five</p>"})
    paths2 = build_epubs(
        book,
        chapters,
        output_dir=str(out_dir),
        layout="flat",
        epub_options={"split_by_book": True, "split_every_n_chapters": 2},
        hash_dir=hash_dir,
        force_rewrite=False,
    )
    assert paths2[0].stat().st_mtime_ns == mtime_before  # Book 1 Chapters 1 - 2 untouched!
    assert paths2[2].name == "Steady Progress - Book 2 - Chapters 4 - 5.epub"
    assert paths2[2].is_file()
    assert paths1[2].exists()  # Old split is NOT auto-deleted; flagged for Clean Library instead!

    # Test hold_epub_updates: sync downloads chapters into SQLite without writing EPUB
    db_file = tmp_path / "hold.db"
    hold_out = tmp_path / "hold_out"
    init_db(db_file)
    update_settings({"output_dir": str(hold_out), "request_delay_ms": "10"}, db_path=db_file)

    with db_session(db_file) as conn:
        bid = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, settings_json, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', '{"hold_epub_updates": "true"}', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        ).lastrowid

    async def fake_fetch(_client, url: str):
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        return 200, SAMPLE_CHAPTER_HTML

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch)
    res = asyncio.run(sync_engine.sync_book(bid, db_path=db_file, schedule_retries=False))
    assert res["status"] == "ok"
    assert res["downloaded"] > 0
    assert res["epub_built"] is False
    assert not list(hold_out.glob("*.epub")) if hold_out.exists() else True

    # Manual rebuild still builds the EPUB on demand
    built = sync_engine.rebuild_book_epub(bid, db_path=db_file, force_rewrite=True)
    assert built is not None and built.is_file()


def test_pause_and_resume_manual_sync_without_affecting_scheduled(tmp_path, monkeypatch):
    import asyncio
    import app.sync_engine as sync_engine

    db_file = tmp_path / "pause_test.db"
    out_dir = tmp_path / "out"
    init_db(db_file)
    update_settings({"output_dir": str(out_dir), "request_delay_ms": "10"}, db_path=db_file)

    with db_session(db_file) as conn:
        bid = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        ).lastrowid

    seen_paused = {"yes": False}
    ch_fetches = {"n": 0}

    async def fake_fetch(_client, url: str):
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        ch_fetches["n"] += 1
        if ch_fetches["n"] == 1:
            sync_engine.sync_progress.pause_book(bid)
        return 200, SAMPLE_CHAPTER_HTML

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch)

    async def run_scenario():
        task = asyncio.create_task(
            sync_engine.sync_book(bid, db_path=db_file, schedule_retries=False, is_manual=True)
        )
        # Wait until it enters paused phase
        for _ in range(40):
            prog = sync_engine.sync_progress.get(bid)
            if prog and prog.get("phase") == "paused":
                seen_paused["yes"] = True
                break
            await asyncio.sleep(0.05)
        sync_engine.sync_progress.resume_book(bid)
        return await task

    res = asyncio.run(run_scenario())
    assert seen_paused["yes"] is True
    assert res["status"] == "ok"
    assert res["downloaded"] >= 2

    # Scheduled sync (is_manual=False) should NOT pause even when manual_paused is True
    sync_engine.sync_progress.pause_manual_all()
    try:
        res_sched = asyncio.run(
            sync_engine.sync_book(bid, db_path=db_file, schedule_retries=False, is_manual=False)
        )
        assert res_sched["status"] == "ok"
    finally:
        sync_engine.sync_progress.resume_manual_all()


def test_clean_library_preview_and_confirmed_cleanup(tmp_path):
    from app.epub_builder import build_epubs, execute_library_cleanup, scan_library_cleanup

    out_dir = tmp_path / "out"
    hash_dir = tmp_path / "hashes"
    out_dir.mkdir()

    # Simulate a pre-existing single EPUB in the root output dir + an unrelated manual EPUB
    legacy_root_epub = out_dir / "Wanderer.epub"
    legacy_root_epub.write_bytes(b"old-epub-bytes")
    manual_epub = out_dir / "Some Unrelated Novel.epub"
    manual_epub.write_bytes(b"manual-epub")

    book = {
        "id": 505,
        "title": "Wanderer",
        "author": "Jane Doe",
        "source_url": "https://example.com/wanderer",
        "description": "Desc",
        "tags": "Fantasy",
        "cover_path": "",
        "epub_path": str(legacy_root_epub),
        "book_settings": {},
    }
    chapters = [
        {"title": f"Chapter {i}", "chapter_order": i, "content_html": f"<p>Ch {i}</p>"}
        for i in range(1, 5)
    ]

    # Rebuild into author_folder + split every 2 chapters -> nothing is auto-deleted
    paths = build_epubs(
        book,
        chapters,
        output_dir=str(out_dir),
        layout="author_folder",
        epub_options={"split_every_n_chapters": 2},
        hash_dir=hash_dir,
        force_rewrite=True,
    )
    assert legacy_root_epub.exists()
    assert [p.relative_to(out_dir).as_posix() for p in paths] == [
        "Jane Doe/Wanderer - Chapters 1 - 2.epub",
        "Jane Doe/Wanderer - Chapters 3 - 4.epub",
    ]

    # Also add an empty stale folder
    empty_dir = out_dir / "Old Empty Folder"
    empty_dir.mkdir()

    # Preview cleanup: legacy_root_epub (old_layout_epub, recommended), empty_dir (recommended),
    # manual_epub (orphaned_epub, NOT recommended by default)
    preview = scan_library_cleanup([book], output_dir=str(out_dir), hash_dir=hash_dir)
    by_path = {it["path"]: it for it in preview["items"]}
    assert "Wanderer.epub" in by_path
    assert by_path["Wanderer.epub"]["category"] == "old_layout_epub"
    assert by_path["Wanderer.epub"]["recommended"] is True
    assert "Wanderer" in by_path["Wanderer.epub"]["reason"]

    assert "Old Empty Folder" in by_path
    assert by_path["Old Empty Folder"]["category"] == "empty_dir"
    assert by_path["Old Empty Folder"]["recommended"] is True

    assert "Some Unrelated Novel.epub" in by_path
    assert by_path["Some Unrelated Novel.epub"]["category"] == "orphaned_epub"
    assert by_path["Some Unrelated Novel.epub"]["recommended"] is False

    # Execute only the recommended items (plus a traversal attempt that must be ignored)
    rec_paths = [it["path"] for it in preview["items"] if it["recommended"]]
    res = execute_library_cleanup(rec_paths + ["../outside.epub"], output_dir=str(out_dir))
    assert res["deleted_files"] == 1
    assert res["deleted_dirs"] == 1
    assert not legacy_root_epub.exists()
    assert not empty_dir.exists()
    assert manual_epub.exists()  # Unchecked manual EPUB untouched!
    assert all(p.is_file() for p in paths)  # Active split EPUBs untouched!


def test_recover_interrupted_syncs_on_startup(tmp_path, monkeypatch):
    import asyncio
    import app.sync_engine as sync_engine

    db_file = tmp_path / "recover.db"
    out_dir = tmp_path / "out"
    init_db(db_file)
    update_settings({"output_dir": str(out_dir), "request_delay_ms": "10"}, db_path=db_file)

    with db_session(db_file) as conn:
        bid = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, status, created_at)
            VALUES (?, 'RoyalRoad', 'Super Supportive', 'Sleyca', 'syncing', '2026-01-01T00:00:00Z')
            """,
            (SAMPLE_BOOK_URL,),
        ).lastrowid

    # Startup recovery resets stuck 'syncing' -> 'idle' immediately
    interrupted = sync_engine.find_and_reset_interrupted_syncs(db_path=db_file)
    assert [b["id"] for b in interrupted] == [bid]
    with db_session(db_file) as conn:
        assert conn.execute("SELECT status FROM books WHERE id = ?", (bid,)).fetchone()["status"] == "idle"

    async def fake_fetch(_client, url: str):
        if "/chapter/" not in url:
            return 200, SAMPLE_FICTION_HTML
        return 200, SAMPLE_CHAPTER_HTML

    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch)

    results = asyncio.run(
        sync_engine.resume_interrupted_syncs(interrupted, delay_seconds=0, db_path=db_file)
    )
    assert len(results) == 1
    assert results[0]["status"] == "ok"
    assert results[0]["downloaded"] >= 2
    with db_session(db_file) as conn:
        assert conn.execute("SELECT status FROM books WHERE id = ?", (bid,)).fetchone()["status"] == "idle"


def test_split_by_book_separates_untagged_trailing_chapters_from_finished_book(tmp_path):
    from app.epub_builder import build_epubs

    book = {
        "id": 95097,
        "title": "The Lone Wanderer",
        "author": "PathOfPen",
        "source_url": "https://www.royalroad.com/fiction/95097/the-lone-wanderer",
        "description": "World-hopping LitRPG",
        "tags": "LitRPG",
        "cover_path": "",
    }

    # Case 1: Book 7 tagged on RoyalRoad; trailing chapters untagged with '[START OF BOOK 8]' on ch 143
    chapters_with_marker = [
        {"title": "Chapter 829 - One of our gods", "chapter_order": 141, "volume_title": "Book 7", "content_html": "<p>829</p>"},
        {"title": "[END OF BOOK 7] Chapter 830 - Shaking the universe", "chapter_order": 142, "volume_title": "Book 7", "content_html": "<p>830</p>"},
        {"title": "[START OF BOOK 8] Chapter 831 - Recombination", "chapter_order": 143, "volume_title": "", "content_html": "<p>831</p>"},
        {"title": "Chapter 832 - A world reforged", "chapter_order": 144, "volume_title": "", "content_html": "<p>832</p>"},
    ]
    out1 = tmp_path / "case1"
    paths1 = build_epubs(
        book,
        chapters_with_marker,
        output_dir=str(out1),
        layout="flat",
        epub_options={"split_by_book": True},
        hash_dir=tmp_path / "h1",
    )
    assert [p.name for p in paths1] == [
        "The Lone Wanderer - Book 7 - Chapters 141 - 142.epub",
        "The Lone Wanderer - Book 8 - Chapters 143 - 144.epub",
    ]
    with zipfile.ZipFile(paths1[0], "r") as zf:
        assert 'name="calibre:series_index" content="7"' in zf.read("EPUB/content.opf").decode("utf-8")
    with zipfile.ZipFile(paths1[1], "r") as zf:
        assert 'name="calibre:series_index" content="8"' in zf.read("EPUB/content.opf").decode("utf-8")

    # Case 2: Book 7 tagged on RoyalRoad; trailing chapters untagged with NO book marker in titles -> 'Ongoing' with series #8
    chapters_no_marker = [
        {"title": "Chapter 829", "chapter_order": 141, "volume_title": "Book 7", "content_html": "<p>829</p>"},
        {"title": "Chapter 830", "chapter_order": 142, "volume_title": "Book 7", "content_html": "<p>830</p>"},
        {"title": "Chapter 831", "chapter_order": 143, "volume_title": "", "content_html": "<p>831</p>"},
        {"title": "Chapter 832", "chapter_order": 144, "volume_title": "", "content_html": "<p>832</p>"},
    ]
    out2 = tmp_path / "case2"
    paths2 = build_epubs(
        book,
        chapters_no_marker,
        output_dir=str(out2),
        layout="flat",
        epub_options={"split_by_book": True},
        hash_dir=tmp_path / "h2",
    )
    assert [p.name for p in paths2] == [
        "The Lone Wanderer - Book 7 - Chapters 141 - 142.epub",
        "The Lone Wanderer - Ongoing - Chapters 143 - 144.epub",
    ]
    with zipfile.ZipFile(paths2[1], "r") as zf:
        assert 'name="calibre:series_index" content="8"' in zf.read("EPUB/content.opf").decode("utf-8")


def test_implicit_book_one_before_book_two_in_titles_and_volumes(tmp_path):
    from app.book_structure import infer_volumes_from_titles, resolve_chapter_volumes
    from app.epub_builder import build_epubs

    # Case 1: Chapters 1-52 untagged, then Book 2 tagged in titles ("53 — Book 2, Chapter 1 — ...")
    titles = [f"Chapter {i} — Fire Resonance" for i in range(1, 52)] + [
        "Chapter 52 — Epilogue 4 — Akkau",
        "53 — Book 2, Chapter 1 — Sword and Sorcery, Pt 1",
        "54 — Book 2, Chapter 2 — Sword and Sorcery, Pt 2",
        "55 — Book 2, Chapter 3 — Sword and Sorcery, Pt 3",
    ]
    inferred = infer_volumes_from_titles(titles)
    assert inferred[:52] == ["Book 1"] * 52
    assert inferred[52:] == ["Book 2"] * 3

    book = {
        "id": 99,
        "title": "Fire Resonance",
        "author": "Author",
        "source_url": "https://www.royalroad.com/fiction/12345/fire-resonance",
    }
    chapters = [
        {"title": t, "chapter_order": idx + 1, "volume_title": "", "content_html": f"<p>{idx + 1}</p>"}
        for idx, t in enumerate(titles)
    ]
    paths = build_epubs(
        book,
        chapters,
        output_dir=str(tmp_path / "epubs"),
        layout="flat",
        epub_options={"split_by_book": True},
        hash_dir=tmp_path / "hashes",
    )
    assert [p.name for p in paths] == [
        "Fire Resonance - Book 1 - Chapters 1 - 52.epub",
        "Fire Resonance - Book 2 - Chapters 53 - 55.epub",
    ]
    with zipfile.ZipFile(paths[0], "r") as zf:
        assert 'name="calibre:series_index" content="1"' in zf.read("EPUB/content.opf").decode("utf-8")
    with zipfile.ZipFile(paths[1], "r") as zf:
        assert 'name="calibre:series_index" content="2"' in zf.read("EPUB/content.opf").decode("utf-8")

    # Case 2: Explicit site volume_title starts at Book 2 with untagged leading chapters
    explicit_chapters = [
        {"title": "Chapter 1", "volume_title": ""},
        {"title": "Chapter 2", "volume_title": ""},
        {"title": "Chapter 3", "volume_title": "Book 2"},
        {"title": "Chapter 4", "volume_title": "Book 2"},
    ]
    assert resolve_chapter_volumes(explicit_chapters) == ["Book 1", "Book 1", "Book 2", "Book 2"]

    # Case 3: Prologue before Book 1 stays in Book 1
    prologue_chapters = [
        {"title": "Prologue", "volume_title": ""},
        {"title": "Book 1, Chapter 1", "volume_title": ""},
        {"title": "Book 2, Chapter 1", "volume_title": ""},
    ]
    assert resolve_chapter_volumes(prologue_chapters) == ["Book 1", "Book 1", "Book 2"]

    # Case 4: Single stray mention of "Book 2" in a chapter title does NOT falsely split
    stray_titles = [
        "Chapter 1 — Beginning",
        "Chapter 2 — The Library",
        "Chapter 3 — Finding Book 2 in the Ruins",
        "Chapter 4 — Escape",
    ]
    assert infer_volumes_from_titles(stray_titles) == ["", "", "", ""]


def test_end_and_beginning_of_book_boundary_markers():
    from app.book_structure import infer_volumes_from_titles, resolve_chapter_volumes

    # Case 1: "End of Book 4" followed by "Beginning of Book 5" with untagged chapters before/after
    titles_pair = [
        "Chapter 180 — The Siege",
        "Chapter 181 — Victory",
        "Chapter 182 — End of Book 4",
        "Chapter 183 — Beginning of Book 5",
        "Chapter 184 — New Horizons",
    ]
    assert infer_volumes_from_titles(titles_pair) == [
        "Book 4",
        "Book 4",
        "Book 4",
        "Book 5",
        "Book 5",
    ]

    # Case 2: Only "End of Book 4" marker (no "Beginning of Book 5" on the next chapter)
    titles_end_only = [
        "Chapter 180 — The Siege",
        "Chapter 181 — End of Book 4",
        "Chapter 182 — A New Dawn",
        "Chapter 183 — Journey West",
    ]
    assert infer_volumes_from_titles(titles_end_only) == [
        "Book 4",
        "Book 4",
        "Book 5",
        "Book 5",
    ]

    # Case 3: Multiple end markers in sequence ("End of Book 3", ..., "End of Book 4", ...)
    titles_multi_end = [
        "Chapter 100 — Climax",
        "Chapter 101 — Book 3 Finale",
        "Chapter 102 — Quiet Days",
        "Chapter 103 — End of Book 4",
        "Chapter 104 — Into the Void",
    ]
    assert infer_volumes_from_titles(titles_multi_end) == [
        "Book 3",
        "Book 3",
        "Book 4",
        "Book 4",
        "Book 5",
    ]

    # Case 4: RoyalRoad explicit Book 7 ending with "[END OF BOOK 7]" -> untagged next chapters become Book 8
    rr_chapters = [
        {"title": "Chapter 829", "volume_title": "Book 7"},
        {"title": "[END OF BOOK 7] Chapter 830", "volume_title": "Book 7"},
        {"title": "Chapter 831", "volume_title": ""},
        {"title": "Chapter 832", "volume_title": ""},
    ]
    assert resolve_chapter_volumes(rr_chapters) == ["Book 7", "Book 7", "Book 8", "Book 8"]


def test_stub_preview_never_merged_into_next_book_and_rr_stub_badge():
    from app.book_structure import detect_stub_intro_chapters, resolve_chapter_volumes
    from app.parsers.royalroad import RoyalRoadParser

    # 1. RoyalRoad parser captures status badges (STUB, ONGOING, HIATUS, etc.) + genre tags in div.fiction-info
    rr_html = """
    <html><body>
      <div class="fic-header"><h1>Stubbed Epic</h1><h4><a href="/profile/1">Author</a></h4></div>
      <div class="fiction-info">
        <span class="label label-default label-sm bg-blue-hoki">ORIGINAL</span>
        <span class="label label-default label-sm bg-blue-hoki">ONGOING</span>
        <span class="label label-default label-sm bg-blue-hoki">STUB</span>
        <span class="tags">
          <a class="fiction-tag">Fantasy</a>
          <a class="fiction-tag">LitRPG</a>
          <a class="fiction-tag">Progression</a>
        </span>
      </div>
      <script>window.chapters = [{"id": 1, "title": "Chapter 1", "url": "/fiction/1/stubbed-epic/chapter/1/ch1"}];</script>
    </body></html>
    """
    meta = RoyalRoadParser().parse_book_page(rr_html, "https://www.royalroad.com/fiction/1/stubbed-epic")
    assert meta.tags == ["Ongoing", "Stub", "Fantasy", "LitRPG", "Progression"]

    # 2. Stubbed preview (Ch 1-4) -> jump to Ch 180..200 (ending with "End of Book 4") -> "Beginning of Book 5"
    chapters = (
        [{"id": i, "title": f"Chapter {i}", "volume_title": "", "downloaded": 0, "removed_upstream": 0} for i in range(1, 5)]
        + [{"id": 100 + i, "title": f"Chapter {180 + i}", "volume_title": "", "downloaded": 0, "removed_upstream": 0} for i in range(20)]
        + [{"id": 200, "title": "Chapter 200 — End of Book 4", "volume_title": "", "downloaded": 0, "removed_upstream": 0}]
        + [{"id": 201, "title": "Chapter 201 — Beginning of Book 5", "volume_title": "", "downloaded": 0, "removed_upstream": 0}]
        + [{"id": 202 + i, "title": f"Chapter {202 + i}", "volume_title": "", "downloaded": 0, "removed_upstream": 0} for i in range(5)]
    )
    resolved = resolve_chapter_volumes(chapters)
    assert resolved[:4] == ["Stub Preview"] * 4
    assert resolved[4:25] == ["Book 4"] * 21
    assert resolved[25:] == ["Book 5"] * 6

    stub_res = detect_stub_intro_chapters({"title": "Stubbed Epic", "tags": "Stub, Fantasy", "description": ""}, chapters)
    assert stub_res["chapter_ids"] == [1, 2, 3, 4]

    # 3. Stub-tagged book with untagged preview Ch 1-3 followed by "Book 2, Chapter 1..20"
    chapters_b2 = (
        [{"id": i, "title": f"Chapter {i}", "volume_title": "", "downloaded": 0, "removed_upstream": 0} for i in range(1, 4)]
        + [{"id": 10 + i, "title": f"Book 2, Chapter {i}", "volume_title": "", "downloaded": 0, "removed_upstream": 0} for i in range(1, 21)]
    )
    stub_b2 = detect_stub_intro_chapters({"title": "Stubbed Epic", "tags": "Stub, Fantasy", "description": ""}, chapters_b2)
    assert stub_b2["chapter_ids"] == [1, 2, 3]


def test_series_index_matches_book_number_across_title_formats(tmp_path):
    from app.epub_builder import _resolve_series_index, build_epubs

    assert _resolve_series_index("Book #4 - Chapters 101 - 150", 1) == "4"
    assert _resolve_series_index("Book Four: Awakening - Chapters 101 - 150", 1) == "4"
    assert _resolve_series_index("Arc 4: The Storm - Chapters 101 - 150", 1) == "4"
    assert _resolve_series_index("Part 5 - Chapters 151 - 200", 2) == "5"
    assert _resolve_series_index("4: The Reckoning - Chapters 101 - 150", 1) == "4"
    assert _resolve_series_index("VI - Final Horizon - Chapters 201 - 250", 3) == "6"
    assert _resolve_series_index("Book 14 - Chapters 401 - 450", 1) == "14"
    assert _resolve_series_index("He Who Fights With Monsters 11 - Chapters 801 - 850", 1) == "11"
    assert _resolve_series_index("Book 4 - Part 2 - Chapters 121 - 140", 1) == "4.2"
    assert _resolve_series_index("Chapters 1 - 50", 1) == "1"

    # Full EPUB build with RoyalRoad volumes named "Arc 4", "Arc 5", "Arc 6" (Books 1-3 stubbed)
    book = {
        "id": 77,
        "title": "Stubbed Series",
        "author": "Author",
        "source_url": "https://www.royalroad.com/fiction/77777/stubbed-series",
    }
    chapters = [
        {"title": "Ch 101", "chapter_order": 101, "volume_title": "Arc 4: Dawn", "content_html": "<p>a</p>"},
        {"title": "Ch 151", "chapter_order": 151, "volume_title": "Arc 5: Dusk", "content_html": "<p>b</p>"},
        {"title": "Ch 201", "chapter_order": 201, "volume_title": "Arc 6: Night", "content_html": "<p>c</p>"},
        {"title": "Ch 251", "chapter_order": 251, "volume_title": "", "content_html": "<p>d</p>"},
    ]
    paths = build_epubs(
        book,
        chapters,
        output_dir=str(tmp_path / "out"),
        layout="flat",
        epub_options={"split_by_book": True},
        hash_dir=tmp_path / "hashes",
    )
    assert len(paths) == 4
    expected_indices = ["4", "5", "6", "7"]
    for p, expected_idx in zip(paths, expected_indices):
        with zipfile.ZipFile(p, "r") as zf:
            opf = zf.read("EPUB/content.opf").decode("utf-8")
            assert f'name="calibre:series_index" content="{expected_idx}"' in opf
            assert f'property="group-position">{expected_idx}<' in opf


def test_paginated_toc_fetcher_applies_request_delay(monkeypatch):
    import asyncio
    import app.sync_engine as sync_engine
    from app.parsers.scribblehub import ScribbleHubParser

    sleeps = []
    fetched = []

    async def fake_sleep(sec):
        sleeps.append(sec)

    async def fake_fetch_html(_client, url):
        fetched.append(url)
        if "toc=2" in url:
            return 200, '<a class="toc_a" href="/read/1-test/chapter/101/">Ch 1</a>'
        return 404, ""

    monkeypatch.setattr(sync_engine.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(sync_engine, "fetch_html", fake_fetch_html)

    page1_html = """
    <html><body>
      <div class="fic_title">Test SH</div>
      <span class="cnt_toc">2</span>
      <a class="toc_a" href="/read/1-test/chapter/102/">Ch 2</a>
    </body></html>
    """
    paced = sync_engine._make_paced_toc_fetcher(None, 1200)
    chapters = asyncio.run(
        ScribbleHubParser().fetch_additional_chapters(
            page1_html, "https://www.scribblehub.com/series/1/test/", paced
        )
    )
    assert len(chapters) == 2
    assert fetched == ["https://www.scribblehub.com/series/1/test/?toc=2"]
    assert sleeps == [1.2]


def test_scribblehub_extracts_chapter_published_dates():
    from datetime import datetime, timezone
    from app.parsers.scribblehub import ScribbleHubParser, _parse_sh_date

    sh_html = """
    <html><body>
      <div class="fic_title">A Soldier's Life</div>
      <span class="auth_name_fic">Always RollsAOne</span>
      <ol class="toc_ol">
        <li class="toc_w" order="3">
          <a class="toc_a" href="https://www.scribblehub.com/read/627628-a-soldiers-life/chapter/300/">Chapter 3</a>
          <span class="fic_date_pub" title="Dec 21, 2026 04:15 PM">2 hours ago</span>
        </li>
        <li class="toc_w" order="2">
          <a class="toc_a" href="https://www.scribblehub.com/read/627628-a-soldiers-life/chapter/200/">Chapter 2</a>
          <span class="fic_date_pub">Dec 18, 2026</span>
        </li>
        <li class="toc_w" order="1">
          <a class="toc_a" href="https://www.scribblehub.com/read/627628-a-soldiers-life/chapter/100/">Chapter 1</a>
          <span class="fic_date_pub">3 days ago</span>
        </li>
      </ol>
    </body></html>
    """
    meta = ScribbleHubParser().parse_book_page(
        sh_html, "https://www.scribblehub.com/series/627628/a-soldiers-life/"
    )
    # Reversed into reading order (Ch 1, Ch 2, Ch 3)
    assert [c.title for c in meta.chapters] == ["Chapter 1", "Chapter 2", "Chapter 3"]
    assert meta.chapters[2].published_at == "2026-12-21T16:15:00Z"
    assert meta.chapters[1].published_at == "2026-12-18T00:00:00Z"
    assert meta.chapters[0].published_at.endswith("Z")

    ref_now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    assert _parse_sh_date("3 days ago", now=ref_now) == "2026-12-19T12:00:00Z"
    assert _parse_sh_date("2 hours ago", now=ref_now) == "2026-12-22T10:00:00Z"
    assert _parse_sh_date("Yesterday", now=ref_now) == "2026-12-21T12:00:00Z"


def test_import_old_epub_preview_and_commit_restores_stubbed_chapters(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.config as cfg
    import app.database as db
    import app.epub_importer as importer
    import app.main as main_mod
    from app.epub_builder import build_epub

    db_file = tmp_path / "import_epub.db"
    out_dir = tmp_path / "out"
    stage_dir = tmp_path / "tmp_imports"
    monkeypatch.setattr(cfg, "DB_PATH", db_file)
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", db_file)
    monkeypatch.setattr(importer, "STAGED_IMPORTS_DIR", stage_dir)

    init_db(db_file)
    update_settings({"output_dir": str(out_dir)}, db_path=db_file)

    # Create a book that currently has:
    # - Chapter 1 (already downloaded)
    # - Chapter 5 (undownloaded)
    # - Chapter 6 (already downloaded)
    # Chapters 2, 3, 4 were stubbed and are missing from NovelSync.
    with db_session(db_file) as conn:
        book_id = conn.execute(
            """
            INSERT INTO books (source_url, site_name, title, author, created_at)
            VALUES ('https://www.royalroad.com/fiction/555/epic', 'RoyalRoad', 'Epic Tale', 'Author', '2026-01-01T00:00:00Z')
            """
        ).lastrowid
        conn.execute(
            """
            INSERT INTO chapters (book_id, source_url, title, chapter_order, content_html, word_count, downloaded, ignored, removed_upstream, created_at)
            VALUES (?, 'https://www.royalroad.com/ch/1', 'Chapter 1: Awakening', 1, '<p>Original Ch 1 content</p>', 4, 1, 0, 0, '2026-01-01T00:00:00Z')
            """,
            (book_id,),
        )
        conn.execute(
            """
            INSERT INTO chapters (book_id, source_url, title, chapter_order, content_html, word_count, downloaded, ignored, removed_upstream, created_at)
            VALUES (?, 'https://www.royalroad.com/ch/5', 'Chapter 5: The Return', 2, '', 0, 0, 0, 0, '2026-01-01T00:00:00Z')
            """,
            (book_id,),
        )
        conn.execute(
            """
            INSERT INTO chapters (book_id, source_url, title, chapter_order, content_html, word_count, downloaded, ignored, removed_upstream, created_at)
            VALUES (?, 'https://www.royalroad.com/ch/6', 'Chapter 6: Aftermath', 3, '<p>Live Ch 6 content</p>', 4, 1, 0, 0, '2026-01-01T00:00:00Z')
            """,
            (book_id,),
        )

    # Build an old EPUB containing Chapters 1-5 (e.g. "Epic Tale - Book 1.epub")
    old_epub_path = build_epub(
        {
            "id": 999,
            "title": "Epic Tale - Book 1",
            "author": "Author",
            "source_url": "https://www.royalroad.com/fiction/555/epic",
        },
        [
            {"title": "Chapter 1: Awakening", "content_html": "<p>Old EPUB Ch 1 text</p>"},
            {"title": "Chapter 2: The Road", "content_html": "<p>Stubbed Ch 2 text restored from old EPUB.</p>"},
            {"title": "Chapter 3: The Forest", "content_html": "<p>Stubbed Ch 3 text restored from old EPUB.</p>"},
            {"title": "Chapter 4: The Castle", "content_html": "<p>Stubbed Ch 4 text restored from old EPUB.</p>"},
            {"title": "Chapter 5: The Return", "content_html": "<p>Ch 5 text filled from old EPUB.</p>"},
        ],
        output_dir=str(tmp_path / "old_epubs"),
        layout="flat",
    )

    with TestClient(main_mod.app) as client:
        # 1. Preview upload
        with open(old_epub_path, "rb") as f:
            r_prev = client.post(
                f"/api/books/{book_id}/import-epub/preview",
                files={"file": ("Epic Tale - Book 1.epub", f, "application/epub+zip")},
            )
        assert r_prev.status_code == 200
        prev = r_prev.json()
        assert prev["detected_volume_label"] == "Book 1"
        assert prev["suggested_placement"] == "smart"
        assert prev["summary"] == {"total": 5, "new_count": 3, "fill_count": 1, "duplicate_count": 1}
        actions = [c["action"] for c in prev["chapters"]]
        assert actions == ["skip", "insert", "insert", "insert", "fill"]

        # 2. Commit selected (Ch 2, 3, 4 new + Ch 5 fill; Ch 1 skipped)
        selected = [c["index"] for c in prev["chapters"] if c["selected"]]
        r_commit = client.post(
            f"/api/books/{book_id}/import-epub/commit",
            json={
                "import_token": prev["import_token"],
                "selected_indices": selected,
                "placement": "smart",
                "volume_label": "Book 1",
                "overwrite_existing": False,
                "rebuild_epub": True,
                "filename": "Epic Tale - Book 1.epub",
            },
        )
        assert r_commit.status_code == 200
        res = r_commit.json()
        assert res["inserted"] == 3
        assert res["filled"] == 1
        assert res["overwritten"] == 0
        assert res["skipped"] == 1
        assert res["epub_path"] and Path(res["epub_path"]).is_file()

    # Verify DB reading order, stub-protection, and non-overwrite of Ch 1
    with db_session(db_file) as conn:
        rows = conn.execute(
            "SELECT title, chapter_order, downloaded, removed_upstream, volume_title, content_html "
            "FROM chapters WHERE book_id = ? ORDER BY chapter_order ASC",
            (book_id,),
        ).fetchall()
        assert [r["title"] for r in rows] == [
            "Chapter 1: Awakening",
            "Chapter 2: The Road",
            "Chapter 3: The Forest",
            "Chapter 4: The Castle",
            "Chapter 5: The Return",
            "Chapter 6: Aftermath",
        ]
        assert [r["chapter_order"] for r in rows] == [1, 2, 3, 4, 5, 6]
        # Ch 1 kept original content
        assert "Original Ch 1 content" in rows[0]["content_html"]
        # Ch 2, 3, 4 are stub-protected (downloaded=1, removed_upstream=1) and tagged Book 1
        for r in rows[1:4]:
            assert r["downloaded"] == 1
            assert r["removed_upstream"] == 1
            assert r["volume_title"] == "Book 1"
            assert "restored from old EPUB" in r["content_html"]
        # Ch 5 was filled
        assert rows[4]["downloaded"] == 1
        assert "filled from old EPUB" in rows[4]["content_html"]


def test_epub_importer_content_fingerprinting_handles_renames_and_resets():
    from app.epub_importer import ExtractedEpubChapter, match_epub_chapters

    village_text = (
        "<p>Alden woke before dawn in the quiet northern village where frost clung to every thatched roof. "
        "The baker was already stoking the stone ovens while horses stamped in the muddy square outside. "
        "He pulled on his wool cloak, checked the silver compass his grandmother had left him before vanishing, "
        "and stepped onto the creaking porch to watch the pale orange sun climb over the pine ridge. "
        "Everyone in Oakhaven believed the border road had been sealed for a century, yet fresh wagon tracks "
        "now cut straight through the frozen meadow toward the ruined watchtower above the river bend. "
        "If the scouts had returned early from the highlands, the council would ring the bronze bell before noon.</p>"
    )
    dungeon_text = (
        "<p>Captain Sera raised her glowing sapphire lantern as the obsidian vault doors slid apart with a thunderous groan. "
        "Beneath the sunken citadel, crystalline conduits pulsed with violet lightning that hummed against her steel breastplate. "
        "Three automatons forged from brass and starlight stepped forward from the alcoves, their halberds humming in unison. "
        "She signaled the vanguard to form a crescent shield wall while the arcanist traced a warding sigil in the dust. "
        "The second expedition had lost half its mages in this exact corridor, and nobody intended to repeat that mistake. "
        "With a sharp whistle, Sera unleashed a volley of thunderbolts down the marble steps toward the mechanical guardians.</p>"
    )

    existing = [
        {
            "id": 10,
            "title": "Prologue",
            "chapter_order": 1,
            "downloaded": 1,
            "content_html": village_text,
        },
        {
            "id": 11,
            "title": "Chapter 1",
            "chapter_order": 2,
            "downloaded": 1,
            "content_html": village_text.replace("Alden", "Marcus"),
        },
    ]

    incoming = [
        # 1. Completely different title ("The Beginning"), same story text + extra author note -> caught as duplicate!
        ExtractedEpubChapter(
            index=0,
            title="The Beginning",
            content_html=village_text + "<p>Author Note: Thanks for reading on Patreon!</p>",
            word_count=125,
            source_href="ch0.xhtml",
        ),
        # 2. Generic title "Chapter 1" (from Book 2 reset), completely different story text -> NOT a duplicate!
        ExtractedEpubChapter(
            index=1,
            title="Chapter 1",
            content_html=dungeon_text,
            word_count=115,
            source_href="ch1.xhtml",
        ),
    ]

    entries, _ = match_epub_chapters(incoming, existing)
    assert entries[0]["action"] == "skip"
    assert entries[0]["matched_chapter_id"] == 10
    assert "content" in entries[0]["match_reason"].lower()

    assert entries[1]["action"] == "insert"
    assert entries[1]["matched_chapter_id"] is None
    assert entries[1]["selected"] is True















def test_scribblehub_toc_pagination_fails_loudly_when_rate_limited():
    import asyncio

    from app.parsers import registry

    sh = registry.get_parser_for_url("https://www.scribblehub.com/series/1/test/")
    page1 = (
        '<span class="cnt_toc">30</span>'
        + "".join(
            f'<a class="toc_a" href="https://www.scribblehub.com/read/1-test/chapter/{i}/">Ch {i}</a>'
            for i in range(1, 16)
        )
    )

    async def fetcher(url):
        return 429, "Too Many Requests"

    with pytest.raises(BotProtectionError):
        asyncio.run(sh.fetch_additional_chapters(page1, "https://www.scribblehub.com/series/1/test/", fetcher))
