from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import IS_VERCEL, TAILORED_DIR
from app.database import Database
from app.models import CandidateProfile, JobRecord
from app.services.applier import apply_to_job
from app.services.gemini_service import GeminiService
from app.services.resume_pdf import render_resume_pdf
from app.services.sources import fetch_all_jobs, passes_prefilter


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", value or "").strip("_")
    return cleaned[:50] or "job"


async def tailor_single_job(
    db: Database,
    profile: CandidateProfile,
    job: JobRecord,
    gemini: GeminiService,
    user_id: int = 1,
) -> JobRecord:
    """Tailor resume for a single job and generate a dedicated tailored PDF."""
    package = await asyncio.to_thread(gemini.tailor_for_job, profile, job)
    filename = f"resume_u{user_id}_{job.id}_{_slugify(job.company)}_{_slugify(job.title)}.pdf"
    pdf_path = TAILORED_DIR / filename
    await asyncio.to_thread(render_resume_pdf, package.tailored_resume, pdf_path)

    updated = db.update_job(
        job.id,  # type: ignore[arg-type]
        user_id=user_id,
        status="tailored" if job.status in ("discovered", "matched", "tailored") else job.status,
        tailored_resume_path=str(pdf_path),
        tailored_summary=package.tailored_summary,
        cover_letter=package.cover_letter,
    )
    assert updated is not None
    return updated


class PipelineCancelled(Exception):
    """Raised when the user requests stopping an active pipeline run."""


async def run_full_pipeline(
    db: Database,
    auto_apply_override: Optional[bool] = None,
    max_applications_override: Optional[int] = None,
    min_match_score_override: Optional[int] = None,
    dry_run: bool = False,
    cancel_event: Optional[asyncio.Event] = None,
    user_id: int = 1,
) -> int:
    """Execute end-to-end job discovery, scoring, resume tailoring, and auto-application."""
    run_id = db.create_run(user_id=user_id)
    logs: list[str] = []
    inserted = 0
    matched_count = 0
    tailored_count = 0
    applied_count = 0
    manual_count = 0

    def log(msg: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        logs.append(f"[{stamp}] {msg}")
        db.update_run(run_id, user_id=user_id, logs=logs)

    def check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PipelineCancelled("Stopped by user.")

    try:
        profile = db.get_profile(user_id=user_id)
        if not profile.master_resume_text:
            raise ValueError("No master PDF resume uploaded yet. Please upload your PDF resume first.")

        check_cancelled()
        gemini = GeminiService(api_key=profile.gemini_api_key, model=profile.gemini_model)
        if not profile.structured_resume:
            log("Parsing uploaded master PDF resume with Gemini...")
            parsed = await asyncio.to_thread(gemini.parse_resume, profile.master_resume_text)
            profile.structured_resume = parsed
            profile.full_name = profile.full_name or parsed.full_name
            profile.email = profile.email or parsed.email
            profile.phone = profile.phone or parsed.phone
            profile.linkedin_url = profile.linkedin_url or parsed.linkedin_url
            profile.github_url = profile.github_url or parsed.github_url
            profile.portfolio_url = profile.portfolio_url or parsed.portfolio_url
            db.save_profile(profile, user_id=user_id)
            log(f"Parsed master resume for {parsed.full_name or 'candidate'}.")

        check_cancelled()
        auto_apply = profile.auto_apply_enabled if auto_apply_override is None else auto_apply_override
        max_apps = max_applications_override if max_applications_override is not None else profile.max_applications_per_run
        min_score = min_match_score_override if min_match_score_override is not None else profile.min_match_score

        log("Fetching latest jobs concurrently across configured sources...")
        # Detect whether fetch_all_jobs supports log_cb (for tests that monkeypatch it with 1 arg)
        try:
            fetch_coro = fetch_all_jobs(profile, log_cb=log)
        except TypeError:
            fetch_coro = fetch_all_jobs(profile)

        fetch_task = asyncio.create_task(fetch_coro)
        if cancel_event is not None:
            cancel_wait = asyncio.create_task(cancel_event.wait())
            done, _ = await asyncio.wait(
                {fetch_task, cancel_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_wait in done and not fetch_task.done():
                fetch_task.cancel()
                try:
                    await fetch_task
                except BaseException:
                    pass
                raise PipelineCancelled("Stopped by user during job fetch.")
            cancel_wait.cancel()
        fetched_jobs, source_logs = await fetch_task
        # Append only logs not already emitted via log_cb
        existing_tail = set(logs)
        for s_log in source_logs:
            stamped_check = s_log
            if not any(stamped_check in entry for entry in existing_tail):
                log(s_log)

        inserted, skipped = db.upsert_jobs(fetched_jobs, user_id=user_id)
        log(f"Saved {inserted} new jobs ({skipped} already in database).")
        db.update_run(run_id, user_id=user_id, fetched_count=inserted)

        # Fast local pre-filter across discovered jobs first (in milliseconds)
        discovered = db.list_jobs(status="discovered", limit=200, user_id=user_id)
        to_score: list[JobRecord] = []
        prefiltered_out = 0
        for job in discovered:
            if db.is_already_applied(job, user_id=user_id):
                db.update_job(
                    job.id,  # type: ignore[arg-type]
                    user_id=user_id,
                    status="filtered_out",
                    match_reason="Duplicate of an already-applied job.",
                )
                prefiltered_out += 1
                continue
            ok, reason = passes_prefilter(job, profile)
            if not ok:
                db.update_job(job.id, user_id=user_id, status="filtered_out", match_reason=reason)  # type: ignore[arg-type]
                prefiltered_out += 1
            else:
                to_score.append(job)

        score_batch = to_score[:12] if IS_VERCEL else to_score[:30]
        log(
            f"Pre-filter kept {len(to_score)} relevant jobs (filtered out {prefiltered_out}); "
            f"scoring top {len(score_batch)} with Gemini..."
        )

        score_sem = asyncio.Semaphore(3)

        async def _score_one(job: JobRecord) -> None:
            nonlocal matched_count
            check_cancelled()
            async with score_sem:
                check_cancelled()
                try:
                    match = await asyncio.to_thread(gemini.score_job, profile, job)
                    new_status = "matched" if match.match_score >= min_score else "filtered_out"
                    db.update_job(
                        job.id,  # type: ignore[arg-type]
                        user_id=user_id,
                        match_score=match.match_score,
                        match_reason=match.match_reason,
                        matched_skills=match.matched_skills,
                        missing_skills=match.missing_skills,
                        status=new_status,
                    )
                    if new_status == "matched":
                        matched_count += 1
                        db.update_run(run_id, user_id=user_id, matched_count=matched_count)
                        log(f"Matched ({match.match_score}%): {job.title} @ {job.company}")
                except PipelineCancelled:
                    raise
                except Exception as exc:
                    log(f"Scoring error for {job.title} @ {job.company}: {exc}")

        await asyncio.gather(*(_score_one(j) for j in score_batch))
        db.update_run(run_id, user_id=user_id, matched_count=matched_count)

        # Tailor resumes for top matched jobs
        tailor_limit = min(max(max_apps, 5), 5) if IS_VERCEL else max(max_apps, 10)
        to_tailor = db.list_jobs(status="matched", limit=tailor_limit, user_id=user_id)
        for job in to_tailor:
            check_cancelled()
            try:
                updated = await tailor_single_job(db, profile, job, gemini, user_id=user_id)
                tailored_count += 1
                log(f"Tailored PDF ready: {updated.title} @ {updated.company}")
                await asyncio.sleep(0.4)
            except Exception as exc:
                log(f"Tailoring error for {job.title}: {exc}")

        db.update_run(run_id, user_id=user_id, tailored_count=tailored_count)

        if IS_VERCEL and (auto_apply or dry_run):
            log("Vercel serverless mode: Playwright desktop auto-apply is skipped. Tailored PDFs are ready for download and manual 1-click apply.")
        elif auto_apply or dry_run:
            candidates = db.list_jobs(status="tailored", limit=max_apps, user_id=user_id)
            mode_label = "DRY RUN" if dry_run else "FULL AUTO APPLY"
            log(f"Starting {mode_label} for up to {max_apps} tailored jobs ({len(candidates)} queued)...")

            for job in candidates[:max_apps]:
                check_cancelled()
                if db.is_already_applied(job, user_id=user_id):
                    db.update_job(
                        job.id,  # type: ignore[arg-type]
                        user_id=user_id,
                        status="filtered_out",
                        match_reason="Duplicate of an already-applied job.",
                    )
                    log(f"Skipped duplicate of already-applied job: {job.title} @ {job.company}")
                    continue
                pdf_path = Path(job.tailored_resume_path)
                if not pdf_path.exists():
                    log(f"Skipping {job.title} — tailored PDF missing.")
                    continue
                result = await apply_to_job(profile, job, pdf_path, gemini, dry_run=dry_run)
                db.update_job(
                    job.id,  # type: ignore[arg-type]
                    user_id=user_id,
                    status=result.status,
                    application_notes=result.notes,
                    screenshot_path=result.screenshot_path,
                )
                if result.status == "applied":
                    applied_count += 1
                    log(f"APPLIED: {job.title} @ {job.company}")
                elif result.status == "needs_manual_action":
                    manual_count += 1
                    log(f"NEEDS MANUAL ACTION: {job.title} @ {job.company} — {result.notes}")
                elif result.status == "tailored":
                    log(f"DRY RUN OK: {job.title} @ {job.company} — {result.notes}")
                else:
                    log(f"FAILED: {job.title} @ {job.company} — {result.notes}")
        else:
            log("Auto-apply is disabled; jobs stopped at 'tailored' stage.")

        db.update_run(
            run_id,
            user_id=user_id,
            status="completed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            applied_count=applied_count,
            manual_action_count=manual_count,
            logs=logs,
        )
        log(f"Run finished: fetched={inserted}, matched={matched_count}, tailored={tailored_count}, applied={applied_count}, manual={manual_count}.")
        return run_id
    except (PipelineCancelled, asyncio.CancelledError) as exc:
        log(f"Run stopped by user ({exc or 'cancelled'}).")
        db.update_run(
            run_id,
            user_id=user_id,
            status="stopped",
            finished_at=datetime.now(timezone.utc).isoformat(),
            fetched_count=inserted,
            matched_count=matched_count,
            tailored_count=tailored_count,
            applied_count=applied_count,
            manual_action_count=manual_count,
            logs=logs,
        )
        return run_id
    except Exception as exc:
        log(f"Run failed: {exc}")
        db.update_run(
            run_id,
            user_id=user_id,
            status="failed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            error=str(exc),
            logs=logs,
        )
        return run_id
