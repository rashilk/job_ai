from __future__ import annotations

import asyncio
import html
import re
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from app.models import CandidateProfile, JobRecord

HEADERS = {
    "User-Agent": "JobAI-PersonalAssistant/1.0 (+https://localhost)",
    "Accept": "application/json",
}


def clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    unescaped = html.unescape(raw_html)
    soup = BeautifulSoup(unescaped, "html.parser")
    text = soup.get_text("\n")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


def _normalize_apply_url(url: str) -> str:
    if not url:
        return ""
    return url.strip()


def detect_ats_platform(url: str) -> str:
    lower = (url or "").lower()
    if "greenhouse.io" in lower:
        return "greenhouse"
    if "lever.co" in lower:
        return "lever"
    if "ashbyhq.com" in lower:
        return "ashby"
    if "linkedin.com" in lower:
        return "linkedin"
    if "naukrigulf.com" in lower:
        return "naukrigulf"
    if "naukri.com" in lower:
        return "naukri"
    if "indeed.com" in lower:
        return "indeed"
    if "bayt.com" in lower:
        return "bayt"
    if "gulftalent.com" in lower:
        return "gulftalent"
    if "talent.com" in lower:
        return "talent"
    return "external"


async def fetch_remotive(client: httpx.AsyncClient) -> list[JobRecord]:
    resp = await client.get("https://remotive.com/api/remote-jobs", params={"limit": 120})
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data.get("jobs", []):
        url = item.get("url", "")
        jobs.append(
            JobRecord(
                external_id=str(item.get("id", url)),
                source="remotive",
                title=item.get("title", "").strip(),
                company=item.get("company_name", "").strip(),
                location=item.get("candidate_required_location", "Worldwide") or "Worldwide",
                remote=True,
                url=url,
                apply_url=_normalize_apply_url(url),
                description=clean_html(item.get("description", "")),
                tags=[t for t in (item.get("tags") or []) if isinstance(t, str)][:10],
                published_at=item.get("publication_date", ""),
            )
        )
    return jobs


async def fetch_remoteok(client: httpx.AsyncClient) -> list[JobRecord]:
    resp = await client.get("https://remoteok.com/api")
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data:
        if not isinstance(item, dict) or "id" not in item or not item.get("position"):
            continue
        url = item.get("url", "") or f"https://remoteok.com/remote-jobs/{item.get('id')}"
        apply_url = item.get("apply_url") or url
        jobs.append(
            JobRecord(
                external_id=str(item.get("id")),
                source="remoteok",
                title=str(item.get("position", "")).strip(),
                company=str(item.get("company", "")).strip(),
                location=str(item.get("location", "Remote") or "Remote"),
                remote=True,
                url=url,
                apply_url=_normalize_apply_url(apply_url),
                description=clean_html(str(item.get("description", ""))),
                tags=[str(t) for t in (item.get("tags") or [])][:10],
                published_at=str(item.get("date", "")),
            )
        )
    return jobs[:120]


async def fetch_arbeitnow(client: httpx.AsyncClient) -> list[JobRecord]:
    resp = await client.get("https://www.arbeitnow.com/api/job-board-api")
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data.get("data", []):
        url = item.get("url", "")
        jobs.append(
            JobRecord(
                external_id=str(item.get("slug", url)),
                source="arbeitnow",
                title=str(item.get("title", "")).strip(),
                company=str(item.get("company_name", "")).strip(),
                location=str(item.get("location", "Remote") or "Remote"),
                remote=bool(item.get("remote", False)),
                url=url,
                apply_url=_normalize_apply_url(url),
                description=clean_html(str(item.get("description", ""))),
                tags=[str(t) for t in (item.get("tags") or [])][:10],
                published_at=str(item.get("created_at", "")),
            )
        )
    return jobs


async def fetch_greenhouse_board(client: httpx.AsyncClient, slug: str) -> list[JobRecord]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    resp = await client.get(url, params={"content": "true"})
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data.get("jobs", []):
        loc = (item.get("location") or {}).get("name", "") or "Remote"
        abs_url = item.get("absolute_url", "")
        is_remote = "remote" in loc.lower() or "anywhere" in loc.lower() or "worldwide" in loc.lower()
        depts = [d.get("name", "") for d in (item.get("departments") or []) if d.get("name")]
        jobs.append(
            JobRecord(
                external_id=f"{slug}:{item.get('id')}",
                source="greenhouse",
                title=str(item.get("title", "")).strip(),
                company=slug.replace("-", " ").title(),
                location=loc,
                remote=is_remote,
                url=abs_url,
                apply_url=abs_url,
                description=clean_html(str(item.get("content", ""))),
                tags=depts[:8],
                published_at=str(item.get("updated_at", "")),
            )
        )
    return jobs


async def fetch_lever_board(client: httpx.AsyncClient, slug: str) -> list[JobRecord]:
    url = f"https://api.lever.co/v0/postings/{slug}"
    resp = await client.get(url, params={"mode": "json"})
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data:
        cats = item.get("categories") or {}
        loc = cats.get("location", "") or "Remote"
        workplace = (item.get("workplaceType") or "").lower()
        is_remote = workplace == "remote" or "remote" in loc.lower()
        hosted_url = item.get("hostedUrl", "")
        apply_url = item.get("applyUrl", "") or hosted_url
        tags = [v for v in [cats.get("team"), cats.get("department"), cats.get("commitment")] if v]
        desc_parts = [
            clean_html(item.get("descriptionPlain") or item.get("description", "")),
            clean_html(item.get("additionalPlain") or item.get("additional", "")),
        ]
        for lst in item.get("lists") or []:
            desc_parts.append(f"{lst.get('text', '')}\n{clean_html(lst.get('content', ''))}")
        jobs.append(
            JobRecord(
                external_id=f"{slug}:{item.get('id')}",
                source="lever",
                title=str(item.get("text", "")).strip(),
                company=slug.replace("-", " ").title(),
                location=loc,
                remote=is_remote,
                url=hosted_url,
                apply_url=apply_url,
                description="\n\n".join(p for p in desc_parts if p),
                tags=tags[:8],
                published_at=str(item.get("createdAt", "")),
            )
        )
    return jobs


async def fetch_ashby_board(client: httpx.AsyncClient, slug: str) -> list[JobRecord]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    resp = await client.get(url, params={"includeCompensation": "true"})
    resp.raise_for_status()
    data = resp.json()
    jobs: list[JobRecord] = []
    for item in data.get("jobs", []):
        loc = item.get("location", "") or "Remote"
        is_remote = bool(item.get("isRemote", False)) or "remote" in loc.lower()
        job_url = item.get("jobUrl", "")
        apply_url = item.get("applyUrl", "") or job_url
        tags = [t for t in [item.get("department"), item.get("team"), item.get("employmentType")] if t]
        desc = clean_html(item.get("descriptionHtml", "") or item.get("descriptionPlain", ""))
        jobs.append(
            JobRecord(
                external_id=f"{slug}:{item.get('id')}",
                source="ashby",
                title=str(item.get("title", "")).strip(),
                company=slug.replace("-", " ").title(),
                location=loc,
                remote=is_remote,
                url=job_url,
                apply_url=apply_url,
                description=desc,
                tags=tags[:8],
                published_at=str(item.get("publishedAt", "")),
            )
        )
    return jobs


# Keyword hints expanding user's target roles (IT, Data Analyst, IT Support, AI Developer)
ROLE_KEYWORD_HINTS = [
    r"\bit\b",
    r"it support",
    r"help\s*desk",
    r"service\s*desk",
    r"technical support",
    r"desktop support",
    r"system(?:s)? admin",
    r"sysadmin",
    r"network",
    r"infrastructure",
    r"data analyst",
    r"analytics",
    r"business intelligence",
    r"\bbi\b",
    r"\bsql\b",
    r"data scientist",
    r"data engineer",
    r"\bai\b",
    r"ai developer",
    r"ai engineer",
    r"machine learning",
    r"\bml\b",
    r"\bllm\b",
    r"python",
    r"automation",
    r"cloud",
    r"devops",
]


LOCATION_ALIASES: dict[str, list[str]] = {
    "india": [
        "india",
        "bengaluru",
        "bangalore",
        "hyderabad",
        "mumbai",
        "pune",
        "delhi",
        "new delhi",
        "ncr",
        "chennai",
        "kochi",
        "noida",
        "gurgaon",
        "gurugram",
        "kolkata",
        "ahmedabad",
        "jaipur",
        "chandigarh",
        "trivandrum",
        "thiruvananthapuram",
        "coimbatore",
        "indore",
    ],
    "uae": [
        "uae",
        "u.a.e",
        "united arab emirates",
        "dubai",
        "abu dhabi",
        "sharjah",
        "ajman",
        "ras al khaimah",
        "fujairah",
        "al ain",
    ],
}


def _location_matches(job: JobRecord, target_locations: list[str]) -> bool:
    if not target_locations:
        return True

    loc_lower = (job.location or "").lower()
    wants_remote = any(loc.strip().lower() in ("remote", "worldwide", "anywhere") for loc in target_locations)
    remote_ok = (
        job.remote
        or "remote" in loc_lower
        or "worldwide" in loc_lower
        or "anywhere" in loc_lower
        or "global" in loc_lower
    )
    if wants_remote and remote_ok:
        return True

    for target in target_locations:
        t = target.strip().lower()
        if not t or t in ("remote", "worldwide", "anywhere"):
            continue
        aliases = LOCATION_ALIASES.get(
            "uae" if t in ("uae", "united arab emirates", "u.a.e") else t,
            [t],
        )
        for alias in aliases:
            if len(alias) <= 3:
                if re.search(rf"\b{re.escape(alias)}\b", loc_lower):
                    return True
            elif alias in loc_lower:
                return True
    return False


def passes_prefilter(job: JobRecord, profile: CandidateProfile) -> tuple[bool, str]:
    """Fast local pre-filter before sending jobs to Gemini for deep scoring."""
    haystack = f"{job.title} {' '.join(job.tags)} {job.description[:1200]}".lower()
    # Portal scrapers attach search-query tags; match strictly on job title for portals
    if job.source in ("linkedin", "bayt", "gulftalent", "talent", "naukri", "naukrigulf", "indeed"):
        title_text = job.title.lower()
    else:
        title_text = f"{job.title} {' '.join(job.tags)}".lower()

    for kw in profile.excluded_keywords:
        cleaned = kw.strip().lower()
        if cleaned and cleaned in haystack:
            return False, f"Excluded keyword: {kw}"

    if not _location_matches(job, profile.target_locations):
        return False, f"Location mismatch ({job.location})"

    # Role relevance check using user's target roles + domain equivalents
    role_patterns = list(ROLE_KEYWORD_HINTS)
    for role in profile.target_roles:
        r = role.strip().lower()
        if not r:
            continue
        if len(r) <= 3:
            role_patterns.append(rf"\b{re.escape(r)}\b")
        else:
            role_patterns.append(re.escape(r))

    if any(re.search(pat, title_text) for pat in role_patterns):
        return True, ""

    return False, "Title does not match target IT/Data/Support/AI roles"


async def fetch_all_jobs(
    profile: CandidateProfile,
    log_cb: Any = None,
) -> tuple[list[JobRecord], list[str]]:
    """Fetch jobs concurrently across all enabled APIs, ATS boards, and regional portals."""
    from app.services.portals import (
        fetch_bayt_uae_jobs,
        fetch_browser_portals,
        fetch_gulftalent_uae_jobs,
        fetch_jsearch_jobs,
        fetch_linkedin_jobs,
        fetch_serpapi_google_jobs,
        fetch_talent_jobs,
    )

    logs: list[str] = []
    enabled = set(s.lower() for s in profile.enabled_sources)
    collected: list[JobRecord] = []

    def emit(msg: str) -> None:
        logs.append(msg)
        if log_cb is not None:
            log_cb(msg)

    async def _run_http_boards() -> None:
        tasks: list[tuple[str, Any]] = []
        async with httpx.AsyncClient(headers=HEADERS, timeout=25.0, follow_redirects=True) as client:
            if "remotive" in enabled:
                tasks.append(("remotive", fetch_remotive(client)))
            if "remoteok" in enabled:
                tasks.append(("remoteok", fetch_remoteok(client)))
            if "arbeitnow" in enabled:
                tasks.append(("arbeitnow", fetch_arbeitnow(client)))
            if "greenhouse" in enabled:
                for slug in profile.greenhouse_boards:
                    if slug.strip():
                        tasks.append((f"greenhouse:{slug.strip()}", fetch_greenhouse_board(client, slug.strip())))
            if "lever" in enabled:
                for slug in profile.lever_boards:
                    if slug.strip():
                        tasks.append((f"lever:{slug.strip()}", fetch_lever_board(client, slug.strip())))
            if "ashby" in enabled:
                for slug in profile.ashby_boards:
                    if slug.strip():
                        tasks.append((f"ashby:{slug.strip()}", fetch_ashby_board(client, slug.strip())))

            if not tasks:
                return
            results = await asyncio.gather(*(t[1] for t in tasks), return_exceptions=True)

        for (name, _), result in zip(tasks, results):
            if isinstance(result, Exception):
                emit(f"[{name}] fetch warning: {result}")
            else:
                emit(f"[{name}] fetched {len(result)} postings")
                collected.extend(result)

    async def _run_source(coro: Any) -> None:
        jobs_part, logs_part = await coro
        collected.extend(jobs_part)
        for msg in logs_part:
            emit(msg)

    parallel_jobs: list[Any] = [_run_http_boards()]
    if "linkedin" in enabled:
        parallel_jobs.append(_run_source(fetch_linkedin_jobs(profile)))
    if "bayt" in enabled:
        parallel_jobs.append(_run_source(fetch_bayt_uae_jobs(profile)))
    if "gulftalent" in enabled:
        parallel_jobs.append(_run_source(fetch_gulftalent_uae_jobs(profile)))
    if "talent" in enabled:
        parallel_jobs.append(_run_source(fetch_talent_jobs(profile)))
    if enabled & {"naukri", "naukrigulf", "indeed"}:
        parallel_jobs.append(_run_source(fetch_browser_portals(profile, enabled)))
    if profile.serpapi_api_key.strip():
        parallel_jobs.append(_run_source(fetch_serpapi_google_jobs(profile)))
    if profile.jsearch_api_key.strip():
        parallel_jobs.append(_run_source(fetch_jsearch_jobs(profile)))

    await asyncio.gather(*parallel_jobs, return_exceptions=True)
    return collected, logs
