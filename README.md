# Job AI — Automated Job Finder, Resume Tailoring & Auto-Apply

A local web application built with **FastAPI**, **Google Gemini**, **ReportLab**, and **Playwright** that:
1. Parses your uploaded **master PDF resume**.
2. Fetches remote jobs across **Remotive, RemoteOK, Arbeitnow, Greenhouse, Lever, and Ashby**.
3. Scores each job against your target roles (`IT`, `Data Analyst`, `IT Support`, `AI Developer`) and real experience using **Gemini**.
4. Generates a tailored, truthful **ATS-friendly PDF resume** and cover letter per job.
5. Auto-fills and submits supported **Greenhouse / Lever / Ashby** forms via Playwright (and pauses cleanly in `Needs Manual Action` with a screenshot if a CAPTCHA, login gate, or unsupported custom portal appears).

## Quick Start (Windows PowerShell)

```powershell
cd c:\Users\pro\Desktop\job_ai
.\run.ps1
```

Or run manually:

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000`:
1. Go to **Sources & Rules** and paste your **Gemini API Key** (or set `GEMINI_API_KEY` in `.env`), then click **Save Settings**.
2. Go to **Master PDF & Profile**, upload your master `.pdf` resume, verify your email/phone/work authorization, and save.
3. Click **Dry Run** first to verify scoring, tailored PDFs, and pre-filled form screenshots, or **Run Full Auto** to submit up to your configured limit per run.
