"""
Celery tasks module.

This module contains all background tasks that can be executed asynchronously.
"""
from app.tasks.email_tasks import send_email_task
from app.tasks.example_tasks import add_numbers, process_data
from app.tasks.geocoding_tasks import enrich_foveo_address
from app.tasks.foveo_outbound_tasks import deliver_foveo_outbound_events

__all__ = [
    "send_email_task",
    "add_numbers",
    "process_data",
    "enrich_foveo_address",
    "deliver_foveo_outbound_events",
]
