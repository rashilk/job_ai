from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    hash_password,
    normalize_email,
    verify_password,
    verify_session_token,
)
from app.config import BASE_DIR, IS_VERCEL, SCREENSHOTS_DIR, TAILORED_DIR, UPLOADS_DIR, get_gemini_api_key
from app.database import Database
from app.models import (
    ApiResponse,
    ApplySingleRequest,
    AtsAnalyzeRequest,
    AtsBuildPdfRequest,
    CandidateProfile,
    CoverLetterPdfRequest,
    CoverLetterRequest,
    CoverLetterSaveRequest,
    DeleteJobsRequest,
    JobCoverLetterOptions,
    JobRecord,
    LoginRequest,
    ManualJobRequest,
    RegisterRequest,
    RunRequest,
)
from app.services.applier import apply_to_job
from app.services.gemini_service import GeminiService
from app.services.pdf_parser import extract_text_from_pdf
from app.services.pipeline import run_full_pipeline, tailor_single_job
from app.services.portals import close_login_browser, is_playwright_available, launch_login_browser
from app.services.resume_pdf import render_cover_letter_pdf, render_resume_pdf

STATIC_DIR = BASE_DIR / "app" / "static"

app = FastAPI(title="Job AI — Automated Job Finder, Tailoring & Apply")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

db = Database()
try:
    db.stop_stale_runs()
except Exception:
    pass
_user_run_locks: dict[int, asyncio.Lock] = {}
_user_cancel_events: dict[int, asyncio.Event] = {}
_user_run_tasks: dict[int, asyncio.Task[None]] = {}


def _get_run_lock(user_id: int) -> asyncio.Lock:
    lock = _user_run_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _user_run_locks[user_id] = lock
    return lock


def _get_cancel_event(user_id: int) -> asyncio.Event:
    ev = _user_cancel_events.get(user_id)
    if ev is None:
        ev = asyncio.Event()
        _user_cancel_events[user_id] = ev
    return ev


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(user["id"]),
        "email": user["email"],
        "full_name": user.get("full_name") or "",
    }


def _get_optional_user(request: Request) -> Optional[dict[str, Any]]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    claims = verify_session_token(token)
    if not claims:
        return None
    user = db.get_user_by_id(int(claims["uid"]))
    return _public_user(user) if user else None


def get_current_user(request: Request) -> dict[str, Any]:
    user = _get_optional_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in first.")
    return user


def _set_session_cookie(response: Response, user: dict[str, Any]) -> None:
    token = create_session_token(int(user["id"]), str(user["email"]))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=IS_VERCEL,
        path="/",
    )


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse(
            "<h1>Job AI</h1><p>Static UI files not bundled at app/static/index.html.</p>",
            status_code=500,
        )
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/env")
async def environment_info() -> dict[str, Any]:
    backend = "postgres" if db.is_pg else ("supabase" if db.is_supabase else "sqlite")
    return {
        "vercel": IS_VERCEL,
        "persistent_db": (not IS_VERCEL) or db.is_pg or db.is_supabase,
        "db_backend": backend,
        "db_error": db.db_error or db.pg_error,
        "browser_auto_apply": is_playwright_available(),
        "has_server_gemini": bool(get_gemini_api_key()),
    }


@app.get("/api/auth/me")
async def auth_me(request: Request) -> dict[str, Any]:
    user = _get_optional_user(request)
    return {"authenticated": bool(user), "user": user}


@app.post("/api/auth/register")
async def auth_register(req: RegisterRequest, response: Response) -> ApiResponse:
    email = normalize_email(req.email)
    if "@" not in email or "." not in email.split("@", 1)[-1]:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(req.password or "") < 4:
        raise HTTPException(status_code=400, detail="Password must be at least 4 characters.")
    try:
        created = db.create_user(email=email, full_name=req.full_name.strip(), password_hash=hash_password(req.password))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    pub = _public_user(created)
    _set_session_cookie(response, pub)
    return ApiResponse(ok=True, message=f"Welcome, {pub['full_name'] or pub['email']}!", data={"user": pub})


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, response: Response) -> ApiResponse:
    email = normalize_email(req.email)
    user = db.get_user_by_email(email)
    if not user or not verify_password(req.password or "", user.get("password_hash", "")):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    pub = _public_user(user)
    _set_session_cookie(response, pub)
    return ApiResponse(ok=True, message=f"Signed in as {pub['email']}.", data={"user": pub})


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> ApiResponse:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return ApiResponse(ok=True, message="Signed out.")


@app.get("/api/profile")
async def get_profile(user: dict[str, Any] = Depends(get_current_user)) -> CandidateProfile:
    profile = db.get_profile(user_id=int(user["id"]))
    safe_copy = profile.model_copy(deep=True)
    if safe_copy.gemini_api_key:
        safe_copy.gemini_api_key = "__CONFIGURED__"
    if safe_copy.serpapi_api_key:
        safe_copy.serpapi_api_key = "__CONFIGURED__"
    if safe_copy.jsearch_api_key:
        safe_copy.jsearch_api_key = "__CONFIGURED__"
    return safe_copy


@app.put("/api/profile")
async def update_profile(incoming: CandidateProfile, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    existing = db.get_profile(user_id=uid)
    if incoming.gemini_api_key == "__CONFIGURED__":
        incoming.gemini_api_key = existing.gemini_api_key
    if incoming.serpapi_api_key == "__CONFIGURED__":
        incoming.serpapi_api_key = existing.serpapi_api_key
    if incoming.jsearch_api_key == "__CONFIGURED__":
        incoming.jsearch_api_key = existing.jsearch_api_key
    # Preserve uploaded resume fields unless explicitly cleared
    if not incoming.master_resume_text and existing.master_resume_text:
        incoming.master_resume_text = existing.master_resume_text
    if not incoming.master_resume_path and existing.master_resume_path:
        incoming.master_resume_path = existing.master_resume_path
    if incoming.structured_resume is None and existing.structured_resume is not None:
        incoming.structured_resume = existing.structured_resume

    db.save_profile(incoming, user_id=uid)
    return ApiResponse(ok=True, message="Profile and preferences saved.")


@app.post("/api/resume/upload")
async def upload_resume(file: UploadFile = File(...), user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a PDF file (.pdf).")

    dest = UPLOADS_DIR / f"master_resume_u{uid}.pdf"
    content = await file.read()
    dest.write_bytes(content)

    raw_text = extract_text_from_pdf(dest)
    if not raw_text:
        raise HTTPException(
            status_code=400,
            detail="Could not extract readable text from this PDF. Make sure it is not a scanned image-only PDF.",
        )

    profile = db.get_profile(user_id=uid)
    profile.master_resume_path = str(dest)
    profile.master_resume_text = raw_text

    parsed_ok = False
    parse_note = "Uploaded PDF and extracted text."
    try:
        gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
        parsed = await asyncio.to_thread(gemini.parse_resume, raw_text)
        profile.structured_resume = parsed
        profile.full_name = profile.full_name or parsed.full_name
        profile.email = profile.email or parsed.email
        profile.phone = profile.phone or parsed.phone
        profile.linkedin_url = profile.linkedin_url or parsed.linkedin_url
        profile.github_url = profile.github_url or parsed.github_url
        profile.portfolio_url = profile.portfolio_url or parsed.portfolio_url
        parsed_ok = True
        parse_note = f"Uploaded PDF and parsed resume via Gemini ({len(parsed.skills)} skills, {len(parsed.experience)} roles)."
    except Exception as exc:
        parse_note = f"PDF uploaded & text extracted, but Gemini parsing skipped/failed: {exc}"

    db.save_profile(profile, user_id=uid)
    return ApiResponse(
        ok=True,
        message=parse_note,
        data={
            "parsed": parsed_ok,
            "text_length": len(raw_text),
            "structured_resume": profile.structured_resume.model_dump() if profile.structured_resume else None,
        },
    )


@app.get("/api/stats")
async def get_stats(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, int]:
    return db.get_stats(user_id=int(user["id"]))


@app.get("/api/jobs")
async def list_jobs(status: Optional[str] = "all", limit: int = 200, user: dict[str, Any] = Depends(get_current_user)):
    return db.list_jobs(status=status, limit=limit, user_id=int(user["id"]))


@app.post("/api/jobs/delete-bulk")
async def delete_jobs_bulk(req: DeleteJobsRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    deleted = db.delete_jobs(req.job_ids, user_id=int(user["id"]))
    return ApiResponse(
        ok=True,
        message=f"Deleted {deleted} non-applied selected job(s). Applied jobs are preserved.",
        data={"deleted": deleted},
    )


@app.delete("/api/jobs")
async def delete_all_jobs(user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    deleted = db.delete_all_jobs(user_id=int(user["id"]))
    return ApiResponse(
        ok=True,
        message=f"Deleted {deleted} non-applied job(s). Applied jobs were preserved.",
        data={"deleted": deleted},
    )


@app.post("/api/jobs/manual")
async def add_manual_job(req: ManualJobRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    import hashlib

    uid = int(user["id"])
    ext_id = hashlib.sha1(req.url.strip().encode("utf-8")).hexdigest()[:24]
    job = JobRecord(
        external_id=ext_id,
        source=req.source.strip() or "naukrigulf",
        title=req.title.strip(),
        company=req.company.strip(),
        location=req.location.strip() or "UAE",
        remote="remote" in (req.location + " " + req.title).lower(),
        url=req.url.strip(),
        apply_url=req.url.strip(),
        description=req.description.strip() or f"{req.title} at {req.company} ({req.location})",
    )
    db.upsert_jobs([job], user_id=uid)
    saved = next((j for j in db.list_jobs(limit=50, user_id=uid) if j.external_id == ext_id and j.source == job.source), None)
    if saved and req.auto_tailor:
        profile = db.get_profile(user_id=uid)
        if profile.master_resume_text and (profile.gemini_api_key or get_gemini_api_key()):
            gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
            try:
                match = await asyncio.to_thread(gemini.score_job, profile, saved)
                db.update_job(
                    saved.id,  # type: ignore[arg-type]
                    user_id=uid,
                    match_score=match.match_score,
                    match_reason=match.match_reason,
                    matched_skills=match.matched_skills,
                    missing_skills=match.missing_skills,
                    status="matched",
                )
                saved = await tailor_single_job(db, profile, db.get_job(saved.id, user_id=uid) or saved, gemini, user_id=uid)
            except Exception as exc:
                return ApiResponse(ok=True, message=f"Job saved, but Gemini tailor warning: {exc}", data=saved.model_dump())
    return ApiResponse(ok=True, message="Job added and tailored.", data=saved.model_dump() if saved else None)


@app.post("/api/jobs/{job_id}/tailor")
async def tailor_job_endpoint(job_id: int, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    profile = db.get_profile(user_id=uid)
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload a master PDF resume first.")

    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        updated = await tailor_single_job(db, profile, job, gemini, user_id=uid)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tailoring failed: {exc}")
    return ApiResponse(ok=True, message="Tailored PDF generated.", data=updated.model_dump())


@app.post("/api/jobs/{job_id}/apply")
async def apply_job_endpoint(job_id: int, req: ApplySingleRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    profile = db.get_profile(user_id=uid)
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload a master PDF resume first.")

    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        if not job.tailored_resume_path or not Path(job.tailored_resume_path).exists():
            job = await tailor_single_job(db, profile, job, gemini, user_id=uid)
        result = await apply_to_job(profile, job, Path(job.tailored_resume_path), gemini, dry_run=req.dry_run)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Apply failed: {exc}")
    updated = db.update_job(
        job_id,
        user_id=uid,
        status=result.status,
        application_notes=result.notes,
        screenshot_path=result.screenshot_path,
    )
    return ApiResponse(ok=True, message=result.notes, data=updated.model_dump() if updated else None)


@app.post("/api/jobs/{job_id}/mark-applied")
async def mark_job_applied(job_id: int, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    updated = db.update_job(job_id, user_id=uid, status="applied", application_notes="Marked as applied manually by user.")
    return ApiResponse(ok=True, message="Marked as applied.", data=updated.model_dump() if updated else None)


@app.get("/api/jobs/{job_id}/resume-pdf")
async def download_tailored_pdf(job_id: int, user: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    pdf_path = Path(job.tailored_resume_path) if job.tailored_resume_path else Path("")
    if not job.tailored_resume_path or not pdf_path.exists():
        profile = db.get_profile(user_id=uid)
        if not profile.master_resume_text or not (profile.gemini_api_key or get_gemini_api_key()):
            raise HTTPException(status_code=404, detail="Tailored resume not generated yet.")
        gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
        job = await tailor_single_job(db, profile, job, gemini, user_id=uid)
        pdf_path = Path(job.tailored_resume_path)
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Tailored PDF file missing on disk.")
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=pdf_path.name)


@app.post("/api/jobs/{job_id}/cover-letter")
async def generate_job_cover_letter(
    job_id: int,
    req: Optional[JobCoverLetterOptions] = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> ApiResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    profile = db.get_profile(user_id=uid)
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload a master PDF resume first.")

    opts = req or JobCoverLetterOptions()
    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        generated = await asyncio.to_thread(
            gemini.generate_cover_letter,
            profile,
            job.title,
            job.company,
            job.location,
            job.description,
            opts.tone,
            opts.extra_notes,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cover letter generation failed: {exc}")

    updated = db.update_job(job_id, user_id=uid, cover_letter=generated.cover_letter)
    return ApiResponse(
        ok=True,
        message="Cover letter generated from job description.",
        data={
            "job": updated.model_dump() if updated else None,
            "subject": generated.subject,
            "cover_letter": generated.cover_letter,
            "key_highlights": generated.key_highlights,
        },
    )


@app.put("/api/jobs/{job_id}/cover-letter")
async def save_job_cover_letter(
    job_id: int,
    req: CoverLetterSaveRequest,
    user: dict[str, Any] = Depends(get_current_user),
) -> ApiResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    updated = db.update_job(job_id, user_id=uid, cover_letter=req.cover_letter.strip())
    return ApiResponse(ok=True, message="Cover letter saved.", data=updated.model_dump() if updated else None)


@app.get("/api/jobs/{job_id}/cover-letter-pdf")
async def download_job_cover_letter_pdf(job_id: int, user: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    uid = int(user["id"])
    job = db.get_job(job_id, user_id=uid)
    if not job or not job.cover_letter:
        raise HTTPException(status_code=404, detail="Cover letter not generated yet for this job.")
    profile = db.get_profile(user_id=uid)
    pdf_path = TAILORED_DIR / f"cover_letter_u{uid}_{job.id}.pdf"
    await asyncio.to_thread(render_cover_letter_pdf, profile, job.cover_letter, job.title, job.company, pdf_path)
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=pdf_path.name)


@app.post("/api/cover-letter/generate")
async def generate_standalone_cover_letter(req: CoverLetterRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    if not req.description.strip():
        raise HTTPException(status_code=400, detail="Paste a Job Description first.")
    profile = db.get_profile(user_id=int(user["id"]))
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload your master PDF resume first.")

    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        generated = await asyncio.to_thread(
            gemini.generate_cover_letter,
            profile,
            req.title.strip(),
            req.company.strip(),
            req.location.strip(),
            req.description.strip(),
            req.tone.strip() or "professional",
            req.extra_notes.strip(),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cover letter generation failed: {exc}")

    return ApiResponse(
        ok=True,
        message="Cover letter generated.",
        data=generated.model_dump(),
    )


@app.post("/api/cover-letter/pdf")
async def export_standalone_cover_letter_pdf(req: CoverLetterPdfRequest, user: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    if not req.cover_letter.strip():
        raise HTTPException(status_code=400, detail="Cover letter text is empty.")
    uid = int(user["id"])
    profile = db.get_profile(user_id=uid)
    pdf_path = TAILORED_DIR / f"cover_letter_custom_u{uid}.pdf"
    await asyncio.to_thread(
        render_cover_letter_pdf,
        profile,
        req.cover_letter.strip(),
        req.title.strip() or "Target Role",
        req.company.strip(),
        pdf_path,
    )
    return FileResponse(str(pdf_path), media_type="application/pdf", filename="cover_letter.pdf")


@app.post("/api/ats/analyze")
async def analyze_ats_gaps_endpoint(req: AtsAnalyzeRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    if not req.description.strip():
        raise HTTPException(status_code=400, detail="Paste a Job Description first.")
    profile = db.get_profile(user_id=int(user["id"]))
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload your master PDF resume first.")

    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        analysis = await asyncio.to_thread(
            gemini.analyze_ats_gaps,
            profile,
            req.title.strip(),
            req.company.strip(),
            req.description.strip(),
        )
    except Exception as exc:
        print(f"[ATS ANALYZE ERROR] {exc}", flush=True)
        code = 503 if GeminiService._is_transient_error(exc) else 500
        raise HTTPException(status_code=code, detail=f"ATS gap analysis failed: {exc}")

    return ApiResponse(ok=True, message="ATS gap analysis complete.", data=analysis.model_dump())


@app.post("/api/ats/build-pdf")
async def build_ats_resume_endpoint(req: AtsBuildPdfRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    import re

    uid = int(user["id"])
    if not req.description.strip():
        raise HTTPException(status_code=400, detail="Paste a Job Description first.")
    profile = db.get_profile(user_id=uid)
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Upload your master PDF resume first.")

    gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
    try:
        built = await asyncio.to_thread(
            gemini.build_ats_resume_with_points,
            profile,
            req.title.strip(),
            req.company.strip(),
            req.description.strip(),
            [s.strip() for s in req.approved_skills if s.strip()],
            [b.strip() for b in req.approved_bullets if b.strip()],
            req.extra_notes.strip(),
        )
        slug_co = re.sub(r"[^a-zA-Z0-9_-]+", "_", req.company or "custom").strip("_")[:30] or "custom"
        slug_role = re.sub(r"[^a-zA-Z0-9_-]+", "_", req.title or "ats").strip("_")[:30] or "ats"
        prefix = f"ats_{req.job_id}" if req.job_id else "ats_custom"
        filename = f"{prefix}_u{uid}_{slug_co}_{slug_role}.pdf"
        pdf_path = TAILORED_DIR / filename
        await asyncio.to_thread(render_resume_pdf, built.ats_resume, pdf_path)

        if req.job_id:
            existing_job = db.get_job(req.job_id, user_id=uid)
            if existing_job:
                db.update_job(
                    req.job_id,
                    user_id=uid,
                    tailored_resume_path=str(pdf_path),
                    match_score=built.final_ats_score,
                    tailored_summary="; ".join(built.changes_made[:3]),
                    status="tailored" if existing_job.status in ("discovered", "matched", "tailored", "filtered_out") else existing_job.status,
                )
    except Exception as exc:
        print(f"[ATS BUILD ERROR] {exc}", flush=True)
        code = 503 if GeminiService._is_transient_error(exc) else 500
        raise HTTPException(status_code=code, detail=f"ATS resume build failed: {exc}")

    return ApiResponse(
        ok=True,
        message=f"ATS Resume PDF built (Updated ATS Score: {built.final_ats_score}%).",
        data={
            "final_ats_score": built.final_ats_score,
            "changes_made": built.changes_made,
            "ats_resume": built.ats_resume.model_dump(),
            "pdf_url": f"/api/ats/pdf/{filename}",
            "filename": filename,
        },
    )


@app.get("/api/ats/pdf/{filename}")
async def download_ats_pdf(filename: str, user: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    uid = int(user["id"])
    safe_name = Path(filename).name
    if f"_u{uid}_" not in safe_name:
        raise HTTPException(status_code=403, detail="Access denied.")
    pdf_path = TAILORED_DIR / safe_name
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="ATS PDF not found.")
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=safe_name)


@app.get("/api/jobs/{job_id}/screenshot")
async def view_screenshot(job_id: int, user: dict[str, Any] = Depends(get_current_user)) -> FileResponse:
    job = db.get_job(job_id, user_id=int(user["id"]))
    if not job or not job.screenshot_path:
        raise HTTPException(status_code=404, detail="No screenshot captured for this job.")
    shot_path = Path(job.screenshot_path)
    if not shot_path.exists():
        raise HTTPException(status_code=404, detail="Screenshot file missing.")
    return FileResponse(str(shot_path), media_type="image/png")


async def _background_run(req: RunRequest, user_id: int = 1) -> None:
    async with _get_run_lock(user_id):
        await run_full_pipeline(
            db,
            auto_apply_override=req.auto_apply,
            max_applications_override=req.max_applications,
            min_match_score_override=req.min_match_score,
            dry_run=req.dry_run,
            cancel_event=_get_cancel_event(user_id),
            user_id=user_id,
        )


@app.post("/api/runs")
async def start_run(req: RunRequest, user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    lock = _get_run_lock(uid)
    active_task = _user_run_tasks.get(uid)
    if lock.locked() or (active_task is not None and not active_task.done()):
        raise HTTPException(status_code=409, detail="A job run is already in progress.")
    profile = db.get_profile(user_id=uid)
    if not profile.master_resume_text:
        raise HTTPException(status_code=400, detail="Please upload your master PDF resume before running.")
    if not (profile.gemini_api_key or get_gemini_api_key()):
        raise HTTPException(
            status_code=400,
            detail="Gemini API key is missing. Go to 'Sources & Rules', paste your Gemini API key, and click 'Save Settings'.",
        )
    _get_cancel_event(uid).clear()
    if IS_VERCEL:
        await _background_run(req, user_id=uid)
        runs = db.list_runs(limit=1, user_id=uid)
        latest = runs[0] if runs else {}
        return ApiResponse(
            ok=True,
            message=f"Vercel run {latest.get('status', 'completed')}: fetched={latest.get('fetched_count', 0)}, matched={latest.get('matched_count', 0)}, tailored={latest.get('tailored_count', 0)}.",
            data=latest,
        )
    _user_run_tasks[uid] = asyncio.create_task(_background_run(req, user_id=uid))
    return ApiResponse(ok=True, message="Pipeline run started.")


@app.post("/api/runs/stop")
async def stop_run(user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    uid = int(user["id"])
    lock = _get_run_lock(uid)
    active_task = _user_run_tasks.get(uid)
    if not lock.locked() and (active_task is None or active_task.done()):
        return ApiResponse(ok=True, message="No active run is currently running.")
    _get_cancel_event(uid).set()
    return ApiResponse(ok=True, message="Stop signal sent. Waiting for current step to finish cleanly...")


@app.get("/api/runs")
async def list_runs(limit: int = 10, user: dict[str, Any] = Depends(get_current_user)):
    return db.list_runs(limit=limit, user_id=int(user["id"]))


@app.delete("/api/runs")
async def clear_runs(user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    deleted = db.clear_runs(user_id=int(user["id"]))
    return ApiResponse(ok=True, message=f"Cleared {deleted} completed/failed run log(s).", data={"deleted": deleted})


@app.post("/api/browser/login")
async def open_login_browser(user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    try:
        msg = await launch_login_browser()
        return ApiResponse(ok=True, message=msg)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/browser/close")
async def close_login_browser_endpoint(user: dict[str, Any] = Depends(get_current_user)) -> ApiResponse:
    await close_login_browser()
    return ApiResponse(ok=True, message="Login browser closed.")
