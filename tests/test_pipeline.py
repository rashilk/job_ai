from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.database import Database
from app.models import (
    CandidateProfile,
    JobRecord,
    ResumeEducation,
    ResumeExperience,
    StructuredResume,
)
from app.services.applier import ApplyResult
from app.services.gemini_service import JobMatchResult, TailoredApplicationPackage
from app.services.pdf_parser import extract_text_from_pdf
from app.services.pipeline import run_full_pipeline
from app.services.portals import detect_page_blocker
from app.services.resume_pdf import render_resume_pdf
from app.services.sources import detect_ats_platform, passes_prefilter


def _sample_resume() -> StructuredResume:
    return StructuredResume(
        full_name="Alex Rivera",
        headline="AI Developer & Data Analyst",
        email="alex@example.com",
        phone="+1-555-0100",
        location="Remote",
        linkedin_url="https://linkedin.com/in/alexrivera",
        github_url="https://github.com/alexrivera",
        summary="IT specialist and Python/SQL developer building analytics pipelines and LLM tools.",
        skills=["Python", "SQL", "FastAPI", "Power BI", "IT Support", "Linux", "Active Directory"],
        experience=[
            ResumeExperience(
                title="IT Support & Data Analyst",
                company="CloudOps Inc",
                location="Remote",
                start_date="2023-01",
                end_date="Present",
                bullets=[
                    "Automated Tier-2 IT support ticket triage using Python and REST APIs.",
                    "Built SQL and Power BI dashboards reducing weekly reporting time by 40%.",
                ],
            )
        ],
        education=[
            ResumeEducation(
                degree="B.S. in Information Technology",
                institution="State University",
                year="2022",
            )
        ],
        certifications=["CompTIA A+", "Google Data Analytics"],
    )


def test_pdf_render_and_extract_roundtrip(tmp_path: Path) -> None:
    pdf_path = tmp_path / "test_resume.pdf"
    resume = _sample_resume()
    render_resume_pdf(resume, pdf_path)

    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 1000

    extracted = extract_text_from_pdf(pdf_path)
    assert "Alex Rivera" in extracted
    assert "CloudOps Inc" in extracted
    assert "Python" in extracted


def test_database_upsert_deduplication(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    j1 = JobRecord(
        external_id="101",
        source="remotive",
        title="Data Analyst",
        company="Acme",
        location="Worldwide",
        remote=True,
        url="https://example.com/101",
        apply_url="https://example.com/101",
        description="SQL and Python role",
    )
    inserted, existing = db.upsert_jobs([j1])
    assert inserted == 1
    assert existing == 0

    inserted2, existing2 = db.upsert_jobs([j1])
    assert inserted2 == 0
    assert existing2 == 1

    jobs = db.list_jobs()
    assert len(jobs) == 1
    assert jobs[0].title == "Data Analyst"


def test_prefilter_roles_and_exclusions() -> None:
    profile = CandidateProfile(
        target_roles=["IT", "Data Analyst", "IT Support", "AI Developer"],
        target_locations=["Remote", "Worldwide"],
        excluded_keywords=["clearance"],
    )

    good_job = JobRecord(
        external_id="1",
        source="remoteok",
        title="Junior AI Developer",
        company="OpenTech",
        location="Remote",
        remote=True,
        url="https://example.com/1",
        apply_url="https://example.com/1",
        description="Build LLM agents in Python",
        tags=["python", "ai"],
    )
    ok, _ = passes_prefilter(good_job, profile)
    assert ok is True

    excluded_job = JobRecord(
        external_id="2",
        source="greenhouse",
        title="IT Support Engineer",
        company="GovCorp",
        location="Remote",
        remote=True,
        url="https://example.com/2",
        apply_url="https://example.com/2",
        description="Requires active TS/SCI clearance",
    )
    ok2, reason2 = passes_prefilter(excluded_job, profile)
    assert ok2 is False
    assert "Excluded keyword" in reason2

    unrelated_job = JobRecord(
        external_id="3",
        source="remotive",
        title="Brand Marketing Manager",
        company="ShopCo",
        location="Worldwide",
        remote=True,
        url="https://example.com/3",
        apply_url="https://example.com/3",
        description="Manage social media ad spend",
        tags=["marketing"],
    )
    ok3, _ = passes_prefilter(unrelated_job, profile)
    assert ok3 is False


def test_india_uae_location_and_portal_detection() -> None:
    profile = CandidateProfile(
        target_roles=["IT", "Data Analyst", "IT Support", "AI Developer"],
        target_locations=["India", "UAE"],
    )

    blr_job = JobRecord(
        external_id="n1",
        source="naukri",
        title="Data Analyst",
        company="FinIndia",
        location="Bengaluru, Karnataka",
        remote=False,
        url="https://www.naukri.com/job-listings-1",
        apply_url="https://www.naukri.com/job-listings-1",
    )
    assert passes_prefilter(blr_job, profile)[0] is True

    dubai_job = JobRecord(
        external_id="ng1",
        source="naukrigulf",
        title="IT Support Engineer",
        company="GulfTech",
        location="Dubai, United Arab Emirates",
        remote=False,
        url="https://www.naukrigulf.com/job-1",
        apply_url="https://www.naukrigulf.com/job-1",
    )
    assert passes_prefilter(dubai_job, profile)[0] is True

    berlin_job = JobRecord(
        external_id="e1",
        source="indeed",
        title="IT Support Engineer",
        company="EuroCorp",
        location="Berlin, Germany",
        remote=False,
        url="https://de.indeed.com/viewjob?jk=1",
        apply_url="https://de.indeed.com/viewjob?jk=1",
    )
    assert passes_prefilter(berlin_job, profile)[0] is False

    assert detect_ats_platform("https://www.linkedin.com/jobs/view/123") == "linkedin"
    assert detect_ats_platform("https://www.naukri.com/job-1") == "naukri"
    assert detect_ats_platform("https://www.naukrigulf.com/job-1") == "naukrigulf"
    assert detect_ats_platform("https://in.indeed.com/viewjob?jk=1") == "indeed"
    assert detect_ats_platform("https://www.bayt.com/en/uae/jobs/ai-1/") == "bayt"
    assert detect_ats_platform("https://www.gulftalent.com/uae/jobs/data-1") == "gulftalent"
    assert detect_ats_platform("https://ae.talent.com/view?id=123") == "talent"
    assert "Verification/anti-bot" in detect_page_blocker("<div class='cf-turnstile'></div>", "https://in.indeed.com")

    # Portal search-query tags must not let unrelated titles slip past prefilter
    unrelated_portal_job = JobRecord(
        external_id="gt-pro",
        source="gulftalent",
        title="Public Relations Officer",
        company="SomeCo",
        location="Dubai, UAE",
        url="https://www.gulftalent.com/uae/jobs/pro-1",
        apply_url="https://www.gulftalent.com/uae/jobs/pro-1",
        tags=["AI Developer", "UAE"],
    )
    assert passes_prefilter(unrelated_portal_job, profile)[0] is False


def test_pipeline_end_to_end_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.pipeline.TAILORED_DIR", tmp_path / "tailored")
    db = Database(tmp_path / "pipe.db")

    sample_resume = _sample_resume()
    profile = CandidateProfile(
        full_name="Alex Rivera",
        email="alex@example.com",
        phone="+1-555-0100",
        gemini_api_key="test-key",
        master_resume_text="Alex Rivera IT Support & Data Analyst Python SQL",
        structured_resume=sample_resume,
        min_match_score=70,
        max_applications_per_run=5,
        auto_apply_enabled=True,
    )
    db.save_profile(profile)

    mock_jobs = [
        JobRecord(
            external_id="gh-1",
            source="greenhouse",
            title="AI Developer",
            company="TestAI",
            location="Remote",
            remote=True,
            url="https://boards.greenhouse.io/testai/jobs/1",
            apply_url="https://boards.greenhouse.io/testai/jobs/1",
            description="Python, FastAPI, LLM tooling",
            tags=["ai", "python"],
        )
    ]

    with (
        patch("app.services.pipeline.fetch_all_jobs", new=AsyncMock(return_value=(mock_jobs, ["[greenhouse:testai] fetched 1"]))),
        patch("app.services.gemini_service.GeminiService.score_job", return_value=JobMatchResult(match_score=88, match_reason="Strong Python & AI fit", matched_skills=["Python", "FastAPI"], missing_skills=[])),
        patch("app.services.gemini_service.GeminiService.tailor_for_job", return_value=TailoredApplicationPackage(tailored_resume=sample_resume, tailored_summary="Emphasized Python & LLM work.", cover_letter="Dear TestAI team...")),
        patch("app.services.pipeline.apply_to_job", new=AsyncMock(return_value=ApplyResult(status="applied", notes="Successfully submitted via Greenhouse."))),
    ):
        run_id = asyncio.run(run_full_pipeline(db))

    runs = db.list_runs()
    assert runs[0]["id"] == run_id
    assert runs[0]["status"] == "completed"
    assert runs[0]["applied_count"] == 1

    saved_jobs = db.list_jobs()
    assert len(saved_jobs) == 1
    assert saved_jobs[0].status == "applied"
    assert saved_jobs[0].match_score == 88
    assert Path(saved_jobs[0].tailored_resume_path).exists()


def _register_user(client: TestClient, email: str = "alex@example.com", password: str = "pass123", full_name: str = "Alex Rivera") -> int:
    resp = client.post("/api/auth/register", json={"email": email, "password": password, "full_name": full_name})
    assert resp.status_code == 200
    return int(resp.json()["data"]["user"]["id"])


def test_fastapi_routes_upload_and_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    test_db = Database(tmp_path / "api.db")
    monkeypatch.setattr("app.main.db", test_db)
    monkeypatch.setattr("app.main.UPLOADS_DIR", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir(parents=True, exist_ok=True)

    # Create a real PDF to upload
    pdf_file = tmp_path / "sample.pdf"
    render_resume_pdf(_sample_resume(), pdf_file)

    from app.main import app

    client = TestClient(app)
    assert client.get("/api/health").json() == {"status": "ok"}
    _register_user(client)

    with patch("app.main.GeminiService.parse_resume", return_value=_sample_resume()):
        with pdf_file.open("rb") as fh:
            resp = client.post("/api/resume/upload", files={"file": ("resume.pdf", fh, "application/pdf")})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["data"]["parsed"] is True

    stats = client.get("/api/stats").json()
    assert stats["total"] == 0

    # Insert 3 jobs and verify bulk delete + delete all
    test_db.upsert_jobs([
        JobRecord(external_id="d1", source="naukri", title="IT Support", company="A", location="India", url="https://a", apply_url="https://a"),
        JobRecord(external_id="d2", source="indeed", title="Data Analyst", company="B", location="Dubai", url="https://b", apply_url="https://b"),
        JobRecord(external_id="d3", source="linkedin", title="AI Developer", company="C", location="Remote", url="https://c", apply_url="https://c"),
    ])
    jobs = client.get("/api/jobs").json()
    assert len(jobs) == 3

    del_bulk = client.post("/api/jobs/delete-bulk", json={"job_ids": [jobs[0]["id"], jobs[1]["id"]]}).json()
    assert del_bulk["data"]["deleted"] == 2
    assert len(client.get("/api/jobs").json()) == 1

    del_all = client.delete("/api/jobs").json()
    assert del_all["data"]["deleted"] == 1
    assert client.get("/api/jobs").json() == []

    stop_res = client.post("/api/runs/stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["ok"] is True


def test_pipeline_cancel_marks_stopped(tmp_path: Path) -> None:
    db = Database(tmp_path / "cancel.db")
    db.save_profile(
        CandidateProfile(
            full_name="Alex Rivera",
            email="alex@example.com",
            gemini_api_key="test-key",
            master_resume_text="Alex Rivera IT Support",
            structured_resume=_sample_resume(),
        )
    )
    cancel_event = asyncio.Event()
    cancel_event.set()
    run_id = asyncio.run(run_full_pipeline(db, cancel_event=cancel_event))
    runs = db.list_runs()
    assert runs[0]["id"] == run_id
    assert runs[0]["status"] == "stopped"


def test_gemini_retries_temporary_503(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from app.services.gemini_service import GeminiService

    calls = {"n": 0}

    def fake_generate_content(**kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("503 UNAVAILABLE. Spikes in demand are usually temporary.")
        return SimpleNamespace(text='{"match_score": 85, "match_reason": "Good fit", "matched_skills": ["Python"], "missing_skills": []}')

    fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))
    monkeypatch.setattr("app.services.gemini_service.time.sleep", lambda _s: None)
    svc = GeminiService(api_key="test-key", model="gemini-3.5-flash-lite")
    monkeypatch.setattr(svc, "_client", lambda: fake_client)

    res = svc._generate_json("test prompt", JobMatchResult)
    assert calls["n"] == 3
    assert res.match_score == 85


def test_manual_job_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    test_db = Database(tmp_path / "manual.db")
    monkeypatch.setattr("app.main.db", test_db)
    from app.main import app

    client = TestClient(app)
    _register_user(client)
    resp = client.post(
        "/api/jobs/manual",
        json={
            "title": "AI Developer",
            "company": "GulfAI",
            "location": "Dubai, UAE",
            "source": "naukrigulf",
            "url": "https://www.naukrigulf.com/ai-dev-123",
            "description": "Build Python LLM services",
            "auto_tailor": False,
        },
    )
    assert resp.status_code == 200
    jobs = client.get("/api/jobs").json()
    assert len(jobs) == 1
    assert jobs[0]["source"] == "naukrigulf"


def test_cover_letter_generator_and_pdf_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.gemini_service import GeneratedCoverLetter

    test_db = Database(tmp_path / "cl.db")
    test_db.save_profile(
        CandidateProfile(
            full_name="Alex Rivera",
            email="alex@example.com",
            phone="+971-50-000-0000",
            location="Dubai, UAE",
            gemini_api_key="test-key",
            master_resume_text="Alex Rivera Python SQL FastAPI AI Developer",
            structured_resume=_sample_resume(),
        )
    )
    test_db.upsert_jobs([
        JobRecord(
            external_id="cl-1",
            source="bayt",
            title="AI Developer",
            company="DubaiAI",
            location="Dubai, UAE",
            url="https://www.bayt.com/en/uae/jobs/ai-1/",
            apply_url="https://www.bayt.com/en/uae/jobs/ai-1/",
            description="Build FastAPI LLM services and SQL pipelines.",
        )
    ])
    job_id = test_db.list_jobs()[0].id

    monkeypatch.setattr("app.main.db", test_db)
    monkeypatch.setattr("app.main.TAILORED_DIR", tmp_path / "tailored")
    from app.main import app

    client = TestClient(app)
    _register_user(client)
    mock_cl = GeneratedCoverLetter(
        subject="Application for AI Developer — Alex Rivera",
        cover_letter="Dear Hiring Team,\n\nI am excited to apply for the AI Developer role at DubaiAI.\n\nSincerely,\nAlex Rivera",
        key_highlights=["Python & FastAPI backend experience", "SQL data pipelines"],
    )

    with patch("app.main.GeminiService.generate_cover_letter", return_value=mock_cl):
        gen_resp = client.post(f"/api/jobs/{job_id}/cover-letter", json={"tone": "professional"})
        assert gen_resp.status_code == 200
        assert "DubaiAI" in gen_resp.json()["data"]["cover_letter"]

        standalone_resp = client.post(
            "/api/cover-letter/generate",
            json={"title": "Data Analyst", "company": "Careem", "description": "SQL and Power BI"},
        )
        assert standalone_resp.status_code == 200
        assert standalone_resp.json()["data"]["subject"].startswith("Application")

    save_resp = client.put(f"/api/jobs/{job_id}/cover-letter", json={"cover_letter": "Edited letter body.\n\nRegards,\nAlex Rivera"})
    assert save_resp.status_code == 200

    pdf_resp = client.get(f"/api/jobs/{job_id}/cover-letter-pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content[:4] == b"%PDF"

    standalone_pdf = client.post(
        "/api/cover-letter/pdf",
        json={"title": "Data Analyst", "company": "Careem", "cover_letter": "Custom standalone letter."},
    )
    assert standalone_pdf.status_code == 200
    assert standalone_pdf.content[:4] == b"%PDF"


def test_ats_gap_analysis_and_build_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.gemini_service import AtsGapAnalysis, AtsGapItem, BuiltAtsResumeResult

    test_db = Database(tmp_path / "ats.db")
    test_db.save_profile(
        CandidateProfile(
            full_name="Alex Rivera",
            email="alex@example.com",
            location="Dubai, UAE",
            gemini_api_key="test-key",
            master_resume_text="Alex Rivera Python SQL IT Support",
            structured_resume=_sample_resume(),
        )
    )
    test_db.upsert_jobs([
        JobRecord(
            external_id="ats-1",
            source="bayt",
            title="AI Developer",
            company="DubaiAI",
            location="Dubai, UAE",
            url="https://www.bayt.com/en/uae/jobs/ai-2/",
            apply_url="https://www.bayt.com/en/uae/jobs/ai-2/",
            description="Requires Python, FastAPI, Docker, and RAG pipelines.",
        )
    ])
    job_id = test_db.list_jobs()[0].id

    monkeypatch.setattr("app.main.db", test_db)
    monkeypatch.setattr("app.main.TAILORED_DIR", tmp_path / "tailored")
    from app.main import app

    client = TestClient(app)
    _register_user(client)

    mock_analysis = AtsGapAnalysis(
        current_ats_score=65,
        projected_ats_score=90,
        summary_assessment="Strong Python base; adding Docker and RAG raises ATS score to 90%.",
        matched_keywords=["Python", "FastAPI"],
        missing_keywords=["Docker", "RAG"],
        gaps=[
            AtsGapItem(
                category="Technical Skill",
                gap_title="Docker Containerization",
                jd_requirement="Deploy FastAPI services in Docker",
                why_missing="Docker is not explicitly listed in Skills.",
                suggested_skill="Docker",
                suggested_bullet="Containerized FastAPI AI services using Docker for reproducible deployment.",
                estimated_score_boost=12,
                requires_candidate_confirmation=True,
            )
        ],
    )

    with patch("app.main.GeminiService.analyze_ats_gaps", return_value=mock_analysis):
        resp = client.post("/api/ats/analyze", json={"job_id": job_id, "title": "AI Developer", "company": "DubaiAI", "description": "Python FastAPI Docker RAG"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["current_ats_score"] == 65
        assert data["projected_ats_score"] == 90
        assert len(data["gaps"]) == 1

    mock_built = BuiltAtsResumeResult(
        ats_resume=_sample_resume(),
        final_ats_score=90,
        changes_made=["Added Docker to Skills", "Included FastAPI containerization bullet"],
    )
    with patch("app.main.GeminiService.build_ats_resume_with_points", return_value=mock_built):
        build_resp = client.post(
            "/api/ats/build-pdf",
            json={
                "job_id": job_id,
                "title": "AI Developer",
                "company": "DubaiAI",
                "description": "Python FastAPI Docker RAG",
                "approved_skills": ["Docker"],
                "approved_bullets": ["Containerized FastAPI AI services using Docker."],
            },
        )
        assert build_resp.status_code == 200
        bdata = build_resp.json()["data"]
        assert bdata["final_ats_score"] == 90

        pdf_resp = client.get(bdata["pdf_url"])
        assert pdf_resp.status_code == 200
        assert pdf_resp.content[:4] == b"%PDF"

    updated_job = test_db.get_job(job_id)
    assert updated_job is not None
    assert updated_job.match_score == 90
    assert updated_job.status == "tailored"


def test_applied_jobs_preserved_on_delete_and_deduplicated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    test_db = Database(tmp_path / "applied_keep.db")
    monkeypatch.setattr("app.main.db", test_db)
    from app.main import app

    client = TestClient(app)
    _register_user(client)
    test_db.upsert_jobs([
        JobRecord(
            external_id="app-1",
            source="linkedin",
            title="AI Developer",
            company="GulfTech",
            location="Dubai, UAE",
            url="https://linkedin.com/jobs/view/100",
            apply_url="https://linkedin.com/jobs/view/100",
        ),
        JobRecord(
            external_id="new-2",
            source="bayt",
            title="IT Support Specialist",
            company="DesertNet",
            location="Abu Dhabi, UAE",
            url="https://bayt.com/en/uae/jobs/200",
            apply_url="https://bayt.com/en/uae/jobs/200",
        ),
    ])

    jobs = test_db.list_jobs()
    applied_id = next(j.id for j in jobs if j.external_id == "app-1")
    other_id = next(j.id for j in jobs if j.external_id == "new-2")
    assert client.post(f"/api/jobs/{applied_id}/mark-applied").status_code == 200

    # Active queue hides applied job; applied filter returns it
    assert [j["id"] for j in client.get("/api/jobs?status=active").json()] == [other_id]
    assert [j["id"] for j in client.get("/api/jobs?status=applied").json()] == [applied_id]

    # Bulk delete and delete-all must preserve applied jobs
    bulk_res = client.post("/api/jobs/delete-bulk", json={"job_ids": [applied_id, other_id]}).json()
    assert bulk_res["data"]["deleted"] == 1
    assert [j["id"] for j in client.get("/api/jobs?status=all").json()] == [applied_id]

    test_db.upsert_jobs([
        JobRecord(
            external_id="new-3",
            source="talent",
            title="Data Analyst",
            company="DataCo",
            location="India",
            url="https://in.talent.com/view?id=3",
            apply_url="https://in.talent.com/view?id=3",
        )
    ])
    del_all_res = client.delete("/api/jobs").json()
    assert del_all_res["data"]["deleted"] == 1
    assert [j["id"] for j in client.get("/api/jobs?status=all").json()] == [applied_id]

    # Re-fetching the same job from a different portal or with UTM params must be skipped
    dup_same_title = JobRecord(
        external_id="bayt-clone-999",
        source="bayt",
        title="AI Developer!",
        company="GulfTech",
        location="Dubai, UAE",
        url="https://bayt.com/en/uae/jobs/ai-dev-999?utm_source=test",
        apply_url="https://bayt.com/en/uae/jobs/ai-dev-999?utm_source=test",
    )
    ins, ex = test_db.upsert_jobs([dup_same_title])
    assert ins == 0
    assert ex == 1
    assert test_db.is_already_applied(dup_same_title) is True


def test_vercel_entrypoint_and_env_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from api.index import app as vercel_app

    monkeypatch.setattr("app.main.db", Database(tmp_path / "vercel_test.db"))
    client = TestClient(vercel_app)
    env_data = client.get("/api/env").json()
    assert "vercel" in env_data
    assert "persistent_db" in env_data
    assert env_data["db_backend"] in ("sqlite", "postgres", "supabase")

    _register_user(client, email="verceluser@example.com")
    monkeypatch.setattr("app.main.IS_VERCEL", True)
    monkeypatch.setattr("app.services.portals.IS_VERCEL", True)
    login_resp = client.post("/api/browser/login")
    assert login_resp.status_code == 400
    assert "locally" in login_resp.json()["detail"].lower()

    import typing
    import app.main as main_mod
    for route in main_mod.app.routes:
        endpoint = getattr(route, "endpoint", None)
        if endpoint is not None:
            typing.get_type_hints(endpoint)


def test_supabase_rest_backend_fallback_and_crud(tmp_path: Path) -> None:
    import json
    import httpx
    from urllib.parse import parse_qs

    # 1. Missing tables -> safe SQLite fallback with clear db_error
    missing_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            404,
            json={"code": "PGRST205", "message": "Could not find the table 'public.profile' in the schema cache"},
        )
    )
    fallback_db = Database(
        db_path=tmp_path / "fallback.db",
        supabase_url="https://example.supabase.co",
        supabase_key="sb_test_key",
        sb_transport=missing_transport,
    )
    assert fallback_db.is_supabase is False
    assert "supabase_schema.sql" in fallback_db.db_error

    # 2. In-memory mock PostgREST server for users, profile, jobs, and runs
    store: dict[str, list[dict]] = {"users": [], "profile": [], "jobs": [], "runs": []}
    counters = {"users": 0, "jobs": 0, "runs": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        table = request.url.path.rsplit("/", 1)[-1]
        qs = parse_qs(request.url.query.decode() if isinstance(request.url.query, bytes) else str(request.url.query))
        rows = store[table]

        def matches(row: dict) -> bool:
            for k, vals in qs.items():
                if k in ("select", "order", "limit", "offset", "on_conflict"):
                    continue
                val = vals[0]
                if val.startswith("eq."):
                    target = val[3:]
                    if str(row.get(k)) != target:
                        return False
                elif val.startswith("neq."):
                    target = val[4:]
                    if str(row.get(k)) == target:
                        return False
                elif val.startswith("in.(") and val.endswith(")"):
                    allowed = {x.strip() for x in val[4:-1].split(",") if x.strip()}
                    if str(row.get(k)) not in allowed:
                        return False
            return True

        if request.method == "GET":
            matched = [dict(r) for r in rows if matches(r)]
            if "limit" in qs:
                offset = int(qs.get("offset", ["0"])[0])
                limit = int(qs["limit"][0])
                matched = matched[offset : offset + limit]
            return httpx.Response(200, json=matched)

        if request.method == "POST":
            payload = json.loads(request.content.decode("utf-8"))
            items = payload if isinstance(payload, list) else [payload]
            created: list[dict] = []
            for item in items:
                if table == "profile":
                    rows[:] = [r for r in rows if r.get("user_id") != item.get("user_id")]
                    rows.append(dict(item))
                    created.append(dict(item))
                else:
                    counters[table] += 1
                    new_row = {"id": counters[table], **item}
                    rows.append(new_row)
                    created.append(dict(new_row))
            return httpx.Response(201, json=created)

        if request.method == "PATCH":
            patch_data = json.loads(request.content.decode("utf-8"))
            updated: list[dict] = []
            for r in rows:
                if matches(r):
                    r.update(patch_data)
                    updated.append(dict(r))
            return httpx.Response(200, json=updated)

        if request.method == "DELETE":
            deleted = [dict(r) for r in rows if matches(r)]
            store[table] = [r for r in rows if not matches(r)]
            return httpx.Response(200, json=deleted)

        return httpx.Response(405, json={"error": "method not allowed"})

    sb_db = Database(
        db_path=tmp_path / "unused.db",
        supabase_url="https://example.supabase.co",
        supabase_key="sb_test_key",
        sb_transport=httpx.MockTransport(handler),
    )
    assert sb_db.is_supabase is True
    assert sb_db.db_error == ""

    prof = sb_db.get_profile()
    prof.full_name = "Mohammed Rashil"
    sb_db.save_profile(prof)
    assert sb_db.get_profile().full_name == "Mohammed Rashil"

    job1 = JobRecord(
        external_id="sb-1",
        source="linkedin",
        title="AI Developer",
        company="CloudUAE",
        location="Dubai",
        url="https://example.com/1",
        apply_url="https://example.com/1/apply",
    )
    job2 = JobRecord(
        external_id="sb-2",
        source="naukrigulf",
        title="Data Analyst",
        company="FinData",
        location="Abu Dhabi",
        url="https://example.com/2",
        apply_url="https://example.com/2/apply",
    )
    ins, ex = sb_db.upsert_jobs([job1, job2, job1])
    assert (ins, ex) == (2, 1)

    sb_db.update_job(1, status="applied", match_score=91, matched_skills=["Python"])
    stats = sb_db.get_stats()
    assert stats["total"] == 2
    assert stats["applied"] == 1
    assert len(sb_db.list_jobs(status="applied")) == 1
    assert len(sb_db.list_jobs(status="active")) == 1
    assert sb_db.is_already_applied(job1) is True

    # delete_all_jobs keeps applied history intact
    assert sb_db.delete_all_jobs() == 1
    assert sb_db.get_stats()["applied"] == 1

    run_id = sb_db.create_run()
    sb_db.update_run(run_id, logs=["step 1"], fetched_count=2)
    assert sb_db.stop_stale_runs() == 1
    runs = sb_db.list_runs()
    assert runs[0]["status"] == "stopped"
    assert runs[0]["logs"] == ["step 1"]
    assert sb_db.clear_runs() == 1


def test_multi_user_auth_isolation_and_legacy_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3
    from app.auth import hash_password

    # Verify legacy single-user SQLite DB migrates cleanly to user_id=1
    legacy_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_path)
    conn.execute("CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK (id = 1), data_json TEXT NOT NULL, updated_at TEXT NOT NULL)")
    conn.execute(
        "INSERT INTO profile (id, data_json, updated_at) VALUES (1, ?, ?)",
        (CandidateProfile(full_name="Legacy Owner", master_resume_text="Python SQL Legacy Resume").model_dump_json(), "2026-01-01"),
    )
    conn.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, external_id TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, company TEXT NOT NULL, location TEXT DEFAULT '', remote INTEGER DEFAULT 1, url TEXT NOT NULL, apply_url TEXT NOT NULL, description TEXT DEFAULT '', tags_json TEXT DEFAULT '[]', published_at TEXT DEFAULT '', match_score INTEGER DEFAULT 0, match_reason TEXT DEFAULT '', matched_skills_json TEXT DEFAULT '[]', missing_skills_json TEXT DEFAULT '[]', status TEXT DEFAULT 'discovered', tailored_resume_path TEXT DEFAULT '', tailored_summary TEXT DEFAULT '', cover_letter TEXT DEFAULT '', application_notes TEXT DEFAULT '', screenshot_path TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(source, external_id))"
    )
    conn.execute(
        "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT DEFAULT '', status TEXT NOT NULL, fetched_count INTEGER DEFAULT 0, matched_count INTEGER DEFAULT 0, tailored_count INTEGER DEFAULT 0, applied_count INTEGER DEFAULT 0, manual_action_count INTEGER DEFAULT 0, logs_json TEXT DEFAULT '[]', error TEXT DEFAULT '')"
    )
    conn.commit()
    conn.close()

    test_db = Database(legacy_path)
    assert "Legacy Resume" in test_db.get_profile(user_id=1).master_resume_text

    monkeypatch.setattr("app.main.db", test_db)
    monkeypatch.setattr("app.main.UPLOADS_DIR", tmp_path / "uploads")
    (tmp_path / "uploads").mkdir(parents=True, exist_ok=True)
    from app.main import app

    # Unauthenticated access is blocked cleanly
    anon_client = TestClient(app)
    assert anon_client.get("/api/auth/me").json()["authenticated"] is False
    assert anon_client.get("/api/profile").status_code == 401
    assert anon_client.get("/api/jobs").status_code == 401

    # Register Friend 1 (id=1 inherits legacy DB) & Friend 2 (isolated workspace)
    c1 = TestClient(app)
    uid1 = _register_user(c1, email="owner@example.com", password="pw11", full_name="Rashil")
    assert uid1 == 1
    assert "Legacy Resume" in c1.get("/api/profile").json()["master_resume_text"]

    c2 = TestClient(app)
    uid2 = _register_user(c2, email="friend@example.com", password="pw22", full_name="Friend Two")
    assert uid2 == 2
    assert c2.get("/api/profile").json()["master_resume_text"] == ""
    assert c2.get("/api/jobs").json() == []

    # Friend 1 adds a job; Friend 2 cannot see or mark it applied
    r_add = c1.post(
        "/api/jobs/manual",
        json={"title": "AI Engineer", "company": "AlphaCo", "url": "https://alpha.example/1", "auto_tailor": False},
    )
    assert r_add.status_code == 200
    job1_id = c1.get("/api/jobs").json()[0]["id"]
    assert c2.get("/api/jobs").json() == []
    assert c2.post(f"/api/jobs/{job1_id}/mark-applied").status_code == 404

    # Sign out Friend 1 -> blocked, then sign back in -> persisted resume & jobs remain
    assert c1.post("/api/auth/logout").status_code == 200
    assert c1.get("/api/profile").status_code == 401
    login_res = c1.post("/api/auth/login", json={"email": "owner@example.com", "password": "pw11"})
    assert login_res.status_code == 200
    assert len(c1.get("/api/jobs").json()) == 1
    assert "Legacy Resume" in c1.get("/api/profile").json()["master_resume_text"]
    assert hash_password("pw11").startswith("pbkdf2_sha256$")

    html = anon_client.get("/").text
    for elem_id in ("countryFilter", "sortFilter", "appliedCountryFilter", "appliedSortFilter", "loginForm", "registerForm"):
        assert f'id="{elem_id}"' in html
