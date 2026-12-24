from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.cv_schema import empty_profile, format_period, normalize_profile_dict
from app.markdown_cv import render_markdown_html
from app.db import get_db
from app.models import APPLICATION_STATUSES
from app.profile_blocks import PROFILE_BLOCKS, block_context, parse_block_form
from app.services.coach import (
    QUESTION_TOTAL,
    answer_question,
    answered_transcript,
    annotate_suggestions,
    apply_suggestion,
    current_question,
    get_or_create_session,
    reset_session,
    start_session,
)
from app.services.coach_models import (
    any_llm_key,
    coach_choice_id,
    coach_model_choices,
    default_coach_model,
    get_saved_coach_choice,
    model_note,
    provider_label,
    save_coach_choice,
)
from app.services.extract import ExtractError
from app.services.jobs import ingest_vacancies, list_jobs, set_application_status, status_counts
from app.services.search import (
    BAND_LABELS,
    date_counts,
    list_entries,
    profile_directions,
    run_search,
    today_iso,
)
from app.services.llm_errors import LlmError, compact_llm_error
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
templates.env.filters["md"] = render_markdown_html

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
        "llm_provider_label": settings.llm_provider_label,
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
    coach_provider, coach_model = get_saved_coach_choice(db)
    choices, groups, list_notes = coach_model_choices(db)
    selected_note = next(
        (item["note"] for item in choices if item["provider"] == coach_provider and item["model"] == coach_model),
        model_note(coach_model, coach_provider),
    )
    template = "partials/coach_board.html" if request.headers.get("HX-Request") else "coach.html"
    page_errors = list(errors or [])
    picker_notes = list(list_notes) if template == "coach.html" else []
    return templates.TemplateResponse(
        request,
        template,
        {
            "session": session,
            "question": current_question(session),
            "question_total": QUESTION_TOTAL,
            "transcript": answered_transcript(session),
            "data": normalize_profile_dict(profile.data),
            "suggestions": annotate_suggestions(
                normalize_profile_dict(profile.data),
                session.suggestions,
            ),
            "llm_enabled": any_llm_key(),
            "llm_provider_label": provider_label(coach_provider),
            "model_name": coach_model,
            "coach_provider": coach_provider,
            "coach_model": coach_model,
            "coach_choice": coach_choice_id(coach_provider, coach_model),
            "coach_model_note": selected_note,
            "coach_models": choices,
            "coach_model_groups": groups,
            "coach_picker_notes": picker_notes,
            "default_model": default_coach_model(),
            "message": message,
            "errors": page_errors,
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
            "llm_provider_label": settings.llm_provider_label,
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
        return _profile_context(request, db, errors=[str(exc)])
    if errors:
        return _profile_context(request, db, errors=errors)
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
def coach_page(request: Request, db: Session = Depends(get_db), err: str = ""):
    errors = [compact_llm_error(err)] if err.strip() else None
    return _coach_context(request, db, errors=errors)


@router.post("/coach/model", response_class=HTMLResponse)
def coach_model(
    request: Request,
    choice: str = Form(""),
    model: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        saved_provider, saved_model = save_coach_choice(db, choice or model)
        message = (
            f"Coach model set to {provider_label(saved_provider)} / {saved_model}. "
            f"Normalize and scoring still use {default_coach_model()}."
        )
        errors: list[str] = []
    except ValueError as exc:
        message = ""
        errors = [str(exc)]
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message=message, errors=errors)
    return RedirectResponse(url="/coach", status_code=303)


@router.post("/coach/start", response_class=HTMLResponse)
def coach_start(request: Request, db: Session = Depends(get_db)):
    try:
        start_session(db)
    except LlmError as exc:
        error = compact_llm_error(str(exc))
        if request.headers.get("HX-Request"):
            return _coach_context(request, db, errors=[error])
        return RedirectResponse(url=f"/coach?err={quote(error)}", status_code=303)
    if request.headers.get("HX-Request"):
        return _coach_context(request, db, message="Chat started.")
    return RedirectResponse(url="/coach", status_code=303)


@router.post("/coach/answer", response_class=HTMLResponse)
async def coach_answer(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    try:
        session = answer_question(db, form)
    except ValueError as exc:
        if request.headers.get("HX-Request"):
            return _coach_context(request, db, errors=[str(exc)])
        return RedirectResponse(url="/coach", status_code=303)
    except LlmError as exc:
        error = compact_llm_error(str(exc))
        if request.headers.get("HX-Request"):
            return _coach_context(request, db, errors=[error])
        return RedirectResponse(url=f"/coach?err={quote(error)}", status_code=303)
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


def _search_params(request: Request) -> dict:
    view = str(request.query_params.get("view") or "today")
    if view not in {"today", "day", "period", "all"}:
        view = "today"
    selected = [item for item in request.query_params.getlist("direction") if item]
    return {
        "view": view,
        "day": str(request.query_params.get("day") or ""),
        "start": str(request.query_params.get("start") or ""),
        "end": str(request.query_params.get("end") or ""),
        "directions": selected,
        "band": str(request.query_params.get("band") or ""),
        "filters": str(request.query_params.get("filters") or "") == "1",
    }


def _search_context(
    request: Request,
    db: Session,
    message: str = "",
    errors: list[str] | None = None,
):
    params = _search_params(request)
    directions = profile_directions(db)
    selected = params["directions"] if params["filters"] else list(directions)
    entries = list_entries(
        db,
        view=params["view"],
        day=params["day"],
        start=params["start"],
        end=params["end"],
        directions=selected if params["filters"] else None,
        band=params["band"],
    )
    view_label = {
        "today": f"today {today_iso()}",
        "day": params["day"] or today_iso(),
        "period": f"{params['start'] or '…'} to {params['end'] or '…'}",
        "all": "all time",
    }[params["view"]]
    profile = get_or_create_profile(db)
    template = "partials/search_board.html" if request.headers.get("HX-Request") else "search.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "data": normalize_profile_dict(profile.data),
            "directions": directions,
            "selected_directions": selected,
            "entries": entries,
            "date_counts": date_counts(db),
            "view": params["view"],
            "day": params["day"] or today_iso(),
            "start": params["start"],
            "end": params["end"],
            "band": params["band"],
            "band_labels": BAND_LABELS,
            "view_label": view_label,
            "summary_model": settings.llm_model,
            "ba_mode": settings.ba_fetch_mode,
            "message": message,
            "errors": errors or [],
        },
    )


@router.get("/search", response_class=HTMLResponse)
def search_page(request: Request, db: Session = Depends(get_db)):
    return _search_context(request, db)


@router.post("/search/run", response_class=HTMLResponse)
def search_run(request: Request, db: Session = Depends(get_db)):
    try:
        saved, note = run_search(db)
        message = f"{note} {saved} search entr{'y' if saved == 1 else 'ies'} saved for today."
        errors: list[str] = []
    except ValueError as exc:
        message = ""
        errors = [str(exc)]
    except NotImplementedError as exc:
        message = str(exc)
        errors = []
    if request.headers.get("HX-Request"):
        return _search_context(request, db, message=message, errors=errors)
    return RedirectResponse(url="/search", status_code=303)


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
