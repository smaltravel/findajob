from __future__ import annotations

from sqlalchemy.orm import Session, joinedload

from app.models import APPLICATION_STATUSES, Application, Job
from app.services.ba_fetch import fetch_vacancies
from app.services.matching import local_match, maybe_llm_match
from app.services.profile import load_profile_dict


def list_jobs(db: Session, status: str | None = None) -> list[Job]:
    query = db.query(Job).options(joinedload(Job.application)).order_by(Job.match_score.desc(), Job.id.desc())
    jobs = query.all()
    if status:
        jobs = [job for job in jobs if job.application and job.application.status == status]
    return jobs


def get_job(db: Session, job_id: int) -> Job | None:
    return (
        db.query(Job)
        .options(joinedload(Job.application))
        .filter(Job.id == job_id)
        .first()
    )


def ingest_vacancies(db: Session, query: str = "", location: str = "", limit: int = 20) -> int:
    profile = load_profile_dict(db)
    created = 0
    for vacancy in fetch_vacancies(query=query, location=location, limit=limit):
        existing = (
            db.query(Job)
            .filter(Job.source == vacancy.source, Job.external_id == vacancy.external_id)
            .first()
        )
        if existing:
            job = existing
        else:
            job = Job(
                external_id=vacancy.external_id,
                source=vacancy.source,
                title=vacancy.title,
                employer=vacancy.employer,
                location=vacancy.location,
                url=vacancy.url,
                description=vacancy.description,
                published_at=vacancy.published_at,
            )
            db.add(job)
            db.flush()
            db.add(Application(job_id=job.id, status="new"))
            created += 1

        llm_result = maybe_llm_match(profile, job)
        score, notes = llm_result if llm_result else local_match(profile, job)
        job.match_score = score
        job.match_notes = notes

    db.commit()
    return created


def set_application_status(db: Session, job_id: int, status: str) -> Application | None:
    if status not in APPLICATION_STATUSES:
        raise ValueError(f"Unknown status: {status}")
    job = get_job(db, job_id)
    if not job:
        return None
    if not job.application:
        job.application = Application(job_id=job.id, status=status)
        db.add(job.application)
    else:
        job.application.status = status
    db.commit()
    db.refresh(job)
    return job.application


def status_counts(db: Session) -> dict[str, int]:
    counts = {status: 0 for status in APPLICATION_STATUSES}
    for application in db.query(Application).all():
        if application.status in counts:
            counts[application.status] += 1
    return counts
