from __future__ import annotations

import json
import random
import re
import time
from typing import Any, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import get_gemini_api_key, get_gemini_model
from app.models import CandidateProfile, JobRecord, StructuredResume


class JobMatchResult(BaseModel):
    match_score: int = Field(ge=0, le=100)
    match_reason: str = ""
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)


class TailoredApplicationPackage(BaseModel):
    tailored_resume: StructuredResume
    tailored_summary: str = ""
    cover_letter: str = ""


class ScreeningAnswers(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


class GeneratedCoverLetter(BaseModel):
    subject: str = ""
    cover_letter: str = ""
    key_highlights: list[str] = Field(default_factory=list)


class AtsGapItem(BaseModel):
    category: str = "Technical Skill"
    gap_title: str = ""
    jd_requirement: str = ""
    why_missing: str = ""
    suggested_skill: str = ""
    suggested_bullet: str = ""
    estimated_score_boost: int = Field(default=5, ge=1, le=25)
    requires_candidate_confirmation: bool = True


class AtsGapAnalysis(BaseModel):
    current_ats_score: int = Field(ge=0, le=100)
    projected_ats_score: int = Field(ge=0, le=100)
    summary_assessment: str = ""
    matched_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    gaps: list[AtsGapItem] = Field(default_factory=list)


class BuiltAtsResumeResult(BaseModel):
    ats_resume: StructuredResume
    final_ats_score: int = Field(ge=0, le=100)
    changes_made: list[str] = Field(default_factory=list)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


class GeminiService:
    def __init__(self, api_key: str = "", model: str = "") -> None:
        self.api_key = api_key.strip() or get_gemini_api_key()
        self.model = model.strip() or get_gemini_model()

    def _client(self) -> genai.Client:
        if not self.api_key:
            raise ValueError(
                "Gemini API key is not configured. Add it in the Dashboard Settings or .env (GEMINI_API_KEY)."
            )
        return genai.Client(api_key=self.api_key)

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            tok in msg
            for tok in ("503", "429", "unavailable", "resource_exhausted", "high demand", "overloaded", "temporarily", "timeout")
        )

    def _generate_json(self, prompt: str, schema: type[BaseModel]) -> Any:
        client = self._client()
        candidates: list[str] = []
        for m in [self.model, "gemini-3.5-flash", "gemini-3.5-flash-lite"]:
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        for model_idx, model_name in enumerate(candidates):
            max_attempts = 3 if model_idx == 0 else 2
            for attempt in range(max_attempts):
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=schema,
                            temperature=0.2,
                        ),
                    )
                    raw = response.text or ""
                    try:
                        return schema.model_validate_json(_strip_code_fences(raw))
                    except Exception:
                        data = json.loads(_strip_code_fences(raw))
                        return schema.model_validate(data)
                except Exception as exc:
                    msg_lower = str(exc).lower()
                    # Skip fallback model cleanly if not available without masking primary error
                    if model_idx > 0 and ("404" in msg_lower or "not_found" in msg_lower):
                        if last_exc is None:
                            last_exc = exc
                        break
                    last_exc = exc
                    if self._is_transient_error(exc):
                        if attempt + 1 < max_attempts:
                            delay = min(1.5 * (2**attempt) + random.uniform(0.1, 0.6), 8.0)
                            time.sleep(delay)
                            continue
                        # Exhausted retries on this model; try next fallback model
                        break
                    raise

        assert last_exc is not None
        raise last_exc

    def parse_resume(self, raw_resume_text: str) -> StructuredResume:
        prompt = f"""
You are a precise resume parser. Extract the candidate's real information from the resume text below into the JSON schema.
Rules:
- Preserve exact company names, job titles, dates, degrees, projects, and skills.
- Do not invent or embellish facts that are not in the text.
- Put empty string "" or [] if a field is not present.

RESUME TEXT:
{raw_resume_text[:18000]}
""".strip()
        return self._generate_json(prompt, StructuredResume)

    def score_job(self, profile: CandidateProfile, job: JobRecord) -> JobMatchResult:
        resume_context = (
            profile.structured_resume.model_dump_json(indent=2)
            if profile.structured_resume
            else profile.master_resume_text[:8000]
        )
        prompt = f"""
You are an expert technical recruiter evaluating how well a candidate fits a job posting.

CANDIDATE TARGET ROLES: {", ".join(profile.target_roles)}
CANDIDATE TARGET LOCATIONS: {", ".join(profile.target_locations)}
CANDIDATE YEARS OF EXPERIENCE: {profile.years_of_experience or "See resume"}
CANDIDATE RESUME:
{resume_context[:12000]}

JOB POSTING:
Title: {job.title}
Company: {job.company}
Location: {job.location} (Remote: {job.remote})
Tags: {", ".join(job.tags)}
Description:
{job.description[:10000]}

Return:
- match_score: integer 0-100 based on skill overlap, role alignment (IT, Data Analyst, IT Support, AI Developer), seniority fit, and remote compatibility.
- match_reason: 1-2 concise sentences explaining why it fits or does not fit.
- matched_skills: up to 10 relevant skills the candidate clearly has.
- missing_skills: up to 8 key requirements from the job the candidate appears to lack.
""".strip()
        return self._generate_json(prompt, JobMatchResult)

    def tailor_for_job(
        self, profile: CandidateProfile, job: JobRecord
    ) -> TailoredApplicationPackage:
        base_resume = profile.structured_resume
        if not base_resume and profile.master_resume_text:
            base_resume = self.parse_resume(profile.master_resume_text)
        if not base_resume:
            raise ValueError("Upload and parse a master PDF resume before tailoring.")

        # Ensure profile contact fields fill gaps if missing in parsed resume
        merged_resume = base_resume.model_copy(deep=True)
        merged_resume.full_name = profile.full_name or merged_resume.full_name
        merged_resume.email = profile.email or merged_resume.email
        merged_resume.phone = profile.phone or merged_resume.phone
        merged_resume.location = profile.location or merged_resume.location
        merged_resume.linkedin_url = profile.linkedin_url or merged_resume.linkedin_url
        merged_resume.github_url = profile.github_url or merged_resume.github_url
        merged_resume.portfolio_url = profile.portfolio_url or merged_resume.portfolio_url

        prompt = f"""
You are an ATS resume optimization specialist. Tailor the candidate's structured resume for this specific job.

STRICT TRUTHFULNESS RULES:
1. NEVER fabricate employers, job titles, dates, degrees, certifications, or technologies the candidate has not actually used.
2. You MAY:
   - Adapt the `headline` and `summary` to directly highlight relevant genuine experience for this role.
   - Reorder `skills` so job-matching skills appear first, using standard ATS keywords only where truthful.
   - Rewrite experience and project `bullets` to emphasize measurable impact and relevant aspects of what the candidate actually did.
   - Keep the resume concise (3-5 crisp bullets per recent role).
3. Also write a concise, natural, 3-paragraph `cover_letter` tailored to {job.company} for the {job.title} role, plus a 1-sentence `tailored_summary` describing what was emphasized.

CANDIDATE BASE RESUME JSON:
{merged_resume.model_dump_json(indent=2)}

TARGET JOB:
Title: {job.title}
Company: {job.company}
Location: {job.location}
Description:
{job.description[:10000]}
""".strip()
        package = self._generate_json(prompt, TailoredApplicationPackage)

        # Enforce immutable contact identity from profile/base
        tr = package.tailored_resume
        tr.full_name = merged_resume.full_name
        tr.email = merged_resume.email
        tr.phone = merged_resume.phone
        tr.location = merged_resume.location
        tr.linkedin_url = merged_resume.linkedin_url
        tr.github_url = merged_resume.github_url
        tr.portfolio_url = merged_resume.portfolio_url
        return package

    def answer_screening_questions(
        self,
        profile: CandidateProfile,
        job: JobRecord,
        questions: list[dict[str, Any]],
    ) -> dict[str, str]:
        if not questions:
            return {}

        resume_json = (
            profile.structured_resume.model_dump_json(indent=2)
            if profile.structured_resume
            else profile.master_resume_text[:8000]
        )
        prompt = f"""
You are filling out a job application form on behalf of the candidate.
Answer each screening question truthfully, concisely, and professionally using ONLY the candidate's real profile and resume.
If a question has `options`, you MUST pick one of the exact strings from `options` (or the closest truthful option).

CANDIDATE PROFILE:
- Name: {profile.full_name}
- Email: {profile.email}
- Phone: {profile.phone}
- Location: {profile.location} ({profile.country})
- Years of Experience: {profile.years_of_experience}
- Work Authorization: {profile.work_authorization}
- Requires Visa Sponsorship: {"Yes" if profile.requires_sponsorship else "No"}
- Notice Period / Start Date: {profile.notice_period}
- Salary Expectation: {profile.salary_expectation or "Negotiable / Open"}
- LinkedIn: {profile.linkedin_url}
- GitHub: {profile.github_url}
- Portfolio: {profile.portfolio_url}

CANDIDATE RESUME:
{resume_json[:10000]}

JOB: {job.title} at {job.company}

QUESTIONS (keyed by field_id):
{json.dumps(questions, indent=2)}

Return JSON object `answers` mapping each `field_id` to its string answer.
""".strip()
        result: ScreeningAnswers = self._generate_json(prompt, ScreeningAnswers)
        return result.answers

    def generate_cover_letter(
        self,
        profile: CandidateProfile,
        title: str,
        company: str,
        location: str,
        description: str,
        tone: str = "professional",
        extra_notes: str = "",
    ) -> GeneratedCoverLetter:
        resume_context = (
            profile.structured_resume.model_dump_json(indent=2)
            if profile.structured_resume
            else profile.master_resume_text[:10000]
        )
        if not resume_context:
            raise ValueError("Upload your master PDF resume first so the cover letter reflects your real experience.")

        prompt = f"""
You are an expert career coach and technical writer. Write a tailored cover letter for the candidate based strictly on their real resume and the target Job Description (JD).

STRICT TRUTHFULNESS RULES:
- NEVER invent companies, roles, metrics, degrees, or skills not present in the candidate's resume/profile.
- Align the candidate's actual projects, tools, and achievements directly to the key requirements in the JD.
- Tone: {tone}
- Keep the body clear, human-sounding (avoid generic AI buzzwords), and 3-4 concise paragraphs (~220-320 words), ending with a polite sign-off using the candidate's real name.
- Also provide a concise email/application `subject` line and up to 4 `key_highlights` bullets explaining which JD requirements were addressed.

CANDIDATE PROFILE:
- Name: {profile.full_name}
- Email: {profile.email}
- Phone: {profile.phone}
- Location: {profile.location}
- Years of Experience: {profile.years_of_experience}

CANDIDATE RESUME:
{resume_context[:12000]}

TARGET JOB:
- Role: {title or "Target Role"}
- Company: {company or "Hiring Team"}
- Location: {location or ""}
- Extra candidate instructions: {extra_notes or "None"}

JOB DESCRIPTION:
{description[:12000]}
""".strip()
        return self._generate_json(prompt, GeneratedCoverLetter)

    def analyze_ats_gaps(
        self,
        profile: CandidateProfile,
        title: str,
        company: str,
        description: str,
    ) -> AtsGapAnalysis:
        resume_context = (
            profile.structured_resume.model_dump_json(indent=2)
            if profile.structured_resume
            else profile.master_resume_text[:12000]
        )
        if not resume_context:
            raise ValueError("Upload your master PDF resume first before running ATS gap analysis.")

        prompt = f"""
You are a strict ATS (Applicant Tracking System) resume auditor and technical recruiter.
Compare the candidate's current resume against the target Job Description (JD) and identify every meaningful keyword, skill, responsibility, or impact gap.

INSTRUCTIONS:
1. Score `current_ats_score` (0-100) honestly based on exact keyword/skill match, role alignment, and experience alignment.
2. List `matched_keywords` (up to 15 important JD keywords already clearly present in the resume) and `missing_keywords` (up to 15 important JD keywords/tools absent or under-emphasized).
3. Produce 4 to 8 actionable items in `gaps`. For each gap:
   - `category`: e.g. "Technical Skill", "Experience / Bullet", "Domain Keyword", or "Metrics / Impact".
   - `gap_title`: short name of the gap (e.g. "FastAPI / Async REST APIs" or "Ticket SLA Metrics").
   - `jd_requirement`: exact expectation from the JD.
   - `why_missing`: 1 concise sentence explaining why the current resume misses or under-signals it.
   - `suggested_skill`: concise skill keyword to add to Skills (or "" if bullet-only).
   - `suggested_bullet`: concrete, ATS-optimized resume bullet point the candidate could add under their relevant experience/projects if accurate.
   - `estimated_score_boost`: realistic integer points (+2 to +12) adding this point would contribute to the ATS score.
   - `requires_candidate_confirmation`: true if it introduces a tool/achievement not already explicit in the resume; false if it only rephrases existing resume facts using JD terminology.
4. Compute `projected_ats_score` (0-100, >= `current_ats_score`, realistic cap <= 98) if the candidate confirms and includes those points.
5. Write a concise 2-sentence `summary_assessment` explaining the current score and what adding the suggested gaps will achieve.

CANDIDATE RESUME:
{resume_context[:12000]}

TARGET JOB:
Role: {title or "Target Role"}
Company: {company or "Target Company"}
Job Description:
{description[:12000]}
""".strip()
        analysis: AtsGapAnalysis = self._generate_json(prompt, AtsGapAnalysis)
        if analysis.projected_ats_score < analysis.current_ats_score:
            analysis.projected_ats_score = analysis.current_ats_score
        return analysis

    def build_ats_resume_with_points(
        self,
        profile: CandidateProfile,
        title: str,
        company: str,
        description: str,
        approved_skills: list[str],
        approved_bullets: list[str],
        extra_notes: str = "",
    ) -> BuiltAtsResumeResult:
        base_resume = profile.structured_resume
        if not base_resume and profile.master_resume_text:
            base_resume = self.parse_resume(profile.master_resume_text)
        if not base_resume:
            raise ValueError("Upload and parse a master PDF resume first.")

        merged_resume = base_resume.model_copy(deep=True)
        merged_resume.full_name = profile.full_name or merged_resume.full_name
        merged_resume.email = profile.email or merged_resume.email
        merged_resume.phone = profile.phone or merged_resume.phone
        merged_resume.location = profile.location or merged_resume.location
        merged_resume.linkedin_url = profile.linkedin_url or merged_resume.linkedin_url
        merged_resume.github_url = profile.github_url or merged_resume.github_url
        merged_resume.portfolio_url = profile.portfolio_url or merged_resume.portfolio_url

        prompt = f"""
You are an ATS resume builder. Build an optimized, ATS-friendly `ats_resume` for the target job using the candidate's base resume PLUS ONLY the candidate-approved gap additions below.

STRICT RULES:
1. NEVER fabricate employers, job titles, employment dates, degrees, or unapproved skills.
2. You MUST incorporate all `APPROVED SKILLS TO ADD` into `skills` (prioritizing JD-relevant skills at the top) and weave `APPROVED BULLETS / POINTS TO ADD` naturally into the most appropriate existing experience or project `bullets` (do NOT invent new companies).
3. Tailor `headline` and `summary` to align with {title or "the target role"} using JD terminology naturally.
4. Keep bullet points crisp, action-verb-led, and ATS-parseable (no special ASCII art or tables).
5. Score `final_ats_score` (0-100) after applying these additions and list 3-6 concise `changes_made`.

BASE RESUME JSON:
{merged_resume.model_dump_json(indent=2)}

APPROVED SKILLS TO ADD (verified by candidate):
{json.dumps(approved_skills)}

APPROVED BULLETS / POINTS TO ADD (verified by candidate):
{json.dumps(approved_bullets)}

EXTRA CANDIDATE NOTES:
{extra_notes or "None"}

TARGET JOB:
Role: {title or "Target Role"}
Company: {company or "Target Company"}
Description:
{description[:10000]}
""".strip()
        built: BuiltAtsResumeResult = self._generate_json(prompt, BuiltAtsResumeResult)
        tr = built.ats_resume
        tr.full_name = merged_resume.full_name
        tr.email = merged_resume.email
        tr.phone = merged_resume.phone
        tr.location = merged_resume.location
        tr.linkedin_url = merged_resume.linkedin_url
        tr.github_url = merged_resume.github_url
        tr.portfolio_url = merged_resume.portfolio_url
        return built
