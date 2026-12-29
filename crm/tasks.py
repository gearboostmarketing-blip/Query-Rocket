"""Registers follow-ups and booking reminders with Celery: the worker only looks in tasks.py."""
from . import automation, booking  # noqa: F401
