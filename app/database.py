from __future__ import annotations

import json
import re
import sqlite3
import ssl
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from app.config import DB_PATH, get_database_url, get_supabase_key, get_supabase_url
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


class _CursorWrapper:
    def __init__(self, cursor: Any, is_pg: bool) -> None:
        self._cur = cursor
        self._is_pg = is_pg

    def _to_dict(self, row: Any) -> Optional[dict[str, Any]]:
        if row is None:
            return None
        if not self._is_pg:
            return dict(row)
        cols = [d[0] for d in self._cur.description]
        return dict(zip(cols, row))

    def fetchone(self) -> Optional[dict[str, Any]]:
        return self._to_dict(self._cur.fetchone())

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cur.fetchall()
        if not self._is_pg:
            return [dict(r) for r in rows]
        cols = [d[0] for d in self._cur.description]
        return [dict(zip(cols, r)) for r in rows]

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount)

    @property
    def lastrowid(self) -> int:
        return int(self._cur.lastrowid)


class _SessionWrapper:
    def __init__(self, conn: Any, is_pg: bool) -> None:
        self._conn = conn
        self._is_pg = is_pg

    def execute(self, sql: str, params: Any = ()) -> _CursorWrapper:
        if self._is_pg:
            pg_sql = sql.replace("?", "%s")
            cur = self._conn.cursor()
            cur.execute(pg_sql, tuple(params))
            return _CursorWrapper(cur, is_pg=True)
        cur = self._conn.execute(sql, params)
        return _CursorWrapper(cur, is_pg=False)


def _unlink_job_artifacts(rows: list[dict[str, Any]]) -> None:
    for r in rows:
        for path_str in (r.get("tailored_resume_path"), r.get("screenshot_path")):
            if path_str:
                try:
                    Path(path_str).unlink(missing_ok=True)
                except OSError:
                    pass


def _map_job_fields(fields: dict[str, Any]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for key, value in fields.items():
        if key in ("tags", "matched_skills", "missing_skills"):
            mapped[f"{key}_json"] = json.dumps(value)
        elif key == "remote":
            mapped["remote"] = 1 if value else 0
        else:
            mapped[key] = value
    mapped["updated_at"] = _utc_now()
    return mapped


def _map_run_fields(fields: dict[str, Any]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for key, value in fields.items():
        if key == "logs":
            mapped["logs_json"] = json.dumps(value)
        else:
            mapped[key] = value
    return mapped


def _row_to_run(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "started_at": r["started_at"],
        "finished_at": r.get("finished_at") or "",
        "status": r["status"],
        "fetched_count": r.get("fetched_count") or 0,
        "matched_count": r.get("matched_count") or 0,
        "tailored_count": r.get("tailored_count") or 0,
        "applied_count": r.get("applied_count") or 0,
        "manual_action_count": r.get("manual_action_count") or 0,
        "logs": json.loads(r.get("logs_json") or "[]"),
        "error": r.get("error") or "",
    }


class Database:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        database_url: Optional[str] = None,
        supabase_url: Optional[str] = None,
        supabase_key: Optional[str] = None,
        sb_transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        resolved_url = (database_url if database_url is not None else (get_database_url() if db_path is None else "")).strip()
        resolved_sb_url = (supabase_url if supabase_url is not None else (get_supabase_url() if db_path is None else "")).strip().rstrip("/")
        resolved_sb_key = (supabase_key if supabase_key is not None else (get_supabase_key() if db_path is None else "")).strip()

        self.database_url = resolved_url
        self.supabase_url = resolved_sb_url
        self.supabase_key = resolved_sb_key
        self.is_pg = bool(resolved_url.startswith(("postgres://", "postgresql://")))
        self.is_supabase = False
        self.pg_error = ""
        self.db_error = ""
        self.db_path = db_path or DB_PATH
        self._sb_client: Optional[httpx.Client] = None

        if self.is_pg:
            try:
                self._init_schema()
                return
            except Exception as exc:
                self.pg_error = str(exc)
                self.db_error = str(exc)
                print(f"[DB] Postgres connection failed on startup, falling back to SQLite: {exc}", flush=True)
                self.is_pg = False

        if self.supabase_url and self.supabase_key:
            try:
                self._sb_client = httpx.Client(
                    base_url=f"{self.supabase_url}/rest/v1",
                    headers={
                        "apikey": self.supabase_key,
                        "Authorization": f"Bearer {self.supabase_key}",
                        "Content-Type": "application/json",
                    },
                    timeout=20.0,
                    transport=sb_transport,
                )
                self._check_supabase_schema()
                self.is_supabase = True
                return
            except Exception as exc:
                self.db_error = str(exc)
                print(f"[DB] Supabase REST connection failed on startup, falling back to SQLite: {exc}", flush=True)
                if self._sb_client is not None:
                    self._sb_client.close()
                    self._sb_client = None
                self.is_supabase = False

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _sb_request(
        self,
        method: str,
        table: str,
        *,
        params: Optional[dict[str, str]] = None,
        json_body: Any = None,
        prefer: Optional[str] = None,
    ) -> httpx.Response:
        assert self._sb_client is not None
        headers = {"Prefer": prefer} if prefer else None
        resp = self._sb_client.request(method, f"/{table}", params=params, json=json_body, headers=headers)
        if resp.status_code == 404 or "PGRST205" in resp.text:
            raise RuntimeError("Supabase tables missing — run supabase_schema.sql in Supabase SQL Editor.")
        if resp.status_code >= 400:
            raise RuntimeError(f"Supabase HTTP {resp.status_code}: {resp.text[:200]}")
        return resp

    def _sb_select_all(self, table: str, params: dict[str, str], page_size: int = 1000) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self._sb_request(
                "GET",
                table,
                params={**params, "limit": str(page_size), "offset": str(offset)},
            ).json()
            if not isinstance(page, list):
                break
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return rows

    def _check_supabase_schema(self) -> None:
        for table in ("profile", "jobs", "runs"):
            self._sb_request("GET", table, params={"select": "id", "limit": "1"})

    def _raw_connect(self) -> Any:
        if not self.is_pg:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return conn

        import pg8000.dbapi

        parsed = urlparse(self.database_url)
        qs = parse_qs(parsed.query)
        sslmode = (qs.get("sslmode", ["require"])[0] or "require").lower()
        ssl_ctx = None if sslmode == "disable" else ssl.create_default_context()
        return pg8000.dbapi.connect(
            host=parsed.hostname or "localhost",
            port=parsed.port or 5432,
            database=(parsed.path or "/postgres").lstrip("/") or "postgres",
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            ssl_context=ssl_ctx,
        )

    @contextmanager
    def _connect(self) -> Iterator[_SessionWrapper]:
        conn = self._raw_connect()
        try:
            yield _SessionWrapper(conn, self.is_pg)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        pk_def = "SERIAL PRIMARY KEY" if self.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        statements = [
            """
            CREATE TABLE IF NOT EXISTS profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS jobs (
                id {pk_def},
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
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS runs (
                id {pk_def},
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
            )
            """,
        ]
        with self._connect() as conn:
            for stmt in statements:
                conn.execute(stmt)

    def get_profile(self) -> CandidateProfile:
        if self.is_supabase:
            rows = self._sb_request("GET", "profile", params={"id": "eq.1", "select": "data_json"}).json()
            if not rows:
                default = CandidateProfile()
                self.save_profile(default)
                return default
            return CandidateProfile.model_validate_json(rows[0]["data_json"])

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
        if self.is_supabase:
            self._sb_request(
                "POST",
                "profile",
                params={"on_conflict": "id"},
                json_body={"id": 1, "data_json": payload, "updated_at": now},
                prefer="resolution=merge-duplicates,return=minimal",
            )
            return profile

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
        if self.is_supabase:
            rows = self._sb_select_all("jobs", {"select": "source,external_id,title,company,url,apply_url"})
            seen_ext: set[tuple[str, str]] = {(r["source"], r["external_id"]) for r in rows}
            seen_sig: set[tuple[str, str]] = {
                (_norm_text(r["company"]), _norm_text(r["title"]))
                for r in rows
                if _norm_text(r["company"]) and _norm_text(r["title"])
            }
            seen_urls: set[str] = {
                nu
                for r in rows
                for u in (r["apply_url"], r["url"])
                if (nu := _norm_url(u))
            }
            to_insert: list[dict[str, Any]] = []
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
                to_insert.append(
                    {
                        "external_id": job.external_id,
                        "source": job.source,
                        "title": job.title,
                        "company": job.company,
                        "location": job.location,
                        "remote": 1 if job.remote else 0,
                        "url": job.url,
                        "apply_url": job.apply_url,
                        "description": job.description,
                        "tags_json": json.dumps(job.tags),
                        "published_at": job.published_at,
                        "status": "discovered",
                        "created_at": now,
                        "updated_at": now,
                    }
                )
                seen_ext.add(ext_key)
                if sig_key[0] and sig_key[1]:
                    seen_sig.add(sig_key)
                if nu_apply:
                    seen_urls.add(nu_apply)
                if nu_url:
                    seen_urls.add(nu_url)
                inserted += 1

            for idx in range(0, len(to_insert), 100):
                self._sb_request(
                    "POST",
                    "jobs",
                    params={"on_conflict": "source,external_id"},
                    json_body=to_insert[idx : idx + 100],
                    prefer="resolution=ignore-duplicates,return=minimal",
                )
            return inserted, existing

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
        if self.is_supabase:
            rows = self._sb_select_all(
                "jobs",
                {"select": "source,external_id,title,company,url,apply_url", "status": "eq.applied"},
            )
        else:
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

    def _row_to_job(self, row: dict[str, Any]) -> JobRecord:
        return JobRecord(
            id=row["id"],
            external_id=row["external_id"],
            source=row["source"],
            title=row["title"],
            company=row["company"],
            location=row.get("location") or "",
            remote=bool(row.get("remote", True)),
            url=row["url"],
            apply_url=row["apply_url"],
            description=row.get("description") or "",
            tags=json.loads(row.get("tags_json") or "[]"),
            published_at=row.get("published_at") or "",
            match_score=row.get("match_score") or 0,
            match_reason=row.get("match_reason") or "",
            matched_skills=json.loads(row.get("matched_skills_json") or "[]"),
            missing_skills=json.loads(row.get("missing_skills_json") or "[]"),
            status=row.get("status") or "discovered",
            tailored_resume_path=row.get("tailored_resume_path") or "",
            tailored_summary=row.get("tailored_summary") or "",
            cover_letter=row.get("cover_letter") or "",
            application_notes=row.get("application_notes") or "",
            screenshot_path=row.get("screenshot_path") or "",
            updated_at=row.get("updated_at") or "",
        )

    def list_jobs(self, status: Optional[str] = None, limit: int = 200) -> list[JobRecord]:
        if self.is_supabase:
            params: dict[str, str] = {"select": "*", "limit": str(limit)}
            if status == "active":
                params["status"] = "neq.applied"
                params["order"] = "match_score.desc,id.desc"
            elif status == "applied":
                params["status"] = "eq.applied"
                params["order"] = "updated_at.desc,id.desc"
            elif status and status != "all":
                params["status"] = f"eq.{status}"
                params["order"] = "match_score.desc,id.desc"
            else:
                params["order"] = "match_score.desc,id.desc"
            rows = self._sb_request("GET", "jobs", params=params).json()
            return [self._row_to_job(r) for r in rows]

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
        if self.is_supabase:
            rows = self._sb_request("GET", "jobs", params={"id": f"eq.{job_id}", "select": "*"}).json()
            return self._row_to_job(rows[0]) if rows else None

        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row else None

    def update_job(self, job_id: int, **fields: Any) -> Optional[JobRecord]:
        if not fields:
            return self.get_job(job_id)

        mapped = _map_job_fields(fields)
        if self.is_supabase:
            rows = self._sb_request(
                "PATCH",
                "jobs",
                params={"id": f"eq.{job_id}"},
                json_body=mapped,
                prefer="return=representation",
            ).json()
            return self._row_to_job(rows[0]) if rows else None

        assignments = ", ".join(f"{col} = ?" for col in mapped.keys())
        values = list(mapped.values()) + [job_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        return self.get_job(job_id)

    def get_stats(self) -> dict[str, int]:
        if self.is_supabase:
            rows = self._sb_select_all("jobs", {"select": "status"})
            counts: dict[str, int] = {}
            for row in rows:
                st = row.get("status") or "discovered"
                counts[st] = counts.get(st, 0) + 1
        else:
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
        if self.is_supabase:
            rows = self._sb_request(
                "POST",
                "runs",
                json_body={"started_at": now, "status": "running"},
                prefer="return=representation",
            ).json()
            return int(rows[0]["id"])

        with self._connect() as conn:
            if self.is_pg:
                row = conn.execute(
                    "INSERT INTO runs (started_at, status) VALUES (?, 'running') RETURNING id",
                    (now,),
                ).fetchone()
                assert row is not None
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, 'running')",
                (now,),
            )
            return int(cur.lastrowid)

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        mapped = _map_run_fields(fields)
        if self.is_supabase:
            self._sb_request(
                "PATCH",
                "runs",
                params={"id": f"eq.{run_id}"},
                json_body=mapped,
                prefer="return=minimal",
            )
            return

        assignments = ", ".join(f"{col} = ?" for col in mapped.keys())
        values = list(mapped.values()) + [run_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", values)

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        if self.is_supabase:
            rows = self._sb_request("GET", "runs", params={"select": "*", "order": "id.desc", "limit": str(limit)}).json()
            return [_row_to_run(r) for r in rows]

        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [_row_to_run(r) for r in rows]

    def delete_jobs(self, job_ids: list[int], include_applied: bool = False) -> int:
        if not job_ids:
            return 0
        if self.is_supabase:
            params: dict[str, str] = {"id": f"in.({','.join(str(int(jid)) for jid in job_ids)})"}
            if not include_applied:
                params["status"] = "neq.applied"
            deleted = self._sb_request("DELETE", "jobs", params=params, prefer="return=representation").json()
            _unlink_job_artifacts(deleted)
            return len(deleted)

        placeholders = ", ".join("?" for _ in job_ids)
        guard = "" if include_applied else " AND status != 'applied'"
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT tailored_resume_path, screenshot_path FROM jobs WHERE id IN ({placeholders}){guard}",
                job_ids,
            ).fetchall()
            _unlink_job_artifacts(rows)
            cur = conn.execute(f"DELETE FROM jobs WHERE id IN ({placeholders}){guard}", job_ids)
            return int(cur.rowcount)

    def delete_all_jobs(self) -> int:
        """Delete all non-applied jobs while preserving applied job history."""
        if self.is_supabase:
            deleted = self._sb_request(
                "DELETE",
                "jobs",
                params={"status": "neq.applied"},
                prefer="return=representation",
            ).json()
            _unlink_job_artifacts(deleted)
            return len(deleted)

        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tailored_resume_path, screenshot_path FROM jobs WHERE status != 'applied'"
            ).fetchall()
            _unlink_job_artifacts(rows)
            cur = conn.execute("DELETE FROM jobs WHERE status != 'applied'")
            return int(cur.rowcount)

    def clear_runs(self) -> int:
        if self.is_supabase:
            deleted = self._sb_request(
                "DELETE",
                "runs",
                params={"status": "neq.running"},
                prefer="return=representation",
            ).json()
            return len(deleted)

        with self._connect() as conn:
            cur = conn.execute("DELETE FROM runs WHERE status != 'running'")
            return int(cur.rowcount)

    def stop_stale_runs(self) -> int:
        now = _utc_now()
        if self.is_supabase:
            updated = self._sb_request(
                "PATCH",
                "runs",
                params={"status": "eq.running"},
                json_body={
                    "status": "stopped",
                    "finished_at": now,
                    "error": "Server restarted while run was active.",
                },
                prefer="return=representation",
            ).json()
            return len(updated)

        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = 'stopped', finished_at = ?, error = 'Server restarted while run was active.' WHERE status = 'running'",
                (now,),
            )
            return int(cur.rowcount)
