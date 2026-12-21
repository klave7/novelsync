from typing import Dict, Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.database import add_log, db_session, get_all_settings
from app.sync_engine import sync_all_books, sync_book

JOB_ID = "daily_novel_sync"
BOOK_JOB_PREFIX = "book_sync_"


class SyncScheduler:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler()
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.scheduler = AsyncIOScheduler()
            self.scheduler.start()
            self._started = True
        self.reload_schedule()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def reload_schedule(self) -> None:
        if self.scheduler.get_job(JOB_ID):
            self.scheduler.remove_job(JOB_ID)

        # Remove any existing per-book scheduled jobs before rebuilding
        for job in list(self.scheduler.get_jobs()):
            if job.id.startswith(BOOK_JOB_PREFIX):
                self.scheduler.remove_job(job.id)

        settings = get_all_settings()
        if settings.get("sync_enabled", "true").lower() == "true":
            sync_time = settings.get("sync_time", "04:00")
            try:
                hour_str, minute_str = sync_time.split(":")
                hour = max(0, min(23, int(hour_str)))
                minute = max(0, min(59, int(minute_str)))
            except Exception:
                hour, minute = 4, 0

            self.scheduler.add_job(
                self._run_daily_sync,
                trigger=CronTrigger(hour=hour, minute=minute),
                id=JOB_ID,
                replace_existing=True,
            )

        # Schedule per-book custom sync times (even if global sync is off, a book with
        # auto_sync=1, completed=0, and an explicit HH:MM sync_time gets its own job)
        try:
            with db_session() as conn:
                rows = conn.execute(
                    """
                    SELECT id, title, sync_time FROM books
                    WHERE auto_sync = 1 AND completed = 0 AND sync_time != ''
                    """
                ).fetchall()
        except Exception:
            rows = []

        for row in rows:
            raw_time = (row["sync_time"] or "").strip()
            try:
                h_str, m_str = raw_time.split(":")
                b_hour = max(0, min(23, int(h_str)))
                b_min = max(0, min(59, int(m_str)))
            except Exception:
                continue
            self.scheduler.add_job(
                self._run_book_sync,
                trigger=CronTrigger(hour=b_hour, minute=b_min),
                args=[row["id"], row["title"]],
                id=f"{BOOK_JOB_PREFIX}{row['id']}",
                replace_existing=True,
            )

    def next_run_time(self) -> Optional[str]:
        job = self.scheduler.get_job(JOB_ID)
        if job and job.next_run_time:
            return job.next_run_time.isoformat()
        return None

    def next_run_time_for_book(self, book_id: int, auto_sync: bool, completed: bool, sync_time: str = "") -> Optional[str]:
        if not auto_sync or completed:
            return None
        if (sync_time or "").strip():
            job = self.scheduler.get_job(f"{BOOK_JOB_PREFIX}{book_id}")
            if job and job.next_run_time:
                return job.next_run_time.isoformat()
            return None
        return self.next_run_time()

    def list_book_schedules(self) -> Dict[int, str]:
        out: Dict[int, str] = {}
        for job in self.scheduler.get_jobs():
            if job.id.startswith(BOOK_JOB_PREFIX) and job.next_run_time:
                try:
                    bid = int(job.id[len(BOOK_JOB_PREFIX):])
                    out[bid] = job.next_run_time.isoformat()
                except ValueError:
                    pass
        return out

    async def _run_daily_sync(self) -> None:
        add_log("Starting scheduled daily sync for monitored books...", level="info")
        results = await sync_all_books(
            only_auto_sync=True,
            exclude_custom_schedule=True,
            is_manual=False,
        )
        total_dl = sum(r.get("downloaded", 0) for r in results if isinstance(r, dict))
        add_log(
            f"Daily sync finished: checked {len(results)} book(s), downloaded {total_dl} new chapter(s).",
            level="info",
        )

    async def _run_book_sync(self, book_id: int, title: str) -> None:
        add_log(
            f"Starting custom scheduled sync for '{title}'...",
            level="info",
            book_id=book_id,
        )
        await sync_book(book_id, is_manual=False)


sync_scheduler = SyncScheduler()
