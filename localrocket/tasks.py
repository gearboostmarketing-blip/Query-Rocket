from celery import shared_task


@shared_task
def sync_profiles():
    from . import sync
    sync.sync_all()
