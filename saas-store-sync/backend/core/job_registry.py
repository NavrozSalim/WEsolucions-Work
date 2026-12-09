"""Remember which store a Celery job was queued for, so job polling can check ownership."""
from django.core.cache import cache

_TTL = 7 * 24 * 3600


def _key(job_id):
    return f'jobowner:{job_id}'


def register_job(job_id, store_id):
    """Record the owning store for job_id and return job_id unchanged."""
    if job_id:
        cache.set(_key(job_id), str(store_id), _TTL)
    return job_id


def job_belongs_to_store(job_id, store_id):
    return cache.get(_key(job_id)) == str(store_id)
