from celery import shared_task


@shared_task
def publish_due():
    from . import publish
    return publish.due()
