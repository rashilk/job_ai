# Job AI — Automated Job Finder, ATS Gap Builder, Cover Letter & Auto-Apply

A FastAPI + Google Gemini + ReportLab application with **local desktop Chrome auto-apply** and **Vercel serverless deployment** support.

## Features
- **Master PDF Resume Parsing & Tailoring:** Extracts your real skills/experience from your uploaded PDF and generates ATS-friendly tailored PDFs.
- **ATS Gap & Builder:** Compares your resume against any Job Description, shows missing keywords + `+ATS%` score projections per gap, and builds an optimized ATS PDF from the points you confirm.
- **Cover Letter Generator:** Generates editable, JD-tailored cover letters and formatted cover letter PDFs.
- **Multi-Source Job Search:** Searches **LinkedIn**, **Bayt (UAE)**, **GulfTalent (UAE)**, **Talent.com (India/UAE)**, plus optional **SerpAPI / JSearch** and ATS boards (**Greenhouse / Lever / Ashby**).
- **Applied Jobs Protection:** Applied jobs move to a dedicated **Applied Jobs** tab, survive **Delete All**, and are automatically skipped in future runs.

## Run Locally (Full Auto-Apply with Chrome + Playwright)

```powershell
cd c:\Users\pro\Desktop\job_ai
.\run.ps1
```

Or install manually:
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-local.txt
.\.venv\Scripts\playwright.exe install chromium
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

## Deploy to Vercel

1. Connect `https://github.com/rashilk/job_ai` to Vercel (`api/index.py` and `vercel.json` are included).
2. In **Vercel → Project Settings → Environment Variables**, add:
   - `GEMINI_API_KEY` (your Google Gemini API key)
   - `DATABASE_URL` *(recommended)* — a PostgreSQL connection string from **Neon** or **Supabase** so your profile, uploaded resume, and applied jobs persist across serverless cold starts (without `DATABASE_URL`, Vercel uses temporary `/tmp` SQLite).
3. **Note:** Desktop browser automation (**Open Login Browser** and **Playwright Auto-Apply**) runs only in local mode (`.\run.ps1`); on Vercel, Job Discovery, ATS Gap & Builder, Cover Letter Generator, and tailored PDF downloads work in-browser.
