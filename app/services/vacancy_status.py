from __future__ import annotations

from sqlalchemy.orm import Session, joinedload

from app.models import (
    NEXT_ACTION_LABELS,
    NEXT_STATUS,
    STATUS_LABELS,
    Application,
    Job,
    SearchEntry,
)


def vacancy_status(job: Job | None) -> str:
    if job is None or job.application is None:
        return "new"
    status = str(job.application.status or "new")
    return status if status in STATUS_LABELS else "new"


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, "New")


def next_action_label(status: str) -> str:
    return NEXT_ACTION_LABELS.get(status, "")


def ensure_application(db: Session, job: Job) -> Application:
    application = job.application
    if application is None:
        application = (
            db.query(Application).filter(Application.job_id == job.id).first()
        )
    if application is None:
        application = Application(job_id=job.id, status="new")
        db.add(application)
        db.flush()
        job.application = application
    return application


def set_vacancy_status(db: Session, job_id: int, status: str) -> Job:
    job = (
        db.query(Job)
        .options(joinedload(Job.application), joinedload(Job.search_entries))
        .filter(Job.id == job_id)
        .first()
    )
    if job is None:
        raise ValueError("Vacancy not found.")
    if status not in STATUS_LABELS:
        raise ValueError("Unknown vacancy status.")
    application = ensure_application(db, job)
    application.status = status
    db.commit()
    db.refresh(job)
    return job


def advance_vacancy(db: Session, job_id: int) -> Job:
    job = (
        db.query(Job)
        .options(joinedload(Job.application))
        .filter(Job.id == job_id)
        .first()
    )
    if job is None:
        raise ValueError("Vacancy not found.")
    current = vacancy_status(job)
    nxt = NEXT_STATUS.get(current)
    if not nxt:
        raise ValueError("This vacancy has no next status.")
    return set_vacancy_status(db, job_id, nxt)


def skip_vacancy(db: Session, job_id: int) -> Job:
    return set_vacancy_status(db, job_id, "skipped")


def delete_vacancy(db: Session, job_id: int) -> None:
    job = (
        db.query(Job)
        .options(joinedload(Job.application), joinedload(Job.search_entries))
        .filter(Job.id == job_id)
        .first()
    )
    if job is None:
        raise ValueError("Vacancy not found.")
    db.query(SearchEntry).filter(SearchEntry.job_id == job.id).delete()
    db.delete(job)
    db.commit()
