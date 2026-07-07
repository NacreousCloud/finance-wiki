"""APScheduler — config의 run_hours에 따라 일 N회 자동 수집."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import jobs

log = logging.getLogger(__name__)
scheduler = BackgroundScheduler(timezone="Asia/Seoul")


def _scheduled_run():
    if not jobs.start_background():
        log.warning("scheduled run skipped: already running")


def apply_schedule(cfg: dict) -> list[int]:
    """설정 변경 시 재호출. runs_per_day 개수만큼 run_hours 사용."""
    for job in scheduler.get_jobs():
        job.remove()
    sc = cfg["scraping"]
    hours = sc.get("run_hours", [7])[: int(sc.get("runs_per_day", 1))]
    for h in hours:
        scheduler.add_job(_scheduled_run, CronTrigger(hour=int(h), minute=0),
                          id=f"collect_{h}", replace_existing=True)
    if not scheduler.running:
        scheduler.start()
    log.info("schedule applied: hours=%s", hours)
    return hours


def next_runs() -> list[str]:
    return [j.next_run_time.strftime("%Y-%m-%d %H:%M") for j in scheduler.get_jobs()
            if j.next_run_time]
