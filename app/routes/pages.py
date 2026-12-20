from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.cv_schema import empty_profile, format_period, normalize_profile_dict
from app.db import get_db
from app.models import APPLICATION_STATUSES
from app.profile_blocks import PROFILE_BLOCKS, block_context, parse_block_form
from app.services.coach import (
    QUESTIONS,
    answer_question,
    answered_transcript,
    apply_suggestion,
    get_or_create_session,
    question_by_step,
    reset_session,
    start_session,
)
from app.services.extract import ExtractError
from app.services.jobs import ingest_vacancies, list_jobs, set_application_status, status_counts
from app.services.pdf_cv import compose_cv_pdf
from app.services.profile import (
    get_or_create_profile,
    ingest_cv_file,
    remember_cv_upload,
    save_profile_block,
    saved_cv_upload,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["period"] = format_period

router = APIRouter()


def _profile_context(
    request: Request,
    db: Session,
    message: str = "",
    errors: list[str] | None = None,
    editing_block: str = "",
):
    profile = get_or_create_profile(db)
    data = normalize_profile_dict(profile.data)
    context = {
        "profile": profile,
        "data": data,
        "message": message,
        "errors": errors or [],
        "llm_enabled": settings.llm_enabled,
        "saved_cv": saved_cv_upload(profile),
        "editing_block": editing_block,
        "mode": "view",
        "block_message": "",
        "block_errors": [],
    }
    context.update(block_context())
    return templates.TemplateResponse(request, "profile.html", context)


def _block_response(
    request: Request,
    db: Session,
    block_name: str,
    *,
    mode: str = "view",
    block_message: str = "",
    block_errors: list[str] | None = None,
):
    if block_name not in PROFILE_BLOCKS:
        raise HTTPException(status_code=404, detail="Unknown profile block")
    profile = get_or_create_profile(db)
    context = {
        "profile": profile,
        "data": normalize_profile_dict(profile.data),
        "block_name": block_name,
        "mode": mode,
        "block_message": block_message,
        "block_errors": block_errors or [],
    }
    context.update(block_context())
    return templates.TemplateResponse(request, "partials/profile_block.html", context)


def _coach_context(
    request: Request,
    db: Session,
    message: str = "",
    errors: list[str] | None = None,
):
    session = get_or_create_session(db)
    profile = get_or_create_profile(db)
    template = "partials/coach_board.html" if request.headers.get("HX-Request") else "coach.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "session": session,
            "question": question_by_step(session.step),
            "question_total": len(QUESTIONS),
            "transcript": answered_transcript(session),
            "data": normalize_profile_dict(profile.data),
            "llm_enabled": settings.llm_enabled,
            "model_name": settings.openrouter_model,
            "message": message,
            "errors": errors or [],
        },
    )


def _jobs_context(request: Request, db: Session, message: str = "", status: str | None = None):
    jobs = list_jobs(db, status=status)
    template = "partials/job_list.html" if request.headers.get("HX-Request") else "jobs.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "jobs": jobs,
            "counts": status_counts(db),
            "statuses": APPLICATION_STATUSES,
            "message": message,
            "active_status": status or "",
            "ba_mode": settings.ba_fetch_mode,
        },
    )


@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    profile = get_or_create_profile(db)
    data = normalize_profile_dict(profile.data)
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "profile": profile,
            "data": data,
            "counts": status_counts(db),
            "llm_enabled": settings.llm_enabled,
            "job_total": sum(status_counts(db).values()),
        },
    )


@router.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, db: Session = Depends(get_db), msg: str = ""):
    return _profile_context(request, db, message=msg)


def _finish_cv_ingest(request: Request, db: Session, upload_path: Path, original_name: str):
    try:
        _profile, note, errors = ingest_cv_file(db, upload_path, original_name)
    except ExtractError as exc:
        remember_cv_upload(db, original_name)
        return _profile_context(
            request,
            db,
            errors=[
                str(exc),
                "The uploaded CV is saved on this machine; retry without choosing the file again.",
            ],
        )
    if errors:
        return _profile_context(request, db, message=note, errors=errors)
    return RedirectResponse(url=f"/profile?msg={quote(note)}", status_code=303)


@router.post("/profile/upload", response_class=HTMLResponse)
async def profile_upload(
    request: Request,
    db: Session = Depends(get_db),
    cv_file: UploadFile | None = File(None),
):
    saved = saved_cv_upload(get_or_create_profile(db))
    filename = (cv_file.filename if cv_file else "") or ""
    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix not in {".pdf", ".docx"}:
            return _profile_context(request, db, errors=["Upload a PDF or DOCX file."])
        dest = settings.uploads_dir / f"cv{suffix}"
        dest.write_bytes(await cv_file.read())
        remember_cv_upload(db, filename)
        return _finish_cv_ingest(request, db, dest, filename)
    if saved["available"] and saved["path"] is not None:
        original_name = saved["filename"] or saved["path"].name
        return _finish_cv_ingest(request, db, saved["path"], original_name)
    return _profile_context(request, db, errors=["Choose a PDF or DOCX file."])


@router.post("/profile/upload/retry", response_class=HTMLResponse)
def profile_upload_retry(request: Request, db: Session = Depends(get_db)):
    saved = saved_cv_upload(get_or_create_profile(db))
    if not saved["available"] or saved["path"] is None:
        return _profile_context(request, db, errors=["No saved CV file to retry."])
    original_name = saved["filename"] or saved["path"].name
    return _finish_cv_ingest(request, db, saved["path"], original_name)


@router.get("/profile/blocks/{block_name}", response_class=HTMLResponse)
def profile_block_view(request: Request, block_name: str, db: Session = Depends(get_db)):
    return _block_response(request, db, block_name, mode="view")


@router.get("/profile/blocks/{block_name}/edit", response_class=HTMLResponse)
def profile_block_edit(request: Request, block_name: str, db: Session = Depends(get_db)):
    return _block_response(request, db, block_name, mode="edit")


@router.post("/profile/blocks/{block_name}", response_class=HTMLResponse)
async def profile_block_save(request: Request, block_name: str, db: Session = Depends(get_db)):
    if block_name not in PROFILE_BLOCKS:
        raise HTTPException(status_code=404, detail="Unknown profile block")
    form = await request.form()
    try:
        patch = parse_block_form(block_name, form)
    except ValueError as exc:
        return _block_response(request, db, block_name, mode="edit", block_errors=[str(exc)])
    _profile, errors = save_profile_block(db, patch)
    if errors:
        return _block_response(
            request,
            db,
            block_name,
            mode="edit",
            block_errors=errors,
        )
    if request.headers.get("HX-Request"):
        return _block_response(
            request,
            db,
            block_name,
            mode="view",
            block_message="Saved.",
        )
    return RedirectResponse(url="/profile?msg=Profile saved.", status_code=303)


@router.get("/profile/cv.pdf")
def profile_pdf(db: Session = Depends(get_db)):
    profile = get_or_create_profile(db)
    pdf = compose_cv_pdf(profile.data or empty_profile())
    filename = (normalize_profile_dict(profile.data).get("name") or "cv").replace(" ", "_")
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'},
    )


@router.get("/coach", response_class=HTMLResponse)
def coach_page(request: Request, db: Session = Depends(get_db)):
    return _coach_context(request, db)


@router.post("/coach/start", response_class=HTMLResponse)
def coach_start(request: Request, db: Session = Depends(get_db)):
    start_session(db)
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message="Chat started.")
    return RedirectResponse(url="/coach", status_code=303)


@router.post("/coach/answer", response_class=HTMLResponse)
def coach_answer(request: Request, db: Session = Depends(get_db), choice: str = Form("")):
    try:
        session = answer_question(db, choice)
    except ValueError as exc:
        if request.headers.get("HX-Request"):
            return _coach_context(request, db, errors=[str(exc)])
        return RedirectResponse(url="/coach", status_code=303)
    message = "Analysis ready." if session.status == "review" else ""
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message=message)
    return RedirectResponse(url="/coach", status_code=303)


@router.post("/coach/apply/{suggestion_id}", response_class=HTMLResponse)
def coach_apply(request: Request, suggestion_id: str, db: Session = Depends(get_db)):
    try:
        apply_suggestion(db, suggestion_id)
        message = "Applied to the profile JSON. You can still edit the blocks on Profile."
        errors: list[str] = []
    except ValueError as exc:
        message = ""
        errors = [str(exc)]
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message=message, errors=errors)
    return RedirectResponse(url="/coach", status_code=303)


@router.post("/coach/reset", response_class=HTMLResponse)
def coach_reset(request: Request, db: Session = Depends(get_db)):
    reset_session(db)
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message="Coach reset.")
    return RedirectResponse(url="/coach", status_code=303)


@router.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request, db: Session = Depends(get_db), status: str | None = None):
    return _jobs_context(request, db, status=status or None)


@router.post("/jobs/fetch", response_class=HTMLResponse)
def jobs_fetch(
    request: Request,
    db: Session = Depends(get_db),
    query: str = Form(""),
    location: str = Form(""),
):
    try:
        created = ingest_vacancies(db, query=query, location=location)
        message = f"Fetched BA stub vacancies. {created} new job(s) stored."
    except NotImplementedError as exc:
        message = str(exc)
    if request.headers.get("HX-Request"):
        return _jobs_context(request, db, message=message)
    return RedirectResponse(url="/jobs", status_code=303)


@router.post("/jobs/{job_id}/keep", response_class=HTMLResponse)
def jobs_keep(request: Request, job_id: int, db: Session = Depends(get_db)):
    set_application_status(db, job_id, "packet_ready")
    return _jobs_context(request, db, message="Kept job and marked packet ready.")


@router.post("/jobs/{job_id}/skip", response_class=HTMLResponse)
def jobs_skip(request: Request, job_id: int, db: Session = Depends(get_db)):
    set_application_status(db, job_id, "skipped")
    return _jobs_context(request, db, message="Skipped job.")


@router.post("/jobs/{job_id}/status", response_class=HTMLResponse)
def jobs_status(
    request: Request,
    job_id: int,
    db: Session = Depends(get_db),
    status: str = Form(...),
):
    try:
        set_application_status(db, job_id, status)
        message = f"Status updated to {status}."
    except ValueError as exc:
        message = str(exc)
    return _jobs_context(request, db, message=message)
