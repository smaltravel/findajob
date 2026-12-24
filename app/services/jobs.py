from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import Job
from app.services.ba_fetch import Vacancy
from app.services.vacancy_status import ensure_application


def upsert_vacancy(db: Session, vacancy: Vacancy | dict[str, Any]) -> Job:
    """Store a found vacancy in the jobs table and return the saved row."""
    if isinstance(vacancy, Vacancy):
        payload = vacancy.as_dict()
    else:
        payload = vacancy
    source = str(payload.get("source") or "ba")
    external_id = str(payload.get("external_id") or "")
    job = (
        db.query(Job)
        .filter(Job.source == source, Job.external_id == external_id)
        .first()
    )
    if job is None:
        job = Job(source=source, external_id=external_id, title=str(payload.get("title") or ""))
        db.add(job)
        db.flush()
    job.title = str(payload.get("title") or "")
    job.employer = str(payload.get("employer") or "")
    job.location = str(payload.get("location") or "")
    job.url = str(payload.get("url") or "")
    job.description = str(payload.get("description") or "")
    job.published_at = str(payload.get("published_at") or "")
    job.country = str(payload.get("country") or "")
    job.work_mode = str(payload.get("work_mode") or "")
    job.languages = list(payload.get("languages") or [])
    job.experience_level = str(payload.get("experience_level") or "")
    job.industry = str(payload.get("industry") or "")
    job.skills = list(payload.get("skills") or [])
    ensure_application(db, job)
    return job
