-- Run this in your Supabase Dashboard -> SQL Editor
-- Required when connecting via SUPABASE_URL + SUPABASE_KEY (PostgREST Data API).
-- Supports multi-user accounts (users, profile, jobs, runs) and safely upgrades older tables.

CREATE TABLE IF NOT EXISTS public.users (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT DEFAULT '',
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.profile (
    user_id INTEGER PRIMARY KEY,
    data_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'profile' AND column_name = 'id'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'profile' AND column_name = 'user_id'
    ) THEN
        ALTER TABLE public.profile DROP CONSTRAINT IF EXISTS profile_pkey;
        ALTER TABLE public.profile DROP CONSTRAINT IF EXISTS profile_id_check;
        ALTER TABLE public.profile RENAME COLUMN id TO user_id;
        ALTER TABLE public.profile ADD PRIMARY KEY (user_id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.jobs (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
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
    UNIQUE(user_id, source, external_id)
);

ALTER TABLE public.jobs ADD COLUMN IF NOT EXISTS user_id INTEGER NOT NULL DEFAULT 1;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'jobs_source_external_id_key'
    ) THEN
        ALTER TABLE public.jobs DROP CONSTRAINT jobs_source_external_id_key;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'jobs_user_id_source_external_id_key'
    ) THEN
        ALTER TABLE public.jobs ADD CONSTRAINT jobs_user_id_source_external_id_key UNIQUE(user_id, source, external_id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.runs (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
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

ALTER TABLE public.runs ADD COLUMN IF NOT EXISTS user_id INTEGER NOT NULL DEFAULT 1;

NOTIFY pgrst, 'reload schema';
