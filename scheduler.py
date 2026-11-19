from apscheduler.schedulers.background import (
    BackgroundScheduler
)

from backend.notifications.notification_engine import (
    build_approval_summary
)

from backend.notifications.teams_notifier import (
    send_teams_message
)

scheduler = BackgroundScheduler()


def approval_job():

    summary = build_approval_summary()

    send_teams_message(summary)


scheduler.add_job(
    approval_job,
    trigger="interval",
    minutes=30
)

scheduler.start()