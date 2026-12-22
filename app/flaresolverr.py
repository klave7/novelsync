"""
FlareSolverr integration for BookSync.

Design goals (see AGENTS.md):
  * FlareSolverr (a headless Chrome) is expensive and leaks if mishandled, so it is only
    used to *solve* a Cloudflare challenge. The resulting cookies + exact User-Agent are
    cached per domain and replayed with plain httpx requests until they expire or are
    rejected.
  * Every FlareSolverr browser session is created lazily, belongs to a run scope (one sync
    run) or a single ad-hoc solve, and is destroyed in a ``finally`` block. Leftover
    ``booksync-*`` sessions from earlier processes are destroyed on startup.
  * At most N (default 1) FlareSolverr calls run at once; failures back off exponentially
    and a circuit breaker pauses use after N consecutive failures.
"""

import asyncio
import contextvars
import logging
import os
import re
import shlex
import sys
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx

from app.parsers import BotProtectionError

log = logging.getLogger("booksync.flaresolverr")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s [flaresolverr] %(levelname)s %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

SESSION_PREFIX = "booksync-"
DEFAULT_CLEARANCE_TTL = 20 * 60  # used when FlareSolverr returns no cookie expiry
CLEARANCE_SAFETY_MARGIN = 60  # treat cookies as expired this many seconds early
BACKOFF_BASE_SECONDS = 5.0  # retry waits: 5s, 10s, 20s, ...
HEALTH_MEMO_SECONDS = 30.0
RESTART_COOLDOWN_SECONDS = 600.0
CONTROL_TIMEOUT = 30.0  # sessions.create / destroy / list, health check

_now = time.time  # indirection so tests can fake the clock

_CHALLENGE_TITLE_RE = re.compile(
    r"<title>\s*(just a moment|attention required|making sure you|checking your browser)",
    re.IGNORECASE,
)


class FlareSolverrPausedError(BotProtectionError):
    """Raised instead of calling FlareSolverr while the circuit breaker is open."""


class DomainBlockedError(BotProtectionError):
    """Cloudflare is blocking / rate-limiting this site's requests from our IP (not a FlareSolverr fault)."""


_BLOCK_RE = re.compile(r"blocked|banned|rate.?limit|access denied", re.IGNORECASE)


def _int_setting(settings: Dict[str, str], key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(float(str(settings.get(key, default)).strip()))
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def looks_like_challenge(status: int, headers: Any, text: str) -> bool:
    """True when a response is a Cloudflare challenge / block (any 403 or 503 counts)."""
    if status in (403, 503):
        return True
    if headers is not None and str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return True
    return bool(_CHALLENGE_TITLE_RE.search((text or "")[:4000]))


class _Clearance:
    def __init__(self, cookies: List[Dict[str, Any]], user_agent: str, expires_at: float) -> None:
        self.cookies = cookies
        self.user_agent = user_agent
        self.expires_at = expires_at
        self.replayed_ok = False  # has a plain-httpx replay succeeded with these cookies yet?

    def cookie_header(self) -> str:
        return "; ".join(f"{c['name']}={c['value']}" for c in self.cookies if c.get("name"))


class _Scope:
    """One FlareSolverr browser session, shared by every solve inside a run."""

    def __init__(self, mgr: "FlareSolverrManager", label: str) -> None:
        self.mgr = mgr
        self.label = label
        self.session_id: Optional[str] = None

    async def ensure(self) -> str:
        if not self.session_id:
            self.session_id = await self.mgr._create_session(self.label)
        return self.session_id

    async def recycle(self) -> None:
        """Destroy the current session (e.g. after a timeout); next ensure() makes a fresh one."""
        sid, self.session_id = self.session_id, None
        if sid:
            await self.mgr._destroy_session(sid)

    async def close(self) -> None:
        await self.recycle()


_current_scope: "contextvars.ContextVar[Optional[_Scope]]" = contextvars.ContextVar(
    "flaresolverr_scope", default=None
)


class FlareSolverrManager:
    def __init__(self) -> None:
        # --- configuration (refreshed from Settings by configure()) ---
        self.url = ""
        self.timeout_ms = 120000
        self.max_concurrency = 1
        self.book_delay_seconds = 5
        self.max_retries = 3
        self.failure_threshold = 3
        self.pause_minutes = 15
        self.min_interval_ms = 1000
        self.block_cooldown_minutes = 10
        # Restart hook is opt-in and ENV-ONLY on purpose: the Settings API is unauthenticated,
        # so a command stored there would be remote code execution.
        self.restart_enabled = os.environ.get("FLARESOLVERR_RESTART_ENABLED", "false").lower() == "true"
        self.restart_command = os.environ.get("FLARESOLVERR_RESTART_COMMAND", "").strip()
        self.restart_container = os.environ.get("FLARESOLVERR_RESTART_CONTAINER", "").strip()
        self.docker_socket = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")

        # --- state ---
        self._clearance: Dict[str, _Clearance] = {}
        self._needs_solver: Set[str] = set()  # domains known to challenge plain requests
        self._replay_blocked_until: Dict[str, float] = {}
        self._blocked_until: Dict[str, float] = {}  # per-domain Cloudflare block cooldown
        self._last_request: Dict[str, float] = {}  # per-domain pacing
        self._consecutive_failures = 0
        self._paused_until = 0.0
        self._last_restart = 0.0
        self._health_checked_at = 0.0
        self._health_ok = True
        self._semaphores: Dict[Tuple[int, int], asyncio.Semaphore] = {}
        self._scopes: Set[_Scope] = set()
        self.stats = {"cache_hits": 0, "direct_ok": 0, "solves": 0, "failures": 0}

    # ------------------------------------------------------------------ config
    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def configure(self, settings: Dict[str, str]) -> None:
        url = (settings.get("flaresolverr_url") or "").strip().rstrip("/")
        if url != self.url:
            if self.url or url:
                log.info("FlareSolverr URL changed to %r; clearing cached clearance", url)
            self.url = url
            self._clearance.clear()
            self._needs_solver.clear()
            self._replay_blocked_until.clear()
            self._blocked_until.clear()
            self._consecutive_failures = 0
            self._paused_until = 0.0
        self.timeout_ms = _int_setting(settings, "flaresolverr_timeout_ms", 120000, 10000, 600000)
        self.max_concurrency = _int_setting(settings, "flaresolverr_max_concurrency", 1, 1, 8)
        self.book_delay_seconds = _int_setting(settings, "flaresolverr_book_delay_seconds", 5, 0, 600)
        self.max_retries = _int_setting(settings, "flaresolverr_max_retries", 3, 1, 10)
        self.failure_threshold = _int_setting(settings, "flaresolverr_failure_threshold", 3, 1, 50)
        self.pause_minutes = _int_setting(settings, "flaresolverr_pause_minutes", 15, 1, 1440)
        self.min_interval_ms = _int_setting(settings, "flaresolverr_min_interval_ms", 1000, 0, 60000)
        self.block_cooldown_minutes = _int_setting(settings, "flaresolverr_block_cooldown_minutes", 10, 1, 1440)

    def _semaphore(self) -> asyncio.Semaphore:
        # Keyed by running loop so it is also safe across multiple event loops (tests).
        key = (id(asyncio.get_running_loop()), self.max_concurrency)
        if key not in self._semaphores:
            self._semaphores[key] = asyncio.Semaphore(self.max_concurrency)
        return self._semaphores[key]

    # ----------------------------------------------------------------- logging
    def _db_log(self, message: str, level: str = "warning") -> None:
        """Mirror important events into the Activity Logs page (best effort)."""
        try:
            from app.database import add_log

            add_log(f"FlareSolverr: {message}", level=level)
        except Exception:
            pass

    # -------------------------------------------------------------- raw HTTP
    async def _post(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        async with httpx.AsyncClient(timeout=timeout) as fs:
            resp = await fs.post(f"{self.url}/v1", json=payload)
        try:
            return resp.json()
        except ValueError:
            return {"status": "error", "message": f"invalid response (HTTP {resp.status_code})"}

    async def _create_session(self, label: str) -> str:
        sid = f"{SESSION_PREFIX}{uuid.uuid4().hex[:10]}"
        data = await self._post({"cmd": "sessions.create", "session": sid}, CONTROL_TIMEOUT)
        if data.get("status") != "ok":
            raise RuntimeError(f"sessions.create failed: {data.get('message', 'unknown error')}")
        log.info("session created: %s (%s)", sid, label)
        return sid

    async def _destroy_session(self, sid: str) -> None:
        try:
            data = await self._post({"cmd": "sessions.destroy", "session": sid}, CONTROL_TIMEOUT)
            if data.get("status") == "ok":
                log.info("session destroyed: %s", sid)
            else:
                log.info("session %s already gone (%s)", sid, data.get("message", ""))
        except Exception as exc:  # never let cleanup mask the real error
            log.warning("could not destroy session %s: %s", sid, exc)

    async def cleanup_stale_sessions(self) -> int:
        """Startup hygiene: destroy leftover BookSync sessions (other apps' sessions are left alone)."""
        if not self.enabled:
            return 0
        try:
            data = await self._post({"cmd": "sessions.list"}, CONTROL_TIMEOUT)
            stale = [s for s in data.get("sessions", []) if str(s).startswith(SESSION_PREFIX)]
            for sid in stale:
                await self._destroy_session(sid)
            log.info("startup cleanup: destroyed %d leftover BookSync session(s)", len(stale))
            return len(stale)
        except Exception as exc:
            log.warning("startup session cleanup skipped (FlareSolverr unreachable?): %s", exc)
            return 0

    async def shutdown(self) -> None:
        for scope in list(self._scopes):
            await scope.close()

    # ------------------------------------------------------------ run scopes
    @asynccontextmanager
    async def run_scope(self, label: str):
        """One browser session per sync run; destroyed on exit even on error/cancel."""
        if not self.enabled or _current_scope.get() is not None:
            yield _current_scope.get()
            return
        scope = _Scope(self, label)
        self._scopes.add(scope)
        token = _current_scope.set(scope)
        before = dict(self.stats)
        try:
            yield scope
        finally:
            _current_scope.reset(token)
            try:
                await scope.close()
            finally:
                self._scopes.discard(scope)
            delta = {k: self.stats[k] - before[k] for k in self.stats}
            if delta["cache_hits"] or delta["solves"] or delta["failures"]:
                log.info(
                    "run '%s' finished: %d cookie-cache hits, %d plain requests, %d FlareSolverr solves, %d failures",
                    label, delta["cache_hits"], delta["direct_ok"], delta["solves"], delta["failures"],
                )

    # ------------------------------------------------------- circuit breaker
    def is_paused(self) -> bool:
        if self._paused_until and _now() >= self._paused_until:
            # Half-open: allow one attempt; a single failure trips the breaker again.
            self._paused_until = 0.0
            self._consecutive_failures = max(0, self.failure_threshold - 1)
            log.info("pause elapsed; allowing FlareSolverr calls again")
        return self._paused_until > 0

    def pause_message(self) -> str:
        mins = max(1, int((self._paused_until - _now()) / 60) + 1)
        return (
            f"FlareSolverr is paused for ~{mins} more min after {self.failure_threshold} consecutive "
            "failures. Check/restart the FlareSolverr container."
        )

    async def _record_failure(self, reason: str) -> None:
        self.stats["failures"] += 1
        self._consecutive_failures += 1
        log.warning("failure %d/%d: %s", self._consecutive_failures, self.failure_threshold, reason)
        if self._consecutive_failures < self.failure_threshold:
            return
        self._paused_until = _now() + self.pause_minutes * 60
        msg = (
            f"{self._consecutive_failures} consecutive failures (last: {reason}). "
            f"Pausing FlareSolverr use for {self.pause_minutes} min to avoid hammering it."
        )
        log.error(msg)
        self._db_log(msg, "error")
        if await self._maybe_restart("consecutive failures"):
            self._consecutive_failures = 0
            self._paused_until = 0.0

    def _record_success(self) -> None:
        self._consecutive_failures = 0

    # -------------------------------------------------- health + restart hook
    async def health_check(self, force: bool = False) -> bool:
        """GET http://host:8191/ (cheap). Memoized so back-to-back runs don't repeat it."""
        if not self.enabled:
            return True
        if not force and _now() - self._health_checked_at < HEALTH_MEMO_SECONDS:
            return self._health_ok
        ok = False
        try:
            async with httpx.AsyncClient(timeout=10.0) as hc:
                resp = await hc.get(f"{self.url}/")
            ok = resp.status_code == 200
        except Exception as exc:
            log.warning("health check error: %s", exc)
        self._health_checked_at = _now()
        self._health_ok = ok
        if ok:
            log.info("health check OK (%s)", self.url)
        else:
            msg = f"health check FAILED for {self.url} - FlareSolverr is unresponsive."
            log.error(msg)
            self._db_log(msg, "error")
            if await self._maybe_restart("health check failed"):
                self._health_ok = await self._wait_healthy()
                ok = self._health_ok
        return ok

    async def _wait_healthy(self, wait_seconds: float = 60.0) -> bool:
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(3.0)
            try:
                async with httpx.AsyncClient(timeout=5.0) as hc:
                    if (await hc.get(f"{self.url}/")).status_code == 200:
                        return True
            except Exception:
                pass
        return False

    async def _maybe_restart(self, reason: str) -> bool:
        """Opt-in container restart. Returns True if FlareSolverr is healthy again afterwards."""
        if not self.restart_enabled or not (self.restart_command or self.restart_container):
            return False
        if time.monotonic() - self._last_restart < RESTART_COOLDOWN_SECONDS and self._last_restart:
            log.warning("restart hook skipped (cooldown); reason: %s", reason)
            return False
        self._last_restart = time.monotonic()
        log.error("restarting FlareSolverr (%s)", reason)
        self._db_log(f"restarting container ({reason}).", "error")
        try:
            if self.restart_command:
                proc = await asyncio.create_subprocess_exec(
                    *shlex.split(self.restart_command),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.wait(), timeout=90)
                if proc.returncode != 0:
                    raise RuntimeError(f"restart command exited {proc.returncode}")
            else:
                transport = httpx.AsyncHTTPTransport(uds=self.docker_socket)
                async with httpx.AsyncClient(transport=transport, timeout=60.0) as dc:
                    r = await dc.post(f"http://docker/containers/{self.restart_container}/restart?t=10")
                if r.status_code not in (204, 304):
                    raise RuntimeError(f"Docker API returned HTTP {r.status_code}")
        except Exception as exc:
            log.error("restart hook failed: %s", exc)
            self._db_log(f"restart hook failed: {exc}", "error")
            return False
        self._clearance.clear()
        healthy = await self._wait_healthy()
        log.info("restart finished; healthy=%s", healthy)
        return healthy

    # -------------------------------------------------------------- fetching
    async def fetch(self, client: httpx.AsyncClient, url: str) -> Tuple[int, str]:
        """Return (status, html), touching FlareSolverr only when strictly necessary."""
        domain = (urlparse(url).hostname or "").lower()
        self._raise_if_blocked(domain)
        if domain in self._needs_solver:
            await self._throttle(domain)  # Cloudflare-protected sites rate-limit bursts (e.g. TOC paging)
        clearance = self._valid_clearance(domain)

        if clearance:
            status, text, challenged = await self._plain(client, url, clearance)
            if not challenged:
                clearance.replayed_ok = True
                self.stats["cache_hits"] += 1
                log.debug("cookie-cache hit for %s", domain)
                return status, text
            self._clearance.pop(domain, None)
            if not clearance.replayed_ok:
                # Fresh cookies were refused on first replay (IP/TLS-fingerprint binding). Stop
                # replaying for a while and let the shared FlareSolverr session fetch instead.
                self._replay_blocked_until[domain] = _now() + 3600
                log.warning(
                    "%s rejected replayed clearance cookies right after a solve; using the "
                    "FlareSolverr session directly for the next hour", domain,
                )
            else:
                log.info("clearance for %s was rejected; re-solving", domain)
        elif domain not in self._needs_solver:
            status, text, challenged = await self._plain(client, url, None)
            if not challenged:
                self.stats["direct_ok"] += 1
                return status, text
            self._needs_solver.add(domain)
            log.info("%s challenged a plain request (HTTP %s); will use FlareSolverr", domain, status)

        return await self._solve(url, domain)

    def _raise_if_blocked(self, domain: str) -> None:
        until = self._blocked_until.get(domain, 0)
        if until > _now():
            mins = int((until - _now()) / 60) + 1
            raise DomainBlockedError(
                f"Cloudflare is blocking/rate-limiting requests to {domain} from this IP; "
                f"backing off for ~{mins} more min (not hammering it). Open the site in a browser to check."
            )
        self._blocked_until.pop(domain, None)

    def _block_domain(self, domain: str, reason: str) -> None:
        self._blocked_until[domain] = _now() + self.block_cooldown_minutes * 60
        self._clearance.pop(domain, None)
        msg = (
            f"{domain} is blocking this IP ({reason}). Backing off {self.block_cooldown_minutes} min. "
            "This is Cloudflare rate-limiting/banning, not a FlareSolverr fault; other sites are unaffected."
        )
        log.error(msg)
        self._db_log(msg, "error")

    async def _throttle(self, domain: str) -> None:
        wait = self.min_interval_ms / 1000.0 - (time.monotonic() - self._last_request.get(domain, 0.0))
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request[domain] = time.monotonic()

    def _valid_clearance(self, domain: str) -> Optional[_Clearance]:
        if self._replay_blocked_until.get(domain, 0) > _now():
            return None
        clr = self._clearance.get(domain)
        if clr and clr.expires_at <= _now():
            log.info("clearance for %s expired; will re-solve", domain)
            self._clearance.pop(domain, None)
            return None
        return clr

    async def _plain(
        self, client: httpx.AsyncClient, url: str, clearance: Optional[_Clearance]
    ) -> Tuple[int, str, bool]:
        headers: Dict[str, str] = {}
        if clearance:
            headers["User-Agent"] = clearance.user_agent  # must match the solving browser exactly
            headers["Cookie"] = clearance.cookie_header()
        resp = await client.get(url, follow_redirects=True, headers=headers)
        return resp.status_code, resp.text, looks_like_challenge(resp.status_code, resp.headers, resp.text)

    async def _solve(self, url: str, domain: str) -> Tuple[int, str]:
        async with self._semaphore():
            if self.is_paused():
                raise FlareSolverrPausedError(self.pause_message())
            scope = _current_scope.get()
            if scope is not None:
                return await self._solve_in_scope(scope, url, domain)
            # No run scope (e.g. adding a book): one ad-hoc session, always destroyed.
            adhoc = _Scope(self, "adhoc")
            self._scopes.add(adhoc)
            try:
                return await self._solve_in_scope(adhoc, url, domain)
            finally:
                try:
                    await adhoc.close()
                finally:
                    self._scopes.discard(adhoc)

    async def _solve_in_scope(self, scope: _Scope, url: str, domain: str) -> Tuple[int, str]:
        last_error = "unknown error"
        for attempt in range(1, self.max_retries + 1):
            try:
                sid = await scope.ensure()
                data = await self._post(
                    {"cmd": "request.get", "url": url, "session": sid, "maxTimeout": self.timeout_ms},
                    self.timeout_ms / 1000.0 + 20.0,  # a bit longer than maxTimeout
                )
                if data.get("status") == "ok":
                    self._record_success()
                    self.stats["solves"] += 1
                    solution = data.get("solution") or {}
                    self._store_clearance(domain, solution)
                    return int(solution.get("status", 200)), solution.get("response", "")
                last_error = str(data.get("message") or "unknown error")
                if _BLOCK_RE.search(last_error):
                    # Instant "Cloudflare has blocked this request" = IP/site block, not a dead
                    # browser. Retrying with fresh sessions only digs the hole deeper.
                    self._block_domain(domain, last_error.strip()[:160])
                    await scope.recycle()
                    raise DomainBlockedError(f"FlareSolverr: {last_error}")
            except (httpx.HTTPError, RuntimeError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"

            await self._record_failure(last_error)
            await scope.recycle()  # a timed-out / crashed tab must not be reused
            if self.is_paused() or attempt == self.max_retries:
                break
            wait = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
            log.warning("retrying %s in %.0fs (attempt %d/%d)", url, wait, attempt + 1, self.max_retries)
            await asyncio.sleep(wait)

        if self.is_paused():
            raise FlareSolverrPausedError(f"{self.pause_message()} Last error: {last_error}")
        raise BotProtectionError(f"FlareSolverr failed to solve the challenge: {last_error}")

    def _store_clearance(self, domain: str, solution: Dict[str, Any]) -> None:
        cookies = [c for c in (solution.get("cookies") or []) if c.get("name")]
        user_agent = solution.get("userAgent") or ""
        if not cookies or not user_agent:
            log.info("solved %s but no reusable cookies returned; every request will need a solve", domain)
            return
        now = _now()
        clearance_exp = 0.0
        for c in cookies:
            if c["name"] == "cf_clearance":
                try:
                    clearance_exp = float(c.get("expires") or 0)
                except (TypeError, ValueError):
                    clearance_exp = 0.0
        expires_at = (clearance_exp if clearance_exp > now else now + DEFAULT_CLEARANCE_TTL) - CLEARANCE_SAFETY_MARGIN
        self._clearance[domain] = _Clearance(cookies, user_agent, expires_at)
        log.info(
            "solved %s via FlareSolverr (solve #%d, cache hits so far %d): cached %d cookie(s)%s, usable for %d min",
            domain, self.stats["solves"], self.stats["cache_hits"], len(cookies),
            " incl. cf_clearance" if clearance_exp else "", max(0, int((expires_at - now) / 60)),
        )


flaresolverr = FlareSolverrManager()
