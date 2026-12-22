import asyncio
import json
import time
from functools import partial

import httpx
import pytest

import app.flaresolverr as fs
from app.flaresolverr import FlareSolverrManager, FlareSolverrPausedError
from app.parsers import BotProtectionError

SITE = "https://www.royalroad.com/fiction/1/x"
UA = "UA-from-solver"


class FakeEnv:
    """Routes FlareSolverr API calls and 'site' requests through one MockTransport."""

    def __init__(self, monkeypatch, solve_ok=True):
        self.fs_calls = []  # (cmd, session)
        self.site_requests = []
        self.solve_ok = solve_ok
        self.existing_sessions = []
        real = httpx.AsyncClient
        transport = httpx.MockTransport(self.handle)
        monkeypatch.setattr(httpx, "AsyncClient", partial(real, transport=transport))
        monkeypatch.setattr(fs, "BACKOFF_BASE_SECONDS", 0)
        self.client = httpx.AsyncClient()

    def cmds(self):
        return [c for c, _ in self.fs_calls]

    def handle(self, request):
        if request.url.host == "flaresolverr":
            if request.method == "GET":
                return httpx.Response(200, json={"msg": "FlareSolverr is ready!"})
            body = json.loads(request.content)
            cmd = body["cmd"]
            self.fs_calls.append((cmd, body.get("session")))
            if cmd == "sessions.list":
                return httpx.Response(200, json={"status": "ok", "sessions": self.existing_sessions})
            if cmd == "request.get":
                assert body["maxTimeout"] == 120000
                if not self.solve_ok:
                    return httpx.Response(
                        500, json={"status": "error", "message": "Error solving the challenge. Timeout after 120.0 seconds."}
                    )
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "solution": {
                            "status": 200,
                            "response": "<html>solved</html>",
                            "userAgent": UA,
                            "cookies": [
                                {"name": "cf_clearance", "value": "abc", "expires": time.time() + 3600}
                            ],
                        },
                    },
                )
            return httpx.Response(200, json={"status": "ok"})
        # the protected site
        self.site_requests.append(dict(request.headers))
        if "cf_clearance=abc" in request.headers.get("cookie", "") and request.headers.get("user-agent") == UA:
            return httpx.Response(200, text="<html>page</html>")
        return httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="Just a moment...")


def make_manager(**extra):
    mgr = FlareSolverrManager()
    mgr.configure({"flaresolverr_url": "http://flaresolverr:8191", **extra})
    return mgr


def test_solve_once_then_replay_cookies_and_destroy_session(monkeypatch):
    env = FakeEnv(monkeypatch)
    mgr = make_manager()

    async def go():
        return [await mgr.fetch(env.client, SITE) for _ in range(4)]

    results = asyncio.run(go())
    assert results[0] == (200, "<html>solved</html>")
    assert all(r == (200, "<html>page</html>") for r in results[1:])
    # Exactly one solve; ad-hoc session created and destroyed around it.
    assert env.cmds() == ["sessions.create", "request.get", "sessions.destroy"]
    assert env.fs_calls[1][1] == env.fs_calls[0][1] == env.fs_calls[2][1]
    assert mgr.stats["solves"] == 1 and mgr.stats["cache_hits"] == 3
    # Replays used the exact UA returned by FlareSolverr.
    assert env.site_requests[-1]["user-agent"] == UA


def test_run_scope_shares_one_session_and_destroys_it(monkeypatch):
    env = FakeEnv(monkeypatch)
    mgr = make_manager()

    async def go():
        async with mgr.run_scope("test"):
            await mgr.fetch(env.client, SITE)
            mgr._clearance[("www.royalroad.com")].expires_at = 0  # force expiry -> re-solve
            await mgr.fetch(env.client, SITE)

    asyncio.run(go())
    assert env.cmds() == ["sessions.create", "request.get", "request.get", "sessions.destroy"]
    assert mgr.stats["solves"] == 2


def test_session_destroyed_even_when_run_raises(monkeypatch):
    env = FakeEnv(monkeypatch)
    mgr = make_manager()

    async def go():
        async with mgr.run_scope("boom"):
            await mgr.fetch(env.client, SITE)
            raise RuntimeError("sync blew up")

    with pytest.raises(RuntimeError):
        asyncio.run(go())
    assert env.cmds()[-1] == "sessions.destroy"


def test_timeouts_recycle_session_then_pause_breaker(monkeypatch):
    env = FakeEnv(monkeypatch, solve_ok=False)
    mgr = make_manager()

    async def go():
        with pytest.raises(FlareSolverrPausedError):
            await mgr.fetch(env.client, SITE)
        calls_after_first = len(env.fs_calls)
        # Breaker is open: no further FlareSolverr traffic at all.
        with pytest.raises(FlareSolverrPausedError):
            await mgr.fetch(env.client, SITE)
        return calls_after_first

    n = asyncio.run(go())
    assert env.cmds() == ["sessions.create", "request.get", "sessions.destroy"] * 3
    assert len(env.fs_calls) == n
    assert mgr.is_paused()
    assert issubclass(FlareSolverrPausedError, BotProtectionError)


def test_two_failures_below_threshold_raise_plain_error(monkeypatch):
    env = FakeEnv(monkeypatch, solve_ok=False)
    mgr = make_manager(flaresolverr_max_retries="2", flaresolverr_failure_threshold="5")

    async def go():
        await mgr.fetch(env.client, SITE)

    with pytest.raises(BotProtectionError) as exc:
        asyncio.run(go())
    assert not isinstance(exc.value, FlareSolverrPausedError)
    assert not mgr.is_paused()


def test_startup_cleanup_only_destroys_booksync_sessions(monkeypatch):
    env = FakeEnv(monkeypatch)
    env.existing_sessions = ["booksync-aaa", "prowlarr-1", "booksync-bbb"]
    mgr = make_manager()
    assert asyncio.run(mgr.cleanup_stale_sessions()) == 2
    destroyed = [sid for cmd, sid in env.fs_calls if cmd == "sessions.destroy"]
    assert destroyed == ["booksync-aaa", "booksync-bbb"]


def test_health_check(monkeypatch):
    env = FakeEnv(monkeypatch)
    mgr = make_manager()
    assert asyncio.run(mgr.health_check(force=True)) is True


def test_fetch_html_uses_flaresolverr_when_configured(monkeypatch):
    import app.sync_engine as se

    env = FakeEnv(monkeypatch)
    se.apply_flaresolverr_setting({"flaresolverr_url": "http://flaresolverr:8191"})
    try:
        status, text = asyncio.run(se.fetch_html(env.client, SITE))
    finally:
        se.apply_flaresolverr_setting({"flaresolverr_url": ""})
    assert (status, text) == (200, "<html>solved</html>")
    assert env.cmds() == ["sessions.create", "request.get", "sessions.destroy"]


def test_block_response_backs_off_domain_without_tripping_global_breaker(monkeypatch):
    env = FakeEnv(monkeypatch)
    real_handle = env.handle

    def handle(request):
        if request.url.host == "flaresolverr" and request.method == "POST":
            body = json.loads(request.content)
            if body["cmd"] == "request.get":
                env.fs_calls.append((body["cmd"], body.get("session")))
                return httpx.Response(
                    500,
                    json={"status": "error", "message": "Error solving the challenge. Cloudflare has blocked this request."},
                )
        return real_handle(request)

    env.handle = handle
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)))
    mgr = make_manager(flaresolverr_min_interval_ms="0")

    async def go():
        with pytest.raises(fs.DomainBlockedError):
            await mgr.fetch(httpx.AsyncClient(), SITE)
        n = len(env.fs_calls)
        with pytest.raises(fs.DomainBlockedError):  # cooldown: no new traffic of any kind
            await mgr.fetch(httpx.AsyncClient(), SITE)
        assert len(env.fs_calls) == n
        # A different site is unaffected and the global breaker is closed.
        assert not mgr.is_paused()
        mgr._raise_if_blocked("www.scribblehub.com")

    asyncio.run(go())
    assert env.cmds().count("request.get") == 1  # no retry hammering
    assert env.cmds()[-1] == "sessions.destroy"
