from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

IS_VERCEL = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV"))
_CANDIDATE_DATA_DIR = Path("/tmp/job_ai_data") if IS_VERCEL else (BASE_DIR / "data")
try:
    _CANDIDATE_DATA_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR = _CANDIDATE_DATA_DIR
except OSError:
    DATA_DIR = Path("/tmp/job_ai_data")
    DATA_DIR.mkdir(parents=True, exist_ok=True)

UPLOADS_DIR = DATA_DIR / "uploads"
TAILORED_DIR = DATA_DIR / "tailored_resumes"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
DB_PATH = DATA_DIR / "job_ai.db"

for directory in (DATA_DIR, UPLOADS_DIR, TAILORED_DIR, SCREENSHOTS_DIR, BROWSER_PROFILE_DIR):
    directory.mkdir(parents=True, exist_ok=True)


def get_database_url() -> str:
    return (
        os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or ""
    ).strip()


def get_supabase_url() -> str:
    return os.getenv("SUPABASE_URL", "").strip().rstrip("/")


def get_supabase_key() -> str:
    return (
        os.getenv("SUPABASE_KEY")
        or os.getenv("SUPABASE_SECRET_KEY")
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or ""
    ).strip()


def get_gemini_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def get_gemini_model() -> str:
    return os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"


DEFAULT_TARGET_ROLES = [
    "IT",
    "Data Analyst",
    "IT Support",
    "AI Developer",
]

DEFAULT_LOCATIONS = ["India", "UAE", "Remote"]

# Public ATS company boards curated with active IT / Data / AI / Support hiring.
# Users can add or remove slugs from the dashboard UI at any time.
DEFAULT_ATS_BOARDS: dict[str, list[str]] = {
    "greenhouse": [
        "anthropic",
        "gitlab",
        "canonical",
        "automattic",
        "zapier",
        "cloudflare",
    ],
    "lever": [
        "plaid",
        "mistral",
        "huggingface",
        "spotify",
    ],
    "ashby": [
        "openai",
        "perplexity",
        "cohere",
        "linear",
        "notion",
    ],
}
