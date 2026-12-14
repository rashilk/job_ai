from __future__ import annotations

from typing import Any, Optional
from pydantic import BaseModel, Field


class ResumeExperience(BaseModel):
    title: str = ""
    company: str = ""
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    bullets: list[str] = Field(default_factory=list)


class ResumeEducation(BaseModel):
    degree: str = ""
    institution: str = ""
    year: str = ""
    details: str = ""


class ResumeProject(BaseModel):
    name: str = ""
    tech_stack: list[str] = Field(default_factory=list)
    description: str = ""
    bullets: list[str] = Field(default_factory=list)


class StructuredResume(BaseModel):
    full_name: str = ""
    headline: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[ResumeExperience] = Field(default_factory=list)
    projects: list[ResumeProject] = Field(default_factory=list)
    education: list[ResumeEducation] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)


class CandidateProfile(BaseModel):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = "Remote"
    country: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    years_of_experience: str = ""
    work_authorization: str = "Authorized to work remotely"
    requires_sponsorship: bool = False
    notice_period: str = "Immediate"
    salary_expectation: str = ""
    target_roles: list[str] = Field(
        default_factory=lambda: ["IT", "Data Analyst", "IT Support", "AI Developer"]
    )
    target_locations: list[str] = Field(default_factory=lambda: ["India", "UAE", "Remote"])
    excluded_keywords: list[str] = Field(default_factory=list)
    min_match_score: int = 70
    max_applications_per_run: int = 10
    auto_apply_enabled: bool = True
    headless_browser: bool = True
    enabled_sources: list[str] = Field(
        default_factory=lambda: [
            "linkedin",
            "bayt",
            "gulftalent",
            "talent",
        ]
    )
    greenhouse_boards: list[str] = Field(
        default_factory=lambda: ["gitlab", "canonical", "automattic", "zapier", "cloudflare"]
    )
    lever_boards: list[str] = Field(default_factory=lambda: ["mistral", "huggingface"])
    ashby_boards: list[str] = Field(default_factory=lambda: ["perplexity", "cohere", "linear", "notion"])
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    serpapi_api_key: str = ""
    jsearch_api_key: str = ""
    master_resume_path: str = ""
    master_resume_text: str = ""
    structured_resume: Optional[StructuredResume] = None


class JobRecord(BaseModel):
    id: Optional[int] = None
    external_id: str
    source: str
    title: str
    company: str
    location: str
    remote: bool = True
    url: str
    apply_url: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    published_at: str = ""
    match_score: int = 0
    match_reason: str = ""
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    status: str = "discovered"
    tailored_resume_path: str = ""
    tailored_summary: str = ""
    cover_letter: str = ""
    application_notes: str = ""
    screenshot_path: str = ""
    updated_at: str = ""


class RunRequest(BaseModel):
    auto_apply: Optional[bool] = None
    max_applications: Optional[int] = None
    min_match_score: Optional[int] = None
    dry_run: bool = False


class ApplySingleRequest(BaseModel):
    dry_run: bool = False


class DeleteJobsRequest(BaseModel):
    job_ids: list[int] = Field(default_factory=list)


class ManualJobRequest(BaseModel):
    title: str
    company: str
    location: str = "UAE"
    source: str = "naukrigulf"
    url: str
    description: str = ""
    auto_tailor: bool = True


class CoverLetterRequest(BaseModel):
    title: str = ""
    company: str = ""
    location: str = ""
    description: str
    tone: str = "professional"
    extra_notes: str = ""


class JobCoverLetterOptions(BaseModel):
    tone: str = "professional"
    extra_notes: str = ""


class CoverLetterSaveRequest(BaseModel):
    cover_letter: str


class CoverLetterPdfRequest(BaseModel):
    title: str = "Target Role"
    company: str = ""
    cover_letter: str


class AtsAnalyzeRequest(BaseModel):
    job_id: Optional[int] = None
    title: str = ""
    company: str = ""
    description: str


class AtsBuildPdfRequest(BaseModel):
    job_id: Optional[int] = None
    title: str = "Target Role"
    company: str = ""
    description: str
    approved_skills: list[str] = Field(default_factory=list)
    approved_bullets: list[str] = Field(default_factory=list)
    extra_notes: str = ""


class RegisterRequest(BaseModel):
    email: str
    password: str
    full_name: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class ApiResponse(BaseModel):
    ok: bool = True
    message: str = ""
    data: Any = None
