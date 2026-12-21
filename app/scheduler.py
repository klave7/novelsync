from typing import Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.database import add_log, get_all_settings
from app.sync_engine import sync_all_books

JOB_ID = "daily_novel_sync"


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

        settings = get_all_settings()
        if settings.get("sync_enabled", "true").lower() != "true":
            return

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

    def next_run_time(self) -> Optional[str]:
        job = self.scheduler.get_job(JOB_ID)
        if job and job.next_run_time:
            return job.next_run_time.isoformat()
        return None

    async def _run_daily_sync(self) -> None:
        add_log("Starting scheduled daily sync for monitored books...", level="info")
        results = await sync_all_books(only_auto_sync=True)
        total_dl = sum(r.get("downloaded", 0) for r in results if isinstance(r, dict))
        add_log(
            f"Daily sync finished: checked {len(results)} book(s), downloaded {total_dl} new chapter(s).",
            level="info",
        )


sync_scheduler = SyncScheduler()
