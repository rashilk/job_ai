-- Run this once in your Supabase Dashboard -> SQL Editor
-- Required only when connecting via SUPABASE_URL + SUPABASE_KEY (PostgREST Data API).
-- (If connecting via direct Postgres DATABASE_URL, tables are created automatically.)

CREATE TABLE IF NOT EXISTS public.profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.jobs (
    id SERIAL PRIMARY KEY,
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

CREATE TABLE IF NOT EXISTS public.runs (
    id SERIAL PRIMARY KEY,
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
