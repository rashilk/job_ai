from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.config import IS_VERCEL, SCREENSHOTS_DIR
from app.models import CandidateProfile, JobRecord
from app.services.gemini_service import GeminiService
from app.services.portals import detect_page_blocker, is_playwright_available, persistent_browser_context
from app.services.sources import detect_ats_platform

if TYPE_CHECKING:
    from playwright.async_api import Page
else:
    Page = Any


@dataclass
class ApplyResult:
    status: str  # "applied", "needs_manual_action", "failed", "tailored"
    notes: str
    screenshot_path: str = ""


def _split_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return ("", "")
    if len(parts) == 1:
        return (parts[0], "")
    return (parts[0], " ".join(parts[1:]))


async def _detect_anti_bot_or_login(page: Page) -> str:
    """
    Detect CAPTCHAs, verification challenges, or mandatory login walls.
    We NEVER bypass these — if detected, we pause and hand off to the user.
    """
    content = (await page.content()).lower()
    url_lower = page.url.lower()
    return detect_page_blocker(content, url_lower)


async def _fill_if_present(page: Page, selectors: list[str], value: str) -> bool:
    if not value:
        return False
    for sel in selectors:
        try:
            locator = page.locator(sel).first
            if await locator.count() > 0 and await locator.is_visible():
                await locator.fill(value)
                return True
        except Exception:
            continue
    return False


async def _upload_if_present(page: Page, selectors: list[str], file_path: Path) -> bool:
    if not file_path.exists():
        return False
    for sel in selectors:
        try:
            locator = page.locator(sel).first
            if await locator.count() > 0:
                await locator.set_input_files(str(file_path))
                return True
        except Exception:
            continue
    return False


async def _collect_custom_questions(page: Page) -> list[dict[str, Any]]:
    """Extract visible unanswered text/textarea/select questions from an ATS form."""
    questions: list[dict[str, Any]] = []
    try:
        fields = await page.evaluate(
            """() => {
                const results = [];
                const inputs = document.querySelectorAll('input[type="text"], input[type="url"], input[type="number"], textarea, select');
                let idx = 0;
                for (const el of inputs) {
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden' || el.disabled) continue;
                    if (el.value && el.value.trim().length > 0 && el.tagName !== 'SELECT') continue;
                    const name = el.getAttribute('name') || '';
                    const id = el.getAttribute('id') || '';
                    const labelEl = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : el.closest('label, .field, .application-question');
                    const label = (labelEl ? labelEl.innerText : '') || el.getAttribute('placeholder') || name;
                    if (!label || !label.trim()) continue;
                    const lower = label.toLowerCase();
                    if (['first name', 'last name', 'full name', 'email', 'phone'].some(k => lower.includes(k))) continue;
                    let options = [];
                    if (el.tagName === 'SELECT') {
                        options = Array.from(el.options).map(o => o.text.trim()).filter(Boolean);
                    }
                    const fid = id || name || `q_${idx++}`;
                    el.setAttribute('data-jobai-fid', fid);
                    results.push({
                        field_id: fid,
                        label: label.trim().slice(0, 300),
                        tag: el.tagName.toLowerCase(),
                        options: options.slice(0, 25),
                    });
                }
                return results.slice(0, 20);
            }"""
        )
        if isinstance(fields, list):
            questions = fields
    except Exception:
        pass
    return questions


async def _apply_custom_answers(page: Page, answers: dict[str, str]) -> None:
    for fid, answer in answers.items():
        if not answer:
            continue
        try:
            el = page.locator(f'[data-jobai-fid="{fid}"]').first
            if await el.count() == 0:
                continue
            tag = await el.evaluate("e => e.tagName.toLowerCase()")
            if tag == "select":
                await el.select_option(label=answer)
            else:
                await el.fill(answer)
        except Exception:
            continue


async def _apply_greenhouse(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    first, last = _split_name(profile.full_name)
    await _fill_if_present(page, ['input[name="first_name"]', '#first_name', 'input[autocomplete="given-name"]'], first)
    await _fill_if_present(page, ['input[name="last_name"]', '#last_name', 'input[autocomplete="family-name"]'], last)
    await _fill_if_present(page, ['input[name="email"]', '#email', 'input[type="email"]'], profile.email)
    await _fill_if_present(page, ['input[name="phone"]', '#phone', 'input[type="tel"]'], profile.phone)
    await _fill_if_present(page, ['input[id*="location" i]', 'input[name*="location" i]'], profile.location)

    uploaded = await _upload_if_present(
        page,
        ['input[type="file"][name*="resume" i]', 'input[type="file"]#resume', 'input[type="file"]'],
        resume_pdf,
    )

    await _fill_if_present(page, ['input[aria-label*="LinkedIn" i]', 'input[name*="linkedin" i]'], profile.linkedin_url)
    await _fill_if_present(page, ['input[aria-label*="GitHub" i]', 'input[name*="github" i]'], profile.github_url)
    await _fill_if_present(page, ['input[aria-label*="Website" i]', 'input[aria-label*="Portfolio" i]'], profile.portfolio_url)

    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    blocker = await _detect_anti_bot_or_login(page)
    screenshot_file = SCREENSHOTS_DIR / f"job_{job.id}_greenhouse.png"
    await page.screenshot(path=str(screenshot_file), full_page=True)

    if blocker:
        return ApplyResult("needs_manual_action", blocker, str(screenshot_file))

    if dry_run:
        return ApplyResult(
            "tailored",
            f"Dry run complete on Greenhouse (resume_uploaded={uploaded}). Ready for submission.",
            str(screenshot_file),
        )

    submit_btn = page.locator('button[type="submit"], input[type="submit"], button:has-text("Submit Application")').first
    if await submit_btn.count() == 0:
        return ApplyResult("needs_manual_action", "Could not locate Submit button on Greenhouse form.", str(screenshot_file))

    await submit_btn.click()
    await page.wait_for_timeout(3500)
    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_greenhouse_submitted.png"
    await page.screenshot(path=str(after_shot), full_page=True)

    post_blocker = await _detect_anti_bot_or_login(page)
    if post_blocker:
        return ApplyResult("needs_manual_action", post_blocker, str(after_shot))

    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("thank you for applying", "application has been submitted", "received your application")):
        return ApplyResult("applied", "Successfully submitted via Greenhouse.", str(after_shot))

    return ApplyResult(
        "needs_manual_action",
        "Form submitted/validated, please verify screenshot for confirmation or missing required fields.",
        str(after_shot),
    )


async def _apply_lever(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    # Lever postings sometimes land on description page first; click Apply button if present
    apply_link = page.locator('a.postings-btn:has-text("Apply"), a:has-text("Apply for this job")').first
    if await apply_link.count() > 0 and "/apply" not in page.url.lower():
        await apply_link.click()
        await page.wait_for_timeout(1500)

    uploaded = await _upload_if_present(page, ['input[name="resume"]', 'input[type="file"]'], resume_pdf)
    await _fill_if_present(page, ['input[name="name"]'], profile.full_name)
    await _fill_if_present(page, ['input[name="email"]'], profile.email)
    await _fill_if_present(page, ['input[name="phone"]'], profile.phone)
    await _fill_if_present(page, ['input[name="location"]'], profile.location)
    await _fill_if_present(page, ['input[name="urls[LinkedIn]"]'], profile.linkedin_url)
    await _fill_if_present(page, ['input[name="urls[GitHub]"]'], profile.github_url)
    await _fill_if_present(page, ['input[name="urls[Portfolio]"]'], profile.portfolio_url)

    if job.cover_letter:
        await _fill_if_present(page, ['textarea[name="comments"]'], job.cover_letter[:2000])

    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    blocker = await _detect_anti_bot_or_login(page)
    screenshot_file = SCREENSHOTS_DIR / f"job_{job.id}_lever.png"
    await page.screenshot(path=str(screenshot_file), full_page=True)

    if blocker:
        return ApplyResult("needs_manual_action", blocker, str(screenshot_file))

    if dry_run:
        return ApplyResult("tailored", f"Dry run complete on Lever (resume_uploaded={uploaded}).", str(screenshot_file))

    submit_btn = page.locator('button[type="submit"], button:has-text("Submit application")').first
    if await submit_btn.count() == 0:
        return ApplyResult("needs_manual_action", "Could not locate Submit button on Lever form.", str(screenshot_file))

    await submit_btn.click()
    await page.wait_for_timeout(3500)
    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_lever_submitted.png"
    await page.screenshot(path=str(after_shot), full_page=True)

    post_blocker = await _detect_anti_bot_or_login(page)
    if post_blocker:
        return ApplyResult("needs_manual_action", post_blocker, str(after_shot))

    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("application submitted", "thank you", "received")):
        return ApplyResult("applied", "Successfully submitted via Lever.", str(after_shot))

    return ApplyResult("needs_manual_action", "Please inspect screenshot to confirm Lever submission.", str(after_shot))


async def _apply_ashby(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    apply_tab = page.locator('button:has-text("Apply for this Job"), a:has-text("Apply for this Job")').first
    if await apply_tab.count() > 0:
        await apply_tab.click()
        await page.wait_for_timeout(1200)

    uploaded = await _upload_if_present(page, ['input[type="file"]'], resume_pdf)
    await _fill_if_present(page, ['input[name="_systemfield_name"]', 'input[placeholder*="name" i]'], profile.full_name)
    await _fill_if_present(page, ['input[name="_systemfield_email"]', 'input[type="email"]'], profile.email)
    await _fill_if_present(page, ['input[name="_systemfield_phone"]', 'input[type="tel"]'], profile.phone)

    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    blocker = await _detect_anti_bot_or_login(page)
    screenshot_file = SCREENSHOTS_DIR / f"job_{job.id}_ashby.png"
    await page.screenshot(path=str(screenshot_file), full_page=True)

    if blocker:
        return ApplyResult("needs_manual_action", blocker, str(screenshot_file))

    if dry_run:
        return ApplyResult("tailored", f"Dry run complete on Ashby (resume_uploaded={uploaded}).", str(screenshot_file))

    submit_btn = page.locator('button[type="submit"]:has-text("Submit"), button:has-text("Submit Application")').first
    if await submit_btn.count() == 0:
        return ApplyResult("needs_manual_action", "Could not locate Submit button on Ashby form.", str(screenshot_file))

    await submit_btn.click()
    await page.wait_for_timeout(3500)
    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_ashby_submitted.png"
    await page.screenshot(path=str(after_shot), full_page=True)

    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("application submitted", "thank you", "received")):
        return ApplyResult("applied", "Successfully submitted via Ashby.", str(after_shot))

    return ApplyResult("needs_manual_action", "Please inspect screenshot to confirm Ashby submission.", str(after_shot))


async def _apply_linkedin(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    blocker = await _detect_anti_bot_or_login(page)
    if blocker:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_login.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker, str(shot))

    easy_btn = page.locator(
        'button.jobs-apply-button:has-text("Easy Apply"), button[aria-label*="Easy Apply" i]'
    ).first
    if await easy_btn.count() == 0:
        ext_btn = page.locator('a:has-text("Apply"), button.jobs-apply-button').first
        if await ext_btn.count() > 0:
            href = await ext_btn.get_attribute("href")
            if href and detect_ats_platform(href) in ("greenhouse", "lever", "ashby"):
                await page.goto(href, wait_until="domcontentloaded")
                await page.wait_for_timeout(1500)
                ats = detect_ats_platform(page.url)
                if ats == "greenhouse":
                    return await _apply_greenhouse(page, profile, job, resume_pdf, gemini, dry_run)
                if ats == "lever":
                    return await _apply_lever(page, profile, job, resume_pdf, gemini, dry_run)
                if ats == "ashby":
                    return await _apply_ashby(page, profile, job, resume_pdf, gemini, dry_run)
        shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_external.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult(
            "needs_manual_action",
            "LinkedIn external apply or login required (no Easy Apply button found). Use Open Login Browser or apply manually with tailored PDF.",
            str(shot),
        )

    await easy_btn.click()
    await page.wait_for_timeout(1500)

    for _step in range(7):
        await _fill_if_present(page, ['input[id*="phoneNumber" i]', 'input[type="tel"]'], profile.phone)
        await _fill_if_present(page, ['input[type="email"]'], profile.email)
        await _upload_if_present(page, ['input[type="file"]'], resume_pdf)

        questions = await _collect_custom_questions(page)
        if questions:
            answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
            await _apply_custom_answers(page, answers)

        blocker = await _detect_anti_bot_or_login(page)
        if blocker:
            shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_blocked.png"
            await page.screenshot(path=str(shot), full_page=True)
            return ApplyResult("needs_manual_action", blocker, str(shot))

        submit_btn = page.locator('button[aria-label="Submit application"], button:has-text("Submit application")').first
        if await submit_btn.count() > 0 and await submit_btn.is_visible():
            shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_ready.png"
            await page.screenshot(path=str(shot), full_page=True)
            if dry_run:
                return ApplyResult("tailored", "Dry run complete on LinkedIn Easy Apply. Ready to submit.", str(shot))
            await submit_btn.click()
            await page.wait_for_timeout(3000)
            after_shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_submitted.png"
            await page.screenshot(path=str(after_shot), full_page=True)
            body_text = (await page.inner_text("body")).lower()
            if "application was sent" in body_text or "submitted" in body_text:
                return ApplyResult("applied", "Successfully submitted via LinkedIn Easy Apply.", str(after_shot))
            return ApplyResult("needs_manual_action", "Verify LinkedIn Easy Apply screenshot for confirmation.", str(after_shot))

        next_btn = page.locator(
            'button[aria-label="Continue to next step"], button[aria-label="Review your application"], button:has-text("Next"), button:has-text("Review")'
        ).first
        if await next_btn.count() > 0 and await next_btn.is_visible():
            await next_btn.click()
            await page.wait_for_timeout(1200)
        else:
            break

    shot = SCREENSHOTS_DIR / f"job_{job.id}_linkedin_step.png"
    await page.screenshot(path=str(shot), full_page=True)
    return ApplyResult(
        "needs_manual_action",
        "LinkedIn Easy Apply paused on an unanswered required question/step. Please finish manually.",
        str(shot),
    )


async def _apply_naukri_or_gulf(
    page: Page,
    platform: str,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    blocker = await _detect_anti_bot_or_login(page)
    if blocker:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_{platform}_blocked.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker, str(shot))

    # Check if external company-site apply redirects to supported ATS
    ext_btn = page.locator('button:has-text("Apply on company site"), a:has-text("Apply on company site")').first
    if await ext_btn.count() > 0:
        href = await ext_btn.get_attribute("href")
        if href and detect_ats_platform(href) in ("greenhouse", "lever", "ashby"):
            await page.goto(href, wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)
            ats = detect_ats_platform(page.url)
            if ats == "greenhouse":
                return await _apply_greenhouse(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "lever":
                return await _apply_lever(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "ashby":
                return await _apply_ashby(page, profile, job, resume_pdf, gemini, dry_run)

    apply_btn = page.locator('#apply-button, button:has-text("Apply"), a.apply-btn').first
    shot = SCREENSHOTS_DIR / f"job_{job.id}_{platform}.png"
    await page.screenshot(path=str(shot), full_page=True)

    if await apply_btn.count() == 0:
        return ApplyResult(
            "needs_manual_action",
            f"Could not find Apply button on {platform} (login may be required via Open Login Browser).",
            str(shot),
        )

    btn_text = (await apply_btn.inner_text()).strip().lower()
    if "login" in btn_text or "register" in btn_text:
        return ApplyResult(
            "needs_manual_action",
            f"Sign in to {platform} using 'Open Login Browser' first before applying.",
            str(shot),
        )

    if dry_run:
        return ApplyResult("tailored", f"Dry run ready on {platform} (logged-in Apply button located).", str(shot))

    await apply_btn.click()
    await page.wait_for_timeout(3000)

    # Upload resume if modal asks for one
    await _upload_if_present(page, ['input[type="file"]'], resume_pdf)
    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_{platform}_after.png"
    await page.screenshot(path=str(after_shot), full_page=True)
    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("applied successfully", "successfully applied", "already applied", "application sent")):
        return ApplyResult("applied", f"Applied on {platform}.", str(after_shot))

    return ApplyResult(
        "needs_manual_action",
        f"{platform} opened a follow-up prompt or external redirect. Check screenshot to finish.",
        str(after_shot),
    )


async def _apply_indeed(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    blocker = await _detect_anti_bot_or_login(page)
    if blocker:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_indeed_blocked.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker, str(shot))

    company_link = page.locator('a:has-text("Apply on company site"), button[href]').first
    if await company_link.count() > 0:
        href = await company_link.get_attribute("href")
        if href and detect_ats_platform(href) in ("greenhouse", "lever", "ashby"):
            await page.goto(href, wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)
            ats = detect_ats_platform(page.url)
            if ats == "greenhouse":
                return await _apply_greenhouse(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "lever":
                return await _apply_lever(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "ashby":
                return await _apply_ashby(page, profile, job, resume_pdf, gemini, dry_run)

    indeed_apply = page.locator('#indeedApplyButton, button:has-text("Apply now")').first
    shot = SCREENSHOTS_DIR / f"job_{job.id}_indeed.png"
    await page.screenshot(path=str(shot), full_page=True)
    if await indeed_apply.count() == 0:
        return ApplyResult(
            "needs_manual_action",
            "Indeed external site or login required. Tailored PDF is ready for manual apply.",
            str(shot),
        )
    if dry_run:
        return ApplyResult("tailored", "Dry run ready on Indeed Apply.", str(shot))

    await indeed_apply.click()
    await page.wait_for_timeout(2500)
    blocker_after = await _detect_anti_bot_or_login(page)
    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_indeed_after.png"
    await page.screenshot(path=str(after_shot), full_page=True)
    if blocker_after:
        return ApplyResult("needs_manual_action", blocker_after, str(after_shot))

    return ApplyResult(
        "needs_manual_action",
        "Indeed application started — complete any remaining verification/questions in browser.",
        str(after_shot),
    )


async def _apply_bayt(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    blocker = await _detect_anti_bot_or_login(page)
    if blocker:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_bayt_blocked.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker, str(shot))

    apply_el = page.locator(
        '#applyLink_1, a[href*="/job/apply/"], a:has-text("Apply Now"), a:has-text("Apply on company site"), button:has-text("Apply")'
    ).first
    if await apply_el.count() == 0:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_bayt.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", "Could not find Apply button on Bayt page.", str(shot))

    if dry_run:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_bayt_dry.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("tailored", "Dry run ready on Bayt (Apply link located).", str(shot))

    await apply_el.click()
    await page.wait_for_timeout(3000)

    # Check if Bayt redirected directly to Greenhouse/Lever/Ashby
    redirected_ats = detect_ats_platform(page.url)
    if redirected_ats == "greenhouse":
        return await _apply_greenhouse(page, profile, job, resume_pdf, gemini, dry_run)
    if redirected_ats == "lever":
        return await _apply_lever(page, profile, job, resume_pdf, gemini, dry_run)
    if redirected_ats == "ashby":
        return await _apply_ashby(page, profile, job, resume_pdf, gemini, dry_run)

    blocker_after = await _detect_anti_bot_or_login(page)
    if blocker_after:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_bayt_login.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker_after, str(shot))

    await _upload_if_present(page, ['input[type="file"]'], resume_pdf)
    await _fill_if_present(page, ['input[type="email"]', 'input[name*="email" i]'], profile.email)
    await _fill_if_present(page, ['input[type="tel"]', 'input[name*="phone" i]'], profile.phone)
    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    submit_btn = page.locator(
        'button[type="submit"]:has-text("Apply"), button:has-text("Submit Application"), input[type="submit"]'
    ).first
    if await submit_btn.count() > 0 and await submit_btn.is_visible():
        await submit_btn.click()
        await page.wait_for_timeout(3000)

    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_bayt_after.png"
    await page.screenshot(path=str(after_shot), full_page=True)
    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("successfully applied", "application has been sent", "already applied", "thank you for applying")):
        return ApplyResult("applied", "Successfully applied via Bayt.", str(after_shot))

    return ApplyResult(
        "needs_manual_action",
        f"Bayt opened external/follow-up page ({page.url}). Check screenshot or sign in via Open Login Browser.",
        str(after_shot),
    )


async def _apply_gulftalent(
    page: Page,
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool,
) -> ApplyResult:
    blocker = await _detect_anti_bot_or_login(page)
    if blocker:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_gulftalent_blocked.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker, str(shot))

    apply_el = page.locator(
        'a.btn-primary:has-text("Easy Apply"), a:has-text("Easy Apply"), a:has-text("Apply Now"), button:has-text("Apply")'
    ).first
    if await apply_el.count() == 0:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_gulftalent.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", "Could not find Easy Apply button on GulfTalent.", str(shot))

    if dry_run:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_gulftalent_dry.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("tailored", "Dry run ready on GulfTalent (Easy Apply button located).", str(shot))

    await apply_el.click()
    await page.wait_for_timeout(3000)

    blocker_after = await _detect_anti_bot_or_login(page)
    if blocker_after:
        shot = SCREENSHOTS_DIR / f"job_{job.id}_gulftalent_login.png"
        await page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("needs_manual_action", blocker_after, str(shot))

    await _upload_if_present(page, ['input[type="file"]'], resume_pdf)
    questions = await _collect_custom_questions(page)
    if questions:
        answers = await asyncio.to_thread(gemini.answer_screening_questions, profile, job, questions)
        await _apply_custom_answers(page, answers)

    submit_btn = page.locator(
        'button[type="submit"], button:has-text("Submit"), button:has-text("Send Application")'
    ).first
    if await submit_btn.count() > 0 and await submit_btn.is_visible():
        await submit_btn.click()
        await page.wait_for_timeout(3000)

    after_shot = SCREENSHOTS_DIR / f"job_{job.id}_gulftalent_after.png"
    await page.screenshot(path=str(after_shot), full_page=True)
    body_text = (await page.inner_text("body")).lower()
    if any(ok in body_text for ok in ("application submitted", "successfully applied", "already applied", "thank you")):
        return ApplyResult("applied", "Successfully applied via GulfTalent.", str(after_shot))

    return ApplyResult(
        "needs_manual_action",
        f"GulfTalent paused for sign-in or custom steps ({page.url}). Use Open Login Browser with your email if prompted.",
        str(after_shot),
    )


async def apply_to_job(
    profile: CandidateProfile,
    job: JobRecord,
    resume_pdf: Path,
    gemini: GeminiService,
    dry_run: bool = False,
) -> ApplyResult:
    """Open job URL in persistent Playwright browser, detect platform, and submit safely."""
    if not profile.email or not profile.full_name:
        return ApplyResult(
            "needs_manual_action",
            "Missing candidate Full Name or Email in Profile. Save profile details before auto-applying.",
        )
    if IS_VERCEL or not is_playwright_available():
        return ApplyResult(
            "needs_manual_action",
            "Browser auto-apply requires running locally (.\\run.ps1). Download your tailored PDF and click Open to submit.",
        )

    try:
        async with persistent_browser_context(headless=profile.headless_browser) as context:
            page = context.pages[0] if context.pages else await context.new_page()
            page.set_default_timeout(15000)

            await page.goto(job.apply_url or job.url, wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)

            ats = detect_ats_platform(page.url)
            if ats in ("external", "talent"):
                ext_apply = page.locator(
                    'a:has-text("Apply for this position"), a:has-text("Apply Now"), a:has-text("Apply")'
                ).first
                if await ext_apply.count() > 0:
                    href = await ext_apply.get_attribute("href")
                    if href and detect_ats_platform(href) != "external":
                        await page.goto(href, wait_until="domcontentloaded")
                        await page.wait_for_timeout(1800)
                        ats = detect_ats_platform(page.url)

            blocker = await _detect_anti_bot_or_login(page)
            if blocker:
                shot = SCREENSHOTS_DIR / f"job_{job.id}_blocked.png"
                await page.screenshot(path=str(shot), full_page=True)
                return ApplyResult("needs_manual_action", blocker, str(shot))

            if ats == "greenhouse":
                return await _apply_greenhouse(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "lever":
                return await _apply_lever(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "ashby":
                return await _apply_ashby(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "linkedin":
                return await _apply_linkedin(page, profile, job, resume_pdf, gemini, dry_run)
            if ats in ("naukri", "naukrigulf"):
                return await _apply_naukri_or_gulf(page, ats, profile, job, resume_pdf, gemini, dry_run)
            if ats == "indeed":
                return await _apply_indeed(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "bayt":
                return await _apply_bayt(page, profile, job, resume_pdf, gemini, dry_run)
            if ats == "gulftalent":
                return await _apply_gulftalent(page, profile, job, resume_pdf, gemini, dry_run)

            shot = SCREENSHOTS_DIR / f"job_{job.id}_external.png"
            await page.screenshot(path=str(shot), full_page=True)
            return ApplyResult(
                "needs_manual_action",
                f"External application portal ({page.url}). Tailored PDF & cover letter are ready for 1-click manual submission.",
                str(shot),
            )
    except Exception as exc:
        return ApplyResult("failed", f"Automation error: {exc}")
