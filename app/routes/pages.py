from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.cv_schema import empty_profile, format_period, normalize_profile_dict
from app.markdown_cv import render_markdown_html
from app.db import SessionLocal, get_db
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
from app.services.ba_fetch import BAFetchError
from app.services.search import (
    BAND_LABELS,
    calendar_month,
    date_count_map,
    date_counts,
    list_entries,
    profile_directions,
    ba_search_note,
    iter_search,
    run_search,
    today_iso,
)
from app.services.llm_errors import LlmError, compact_llm_error
from app.services.pdf_cv import compose_cv_pdf
from app.services.matching import fit_hue
from app.models import APPLICATION_STATUSES, STATUS_LABELS
from app.services.vacancy_status import (
    advance_vacancy,
    delete_vacancy,
    next_action_label,
    skip_vacancy,
    status_label,
    vacancy_status,
)
from app.services.profile import (
    get_or_create_profile,
    ingest_cv_file,
    remember_cv_upload,
    save_profile_block,
    saved_cv_upload,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
STATIC_CSS = Path(__file__).resolve().parent.parent / "static" / "app.css"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["period"] = format_period
templates.env.filters["md"] = render_markdown_html
templates.env.filters["fit_hue"] = fit_hue
templates.env.globals["vacancy_status"] = vacancy_status
templates.env.globals["status_label"] = status_label
templates.env.globals["next_action_label"] = next_action_label
templates.env.globals["band_label"] = lambda band: BAND_LABELS.get(band, band or "")


def css_href() -> str:
    try:
        stamp = int(STATIC_CSS.stat().st_mtime)
    except OSError:
        stamp = 0
    return f"/static/app.css?v={stamp}"


templates.env.globals["css_href"] = css_href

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
            "llm_enabled": settings.llm_enabled,
            "llm_provider_label": settings.llm_provider_label,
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
        "status": str(request.query_params.get("status") or "new") or "new",
        "filters": str(request.query_params.get("filters") or "") == "1",
        "month": str(request.query_params.get("month") or ""),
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
        status=params["status"],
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
            "calendar": calendar_month(
                month=params["month"],
                view=params["view"],
                day=params["day"] or today_iso(),
                start=params["start"],
                end=params["end"],
                counts=date_count_map(db),
            ),
            "view": params["view"],
            "day": params["day"] or today_iso(),
            "start": params["start"],
            "end": params["end"],
            "month": params["month"],
            "band": params["band"],
            "status": params["status"] if params["status"] in {"all", *APPLICATION_STATUSES} else "new",
            "filters_applied": params["filters"],
            "band_labels": BAND_LABELS,
            "status_labels": STATUS_LABELS,
            "application_statuses": APPLICATION_STATUSES,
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


def _search_stream():
    db = SessionLocal()
    try:
        yield json.dumps({"type": "start", "note": ba_search_note()}) + "\n"
        saved = 0
        for entry in iter_search(db):
            saved += 1
            html = templates.get_template("partials/search_card.html").render(entry=entry)
            yield json.dumps(
                {
                    "type": "card",
                    "html": html,
                    "saved": saved,
                    "status": vacancy_status(entry.job),
                }
            ) + "\n"
        note = ba_search_note()
        yield json.dumps(
            {
                "type": "done",
                "saved": saved,
                "note": note,
                "message": f"{note} {saved} search entr{'y' if saved == 1 else 'ies'} saved for today.",
                "date_counts": date_counts(db),
            }
        ) + "\n"
    except ValueError as exc:
        yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
    except NotImplementedError as exc:
        yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
    except BAFetchError as exc:
        yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
    finally:
        db.close()


@router.post("/search/run", response_class=HTMLResponse)
def search_run(request: Request, db: Session = Depends(get_db)):
    if "application/x-ndjson" in str(request.headers.get("accept") or ""):
        return StreamingResponse(
            _search_stream(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    try:
        saved, note = run_search(db)
        message = f"{note} {saved} search entr{'y' if saved == 1 else 'ies'} saved for today."
        errors: list[str] = []
    except ValueError as exc:
        message = ""
        errors = [str(exc)]
    except (NotImplementedError, BAFetchError) as exc:
        message = str(exc)
        errors = []
    if request.headers.get("HX-Request"):
        return _search_context(request, db, message=message, errors=errors)
    return RedirectResponse(url="/search", status_code=303)


def _normalize_status_filter(value: str) -> str:
    status = (value or "new").strip() or "new"
    if status in {"all", *APPLICATION_STATUSES}:
        return status
    return "new"


def _vacancy_action_payload(db: Session, job_id: int, filter_status: str, *, deleted: bool = False):
    if deleted:
        return {"ok": True, "deleted": True, "job_id": job_id, "hide": True, "cards": []}
    from sqlalchemy.orm import joinedload
    from app.models import Job, SearchEntry

    entries = (
        db.query(SearchEntry)
        .options(joinedload(SearchEntry.job).joinedload(Job.application))
        .filter(SearchEntry.job_id == job_id)
        .all()
    )
    if not entries:
        return {"ok": True, "deleted": True, "job_id": job_id, "hide": True, "cards": []}
    current = vacancy_status(entries[0].job)
    hide = filter_status != "all" and current != filter_status
    cards = []
    if not hide:
        for entry in entries:
            cards.append(
                {
                    "entry_id": entry.id,
                    "html": templates.get_template("partials/search_card.html").render(entry=entry),
                }
            )
    return {
        "ok": True,
        "deleted": False,
        "hide": hide,
        "job_id": job_id,
        "status": current,
        "cards": cards,
    }


@router.post("/search/vacancies/{job_id}/skip")
async def search_vacancy_skip(job_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    try:
        skip_vacancy(db, job_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(_vacancy_action_payload(db, job_id, _normalize_status_filter(str(form.get("status") or "new"))))


@router.post("/search/vacancies/{job_id}/advance")
async def search_vacancy_advance(job_id: int, request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    try:
        advance_vacancy(db, job_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(_vacancy_action_payload(db, job_id, _normalize_status_filter(str(form.get("status") or "new"))))


@router.post("/search/vacancies/{job_id}/delete")
async def search_vacancy_delete(job_id: int, request: Request, db: Session = Depends(get_db)):
    try:
        delete_vacancy(db, job_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(_vacancy_action_payload(db, job_id, "new", deleted=True))
