from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from app.config import DB_PATH
from app.models import CandidateProfile, JobRecord


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _norm_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        path = parsed.path.rstrip("/")
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    return raw.rstrip("/").lower()


class Database:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    data_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    external_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    location TEXT DEFAULT '',
                    remote INTEGER DEFAULT 1,
                    url TEXT NOT NULL,
                    apply_url TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    published_at TEXT DEFAULT '',
                    match_score INTEGER DEFAULT 0,
                    match_reason TEXT DEFAULT '',
                    matched_skills_json TEXT DEFAULT '[]',
                    missing_skills_json TEXT DEFAULT '[]',
                    status TEXT DEFAULT 'discovered',
                    tailored_resume_path TEXT DEFAULT '',
                    tailored_summary TEXT DEFAULT '',
                    cover_letter TEXT DEFAULT '',
                    application_notes TEXT DEFAULT '',
                    screenshot_path TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source, external_id)
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    fetched_count INTEGER DEFAULT 0,
                    matched_count INTEGER DEFAULT 0,
                    tailored_count INTEGER DEFAULT 0,
                    applied_count INTEGER DEFAULT 0,
                    manual_action_count INTEGER DEFAULT 0,
                    logs_json TEXT DEFAULT '[]',
                    error TEXT DEFAULT ''
                );
                """
            )

    def get_profile(self) -> CandidateProfile:
        with self._connect() as conn:
            row = conn.execute("SELECT data_json FROM profile WHERE id = 1").fetchone()
            if not row:
                default = CandidateProfile()
                self.save_profile(default)
                return default
            return CandidateProfile.model_validate_json(row["data_json"])

    def save_profile(self, profile: CandidateProfile) -> CandidateProfile:
        payload = profile.model_dump_json()
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO profile (id, data_json, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at
                """,
                (payload, now),
            )
        return profile

    def upsert_jobs(self, jobs: list[JobRecord]) -> tuple[int, int]:
        """Insert new jobs while deduplicating against existing, active, and already-applied jobs."""
        inserted = 0
        existing = 0
        now = _utc_now()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, external_id, title, company, url, apply_url FROM jobs"
            ).fetchall()
            seen_ext: set[tuple[str, str]] = {(r["source"], r["external_id"]) for r in rows}
            seen_sig: set[tuple[str, str]] = {
                (_norm_text(r["company"]), _norm_text(r["title"]))
                for r in rows
                if _norm_text(r["company"]) and _norm_text(r["title"])
            }
            seen_urls: set[str] = set()
            for r in rows:
                for u in (r["apply_url"], r["url"]):
                    nu = _norm_url(u)
                    if nu:
                        seen_urls.add(nu)

            for job in jobs:
                ext_key = (job.source, job.external_id)
                sig_key = (_norm_text(job.company), _norm_text(job.title))
                nu_apply = _norm_url(job.apply_url)
                nu_url = _norm_url(job.url)

                if (
                    ext_key in seen_ext
                    or (sig_key[0] and sig_key[1] and sig_key in seen_sig)
                    or (nu_apply and nu_apply in seen_urls)
                    or (nu_url and nu_url in seen_urls)
                ):
                    existing += 1
                    continue

                conn.execute(
                    """
                    INSERT INTO jobs (
                        external_id, source, title, company, location, remote,
                        url, apply_url, description, tags_json, published_at,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?)
                    """,
                    (
                        job.external_id,
                        job.source,
                        job.title,
                        job.company,
                        job.location,
                        1 if job.remote else 0,
                        job.url,
                        job.apply_url,
                        job.description,
                        json.dumps(job.tags),
                        job.published_at,
                        now,
                        now,
                    ),
                )
                seen_ext.add(ext_key)
                if sig_key[0] and sig_key[1]:
                    seen_sig.add(sig_key)
                if nu_apply:
                    seen_urls.add(nu_apply)
                if nu_url:
                    seen_urls.add(nu_url)
                inserted += 1
        return inserted, existing

    def is_already_applied(self, job: JobRecord) -> bool:
        """Return True if an applied job already matches this external_id, URL, or company+title."""
        sig_key = (_norm_text(job.company), _norm_text(job.title))
        nu_apply = _norm_url(job.apply_url)
        nu_url = _norm_url(job.url)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, external_id, title, company, url, apply_url FROM jobs WHERE status = 'applied'"
            ).fetchall()
        for r in rows:
            if (r["source"], r["external_id"]) == (job.source, job.external_id):
                return True
            if sig_key[0] and sig_key[1] and (_norm_text(r["company"]), _norm_text(r["title"])) == sig_key:
                return True
            for existing_u in (_norm_url(r["apply_url"]), _norm_url(r["url"])):
                if existing_u and (existing_u == nu_apply or existing_u == nu_url):
                    return True
        return False

    def _row_to_job(self, row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            external_id=row["external_id"],
            source=row["source"],
            title=row["title"],
            company=row["company"],
            location=row["location"],
            remote=bool(row["remote"]),
            url=row["url"],
            apply_url=row["apply_url"],
            description=row["description"],
            tags=json.loads(row["tags_json"] or "[]"),
            published_at=row["published_at"] or "",
            match_score=row["match_score"] or 0,
            match_reason=row["match_reason"] or "",
            matched_skills=json.loads(row["matched_skills_json"] or "[]"),
            missing_skills=json.loads(row["missing_skills_json"] or "[]"),
            status=row["status"],
            tailored_resume_path=row["tailored_resume_path"] or "",
            tailored_summary=row["tailored_summary"] or "",
            cover_letter=row["cover_letter"] or "",
            application_notes=row["application_notes"] or "",
            screenshot_path=row["screenshot_path"] or "",
            updated_at=row["updated_at"] or "",
        )

    def list_jobs(self, status: Optional[str] = None, limit: int = 200) -> list[JobRecord]:
        with self._connect() as conn:
            if status == "active":
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status != 'applied' ORDER BY match_score DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            elif status == "applied":
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = 'applied' ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            elif status and status != "all":
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = ? ORDER BY match_score DESC, id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY match_score DESC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def get_job(self, job_id: int) -> Optional[JobRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row else None

    def update_job(self, job_id: int, **fields: Any) -> Optional[JobRecord]:
        if not fields:
            return self.get_job(job_id)

        mapped: dict[str, Any] = {}
        for key, value in fields.items():
            if key in ("tags", "matched_skills", "missing_skills"):
                mapped[f"{key}_json"] = json.dumps(value)
            elif key == "remote":
                mapped["remote"] = 1 if value else 0
            else:
                mapped[key] = value
        mapped["updated_at"] = _utc_now()

        assignments = ", ".join(f"{col} = ?" for col in mapped.keys())
        values = list(mapped.values()) + [job_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        return self.get_job(job_id)

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status").fetchall()
            counts = {row["status"]: row["cnt"] for row in rows}
            total = sum(counts.values())
            return {
                "total": total,
                "discovered": counts.get("discovered", 0),
                "matched": counts.get("matched", 0),
                "tailored": counts.get("tailored", 0),
                "applied": counts.get("applied", 0),
                "needs_manual_action": counts.get("needs_manual_action", 0),
                "filtered_out": counts.get("filtered_out", 0),
                "failed": counts.get("failed", 0),
            }

    def create_run(self) -> int:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, 'running')",
                (now,),
            )
            return int(cur.lastrowid)

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        mapped: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "logs":
                mapped["logs_json"] = json.dumps(v)
            else:
                mapped[k] = v
        assignments = ", ".join(f"{col} = ?" for col in mapped.keys())
        values = list(mapped.values()) + [run_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", values)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            result = []
            for r in rows:
                result.append(
                    {
                        "id": r["id"],
                        "started_at": r["started_at"],
                        "finished_at": r["finished_at"],
                        "status": r["status"],
                        "fetched_count": r["fetched_count"],
                        "matched_count": r["matched_count"],
                        "tailored_count": r["tailored_count"],
                        "applied_count": r["applied_count"],
                        "manual_action_count": r["manual_action_count"],
                        "logs": json.loads(r["logs_json"] or "[]"),
                        "error": r["error"] or "",
                    }
                )
            return result

    def delete_jobs(self, job_ids: list[int], include_applied: bool = False) -> int:
        if not job_ids:
            return 0
        placeholders = ", ".join("?" for _ in job_ids)
        guard = "" if include_applied else " AND status != 'applied'"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT tailored_resume_path, screenshot_path FROM jobs WHERE id IN ({placeholders}){guard}",
                job_ids,
            ).fetchall()
            for r in rows:
                for path_str in (r["tailored_resume_path"], r["screenshot_path"]):
                    if path_str:
                        try:
                            Path(path_str).unlink(missing_ok=True)
                        except OSError:
                            pass
            cur = conn.execute(f"DELETE FROM jobs WHERE id IN ({placeholders}){guard}", job_ids)
            return int(cur.rowcount)

    def delete_all_jobs(self) -> int:
        """Delete all non-applied jobs while preserving applied job history."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tailored_resume_path, screenshot_path FROM jobs WHERE status != 'applied'"
            ).fetchall()
            for r in rows:
                for path_str in (r["tailored_resume_path"], r["screenshot_path"]):
                    if path_str:
                        try:
                            Path(path_str).unlink(missing_ok=True)
                        except OSError:
                            pass
            cur = conn.execute("DELETE FROM jobs WHERE status != 'applied'")
            return int(cur.rowcount)

    def clear_runs(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM runs WHERE status != 'running'")
            return int(cur.rowcount)

    def stop_stale_runs(self) -> int:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = 'stopped', finished_at = ?, error = 'Server restarted while run was active.' WHERE status = 'running'",
                (now,),
            )
            return int(cur.rowcount)
