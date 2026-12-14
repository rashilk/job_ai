from __future__ import annotations

import asyncio
import html
import json
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, AsyncIterator
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from app.config import BROWSER_PROFILE_DIR, IS_VERCEL
from app.models import CandidateProfile, JobRecord

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright
else:
    BrowserContext = Any
    Page = Any
    Playwright = Any

_BROWSER_LOCK = asyncio.Lock()
_login_playwright: Any = None
_login_context: Any = None


def is_playwright_available() -> bool:
    if IS_VERCEL:
        return False
    try:
        import playwright.async_api  # noqa: F401
        return True
    except ImportError:
        return False

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def detect_page_blocker(html_lower: str, url_lower: str) -> str:
    """Detect CAPTCHA, Cloudflare, or login walls. Never bypasses protections."""
    markers = [
        "g-recaptcha",
        "hcaptcha",
        "cf-turnstile",
        "verify you are human",
        "i am not a robot",
        "security verification",
        "enter the verification code",
        "checking your browser",
        "just a moment...",
        "access denied",
        "authwall",
    ]
    for marker in markers:
        if marker in html_lower:
            return f"Verification/anti-bot check detected ({marker}). Sign in or complete it manually in the Login Browser."

    if any(tok in url_lower for tok in ("/login", "/signin", "/authwall", "uas/login", "nlogin/login")):
        return "Sign-in wall detected. Use 'Open Login Browser' to log into this portal first."

    return ""


async def close_login_browser() -> None:
    global _login_playwright, _login_context
    if _login_context is not None:
        try:
            await _login_context.close()
        except Exception:
            pass
        _login_context = None
    if _login_playwright is not None:
        try:
            await _login_playwright.stop()
        except Exception:
            pass
        _login_playwright = None


async def _launch_persistent_chrome_or_chromium(
    p: Playwright,
    headless: bool,
    viewport: dict[str, int],
) -> BrowserContext:
    """Prefer real Google Chrome so Google SSO and portal logins work cleanly; fallback to Chromium."""
    try:
        return await p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_PROFILE_DIR),
            channel="chrome",
            headless=headless,
            viewport=viewport,
        )
    except Exception:
        return await p.chromium.launch_persistent_context(
            user_data_dir=str(BROWSER_PROFILE_DIR),
            headless=headless,
            viewport=viewport,
            user_agent=USER_AGENT,
        )


async def launch_login_browser() -> str:
    """Open a visible Google Chrome window sharing data/browser_profile so the user can log into portals once."""
    global _login_playwright, _login_context
    if not is_playwright_available():
        raise RuntimeError(
            "Open Login Browser requires running locally on your computer (.\\run.ps1); desktop Chrome cannot launch on Vercel serverless."
        )
    from playwright.async_api import async_playwright

    await close_login_browser()

    _login_playwright = await async_playwright().start()
    _login_context = await _launch_persistent_chrome_or_chromium(
        _login_playwright,
        headless=False,
        viewport={"width": 1320, "height": 860},
    )

    urls = [
        "https://www.linkedin.com/login",
        "https://www.bayt.com/en/login/",
        "https://www.gulftalent.com/login",
        "https://www.naukri.com/nlogin/login",
        "https://in.indeed.com/",
    ]
    pages = _login_context.pages
    first_page = pages[0] if pages else await _login_context.new_page()
    await first_page.goto(urls[0], wait_until="domcontentloaded")
    for u in urls[1:]:
        p = await _login_context.new_page()
        await p.goto(u, wait_until="domcontentloaded")

    return (
        "Opened Chrome with your persistent Job AI profile. Sign in with your email (rashilk724@gmail.com / Google SSO) "
        "on LinkedIn, Bayt, GulfTalent, Naukri, and Indeed, then close that window when done."
    )


@asynccontextmanager
async def persistent_browser_context(headless: bool = True) -> AsyncIterator[Any]:
    """Acquire exclusive access to data/browser_profile for Playwright automation."""
    if not is_playwright_available():
        raise RuntimeError("Playwright browser automation is unavailable in Vercel serverless mode.")
    from playwright.async_api import async_playwright

    async with _BROWSER_LOCK:
        # Close interactive login browser if open so profile dir isn't locked
        await close_login_browser()
        async with async_playwright() as p:
            context = await _launch_persistent_chrome_or_chromium(
                p,
                headless=headless,
                viewport={"width": 1280, "height": 900},
            )
            try:
                yield context
            finally:
                await context.close()


def _target_countries(profile: CandidateProfile) -> list[str]:
    locs = " ".join(profile.target_locations).lower()
    countries: list[str] = []
    if any(k in locs for k in ("india", "bengaluru", "bangalore", "mumbai", "hyderabad", "delhi", "pune", "chennai")):
        countries.append("India")
    if any(k in locs for k in ("uae", "united arab emirates", "dubai", "abu dhabi", "sharjah", "gulf")):
        countries.append("United Arab Emirates")
    if not countries:
        countries = ["India", "United Arab Emirates"]
    return countries


def _role_queries(profile: CandidateProfile) -> list[str]:
    roles = [r.strip() for r in profile.target_roles if r.strip()]
    # Expand bare "IT" slightly so search portals return relevant IT roles
    expanded: list[str] = []
    for r in roles:
        if r.lower() == "it":
            expanded.append("IT Specialist")
        else:
            expanded.append(r)
    return expanded[:4] or ["IT Support", "Data Analyst", "AI Developer"]


async def fetch_linkedin_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Fetch public LinkedIn job postings for target roles in UAE & India."""
    jobs: list[JobRecord] = []
    logs: list[str] = []
    seen_ids: set[str] = set()
    countries = _target_countries(profile)
    roles = _role_queries(profile)

    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9",
    }

    # Interleave countries (UAE, India) so both get equal turns before any rate limit
    queries = [(role, country) for role in roles for country in countries]
    consecutive_429 = 0

    async with httpx.AsyncClient(headers=headers, timeout=20.0, follow_redirects=True) as client:
        for role, country in queries:
            if consecutive_429 >= 2:
                logs.append("[linkedin] paused remaining queries due to repeated rate limits (429)")
                break
            url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
                f"?keywords={quote_plus(role)}&location={quote_plus(country)}&start=0"
            )
            try:
                resp = await client.get(url)
                if resp.status_code in (429, 999):
                    await asyncio.sleep(3.5)
                    resp = await client.get(url)
                if resp.status_code in (429, 999):
                    consecutive_429 += 1
                    logs.append(f"[linkedin] rate-limited ({resp.status_code}) for {role} in {country}")
                    await asyncio.sleep(2.0)
                    continue
                consecutive_429 = 0
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
                cards = soup.select("li")
                batch_count = 0
                for card in cards[:10]:
                    link_el = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
                    title_el = card.select_one("h3.base-search-card__title")
                    company_el = card.select_one("h4.base-search-card__subtitle")
                    loc_el = card.select_one("span.job-search-card__location")
                    if not link_el or not title_el:
                        continue
                    href = (link_el.get("href") or "").split("?")[0].strip()
                    m = re.search(r"-(\d+)/?$", href) or re.search(r"/view/(\d+)", href)
                    ext_id = m.group(1) if m else href
                    if ext_id in seen_ids:
                        continue
                    seen_ids.add(ext_id)
                    loc_text = html.unescape(loc_el.get_text(strip=True)) if loc_el else country
                    title_text = html.unescape(title_el.get_text(strip=True))
                    company_text = html.unescape(company_el.get_text(strip=True)) if company_el else "Company"

                    desc_text = ""
                    try:
                        await asyncio.sleep(0.35)
                        detail_resp = await client.get(
                            f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{ext_id}"
                        )
                        if detail_resp.status_code == 200:
                            dsoup = BeautifulSoup(detail_resp.text, "html.parser")
                            desc_box = dsoup.select_one("div.show-more-less-html__markup, div.description__text")
                            if desc_box:
                                desc_text = desc_box.get_text("\n", strip=True)
                    except Exception:
                        pass

                    jobs.append(
                        JobRecord(
                            external_id=str(ext_id),
                            source="linkedin",
                            title=title_text,
                            company=company_text,
                            location=loc_text,
                            remote="remote" in (loc_text + " " + title_text).lower(),
                            url=href,
                            apply_url=href,
                            description=desc_text or f"{title_text} at {company_text} ({loc_text})",
                            tags=[role, country],
                        )
                    )
                    batch_count += 1
                logs.append(f"[linkedin:{country}:{role}] fetched {batch_count} postings")
            except Exception as exc:
                logs.append(f"[linkedin:{country}:{role}] warning: {exc}")
            await asyncio.sleep(2.0)

    return jobs, logs


def _clean_json_ld_description(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(html.unescape(raw_html), "html.parser")
    return soup.get_text("\n", strip=True)


async def fetch_bayt_uae_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Fetch UAE jobs and full job details concurrently from Bayt.com."""
    countries = _target_countries(profile)
    if "United Arab Emirates" not in countries:
        return [], []

    jobs: list[JobRecord] = []
    logs: list[str] = []
    seen_urls: set[str] = set()
    roles = _role_queries(profile)
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    sem = asyncio.Semaphore(6)

    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        async def _build_job(href: str, title_text: str, company_text: str, role: str) -> JobRecord:
            loc_text = "UAE"
            desc_text = ""
            async with sem:
                try:
                    detail_resp = await client.get(href)
                    if detail_resp.status_code == 200:
                        dsoup = BeautifulSoup(detail_resp.text, "html.parser")
                        for script in dsoup.select('script[type="application/ld+json"]'):
                            try:
                                ld = json.loads(script.string or "{}")
                                if isinstance(ld, dict) and ld.get("@type") == "JobPosting":
                                    desc_text = _clean_json_ld_description(ld.get("description", ""))
                                    org = ld.get("hiringOrganization") or {}
                                    if isinstance(org, dict) and org.get("name"):
                                        company_text = html.unescape(str(org["name"]))
                                    jl = ld.get("jobLocation") or {}
                                    if isinstance(jl, dict):
                                        addr = jl.get("address") or {}
                                        if isinstance(addr, dict):
                                            parts = [addr.get("addressLocality"), addr.get("addressCountry")]
                                            loc_candidate = ", ".join(str(p) for p in parts if p)
                                            if loc_candidate:
                                                loc_text = loc_candidate
                                    break
                            except Exception:
                                continue
                        if not desc_text:
                            blocks = [
                                c.get_text("\n", strip=True)
                                for c in dsoup.select("div.card-content")
                                if len(c.get_text(strip=True)) > 120
                            ]
                            desc_text = "\n\n".join(blocks[:3])
                except Exception:
                    pass
            ext_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", href)[-80:]
            return JobRecord(
                external_id=ext_id,
                source="bayt",
                title=title_text,
                company=company_text,
                location=loc_text,
                remote="remote" in (loc_text + " " + title_text).lower(),
                url=href,
                apply_url=href,
                description=desc_text or f"{title_text} at {company_text} ({loc_text})",
                tags=[role, "UAE"],
            )

        for role in roles:
            slug = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
            search_url = f"https://www.bayt.com/en/uae/jobs/{slug}-jobs/"
            try:
                resp = await client.get(search_url)
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
                cards = soup.select("li[data-js-job]")
                pending = []
                for card in cards[:8]:
                    a = card.select_one("h2 a, a[data-js-aid='jobID']")
                    if not a or not a.get("href"):
                        continue
                    href = a["href"].strip()
                    if href.startswith("/"):
                        href = "https://www.bayt.com" + href
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)
                    title_text = html.unescape(a.get_text(" ", strip=True))
                    comp_el = card.select_one(".t-default, .jb-company")
                    company_text = html.unescape(comp_el.get_text(" ", strip=True)) if comp_el else "Company"
                    pending.append(_build_job(href, title_text, company_text, role))

                built = await asyncio.gather(*pending)
                jobs.extend(built)
                logs.append(f"[bayt:UAE:{role}] fetched {len(built)} postings with job details")
            except Exception as exc:
                logs.append(f"[bayt:UAE:{role}] warning: {exc}")

    return jobs, logs


async def fetch_gulftalent_uae_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Fetch UAE jobs and full job details concurrently from GulfTalent.com."""
    countries = _target_countries(profile)
    if "United Arab Emirates" not in countries:
        return [], []

    jobs: list[JobRecord] = []
    logs: list[str] = []
    seen_urls: set[str] = set()
    roles = _role_queries(profile)
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    sem = asyncio.Semaphore(6)

    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        async def _build_job(href: str, title_text: str, company_text: str, loc_text: str, role: str) -> JobRecord:
            desc_text = ""
            async with sem:
                try:
                    detail_resp = await client.get(href)
                    if detail_resp.status_code == 200:
                        dsoup = BeautifulSoup(detail_resp.text, "html.parser")
                        desc_el = dsoup.select_one(".job-description, div.panel-body")
                        if desc_el:
                            desc_text = desc_el.get_text("\n", strip=True)
                except Exception:
                    pass
            ext_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", href)[-80:]
            return JobRecord(
                external_id=ext_id,
                source="gulftalent",
                title=title_text,
                company=company_text,
                location=loc_text,
                remote="remote" in (loc_text + " " + title_text).lower(),
                url=href,
                apply_url=href,
                description=desc_text or f"{title_text} at {company_text} ({loc_text})",
                tags=[role, "UAE"],
            )

        for role in roles:
            slug = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
            search_url = f"https://www.gulftalent.com/uae/jobs/title/{slug}"
            used_fallback = False
            try:
                resp = await client.get(search_url)
                if resp.status_code == 404:
                    used_fallback = True
                    resp = await client.get(f"https://www.gulftalent.com/uae/jobs?query={quote_plus(role)}")
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
                rows = soup.select("table.table tbody tr")
                pending = []
                for tr in rows[: (25 if used_fallback else 10)]:
                    a = tr.select_one("a[href*='/jobs/']")
                    if not a or not a.get("href"):
                        continue
                    title_text = html.unescape(a.get_text(" ", strip=True))
                    if used_fallback and not re.search(
                        r"\b(it|ai|ml|bi|sql)\b|data|analyst|analytics|support|developer|engineer|python|cloud|devops|system|network",
                        title_text.lower(),
                    ):
                        continue
                    href = a["href"].strip()
                    if href.startswith("/"):
                        href = "https://www.gulftalent.com" + href
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)
                    tds = tr.select("td")
                    cell0_parts = [p.strip() for p in tds[0].get_text("\n", strip=True).splitlines() if p.strip()] if tds else []
                    company_text = html.unescape(cell0_parts[1]) if len(cell0_parts) > 1 else "Company"
                    loc_text = html.unescape(tds[1].get_text(" ", strip=True)) if len(tds) > 1 and tds[1].get_text(strip=True) else "UAE"
                    pending.append(_build_job(href, title_text, company_text, loc_text, role))
                    if len(pending) >= 8:
                        break

                built = await asyncio.gather(*pending)
                jobs.extend(built)
                logs.append(f"[gulftalent:UAE:{role}] fetched {len(built)} postings with job details")
            except Exception as exc:
                logs.append(f"[gulftalent:UAE:{role}] warning: {exc}")

    return jobs, logs


async def fetch_talent_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Fetch India & UAE jobs with full descriptions from Talent.com (in.talent.com & ae.talent.com)."""
    countries = _target_countries(profile)
    roles = _role_queries(profile)
    jobs: list[JobRecord] = []
    logs: list[str] = []
    seen_urls: set[str] = set()
    sem = asyncio.Semaphore(6)
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}

    domain_targets: list[tuple[str, str, str]] = []
    if "United Arab Emirates" in countries:
        domain_targets.append(("UAE", "https://ae.talent.com", "Dubai"))
    if "India" in countries:
        domain_targets.append(("India", "https://in.talent.com", "India"))

    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        async def _fetch_detail(item_url: str, country_label: str, role: str) -> JobRecord | None:
            async with sem:
                try:
                    r = await client.get(item_url)
                    if r.status_code != 200:
                        return None
                    ds = BeautifulSoup(r.text, "html.parser")
                    h1 = ds.select_one("h1")
                    title_text = html.unescape(h1.get_text(" ", strip=True)) if h1 else ""
                    if not title_text:
                        return None

                    # Parse company and location from <title> ("ROLE - COMPANY - ...") or page header
                    page_title = html.unescape(ds.title.string or "") if ds.title and ds.title.string else ""
                    parts = [p.strip() for p in re.split(r"\s+[–-]\s+", page_title) if p.strip()]
                    company_text = parts[1] if len(parts) > 1 else "Company"
                    loc_text = country_label
                    for m_loc in re.finditer(r"([A-Za-z\s]+,\s*(?:India|United Arab Emirates|UAE|Dubai|Bengaluru|Mumbai|Hyderabad|Pune|Abu Dhabi))", ds.get_text(" ", strip=True)[:1200]):
                        loc_text = m_loc.group(1).strip()
                        break

                    desc_el = ds.select_one('div[class*="jobDescriptionContainer"], div[class*="jobDescriptionWrapper"]')
                    desc_text = desc_el.get_text("\n", strip=True) if desc_el else ""
                    ext_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", item_url)[-80:]
                    return JobRecord(
                        external_id=ext_id,
                        source="talent",
                        title=title_text,
                        company=company_text,
                        location=loc_text,
                        remote="remote" in (loc_text + " " + title_text).lower(),
                        url=item_url,
                        apply_url=item_url,
                        description=desc_text or f"{title_text} at {company_text} ({loc_text})",
                        tags=[role, country_label],
                    )
                except Exception:
                    return None

        for country_label, base_domain, loc_query in domain_targets:
            for role in roles:
                search_url = f"{base_domain}/jobs?k={quote_plus(role)}&l={quote_plus(loc_query)}"
                try:
                    resp = await client.get(search_url)
                    resp.raise_for_status()
                    soup = BeautifulSoup(resp.text, "html.parser")
                    item_urls: list[str] = []
                    for sc in soup.select('script[type="application/ld+json"]'):
                        try:
                            data = json.loads(sc.string or "{}")
                            for g in data.get("@graph", []):
                                for el in g.get("itemListElement", []):
                                    u = (el.get("item") or {}).get("url")
                                    if u and u not in seen_urls:
                                        seen_urls.add(u)
                                        item_urls.append(u)
                        except Exception:
                            continue

                    built = await asyncio.gather(*(_fetch_detail(u, country_label, role) for u in item_urls[:7]))
                    valid = [j for j in built if j is not None]
                    jobs.extend(valid)
                    logs.append(f"[talent:{country_label}:{role}] fetched {len(valid)} postings with job details")
                except Exception as exc:
                    logs.append(f"[talent:{country_label}:{role}] warning: {exc}")

    return jobs, logs


async def _extract_portal_cards(
    page: Page,
    source_name: str,
    default_location: str,
    role_tag: str,
    card_selectors: list[str],
    title_selectors: list[str],
    company_selectors: list[str],
    loc_selectors: list[str],
    link_selectors: list[str],
    base_url: str,
) -> list[JobRecord]:
    raw_items: list[dict[str, str]] = await page.evaluate(
        """(cfg) => {
            const out = [];
            let cards = [];
            for (const s of cfg.cardSelectors) {
                const found = document.querySelectorAll(s);
                if (found.length) { cards = Array.from(found); break; }
            }
            const pick = (root, sels) => {
                for (const s of sels) {
                    const el = root.querySelector(s);
                    if (el && el.innerText && el.innerText.trim()) return el.innerText.trim();
                }
                return '';
            };
            const pickHref = (root, sels) => {
                for (const s of sels) {
                    const el = root.querySelector(s);
                    if (el && el.getAttribute('href')) return el.getAttribute('href');
                }
                if (root.tagName === 'A' && root.getAttribute('href')) return root.getAttribute('href');
                return '';
            };
            for (const c of cards.slice(0, 15)) {
                const title = pick(c, cfg.titleSelectors);
                const href = pickHref(c, cfg.linkSelectors);
                if (!title || !href) continue;
                out.push({
                    title,
                    company: pick(c, cfg.companySelectors) || 'Company',
                    location: pick(c, cfg.locSelectors) || cfg.defaultLoc,
                    href,
                    snippet: (c.innerText || '').slice(0, 800),
                });
            }
            return out;
        }""",
        {
            "cardSelectors": card_selectors,
            "titleSelectors": title_selectors,
            "companySelectors": company_selectors,
            "locSelectors": loc_selectors,
            "linkSelectors": link_selectors,
            "defaultLoc": default_location,
        },
    )

    jobs: list[JobRecord] = []
    for item in raw_items:
        href = item["href"]
        if href.startswith("/"):
            href = base_url.rstrip("/") + href
        ext_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", href)[-80:]
        loc = item["location"]
        jobs.append(
            JobRecord(
                external_id=ext_id,
                source=source_name,
                title=item["title"],
                company=item["company"],
                location=loc,
                remote="remote" in (loc + " " + item["title"]).lower(),
                url=href,
                apply_url=href,
                description=item["snippet"],
                tags=[role_tag, default_location],
            )
        )
    return jobs


async def fetch_browser_portals(
    profile: CandidateProfile,
    enabled: set[str],
) -> tuple[list[JobRecord], list[str]]:
    """Search Naukri, NaukriGulf, and Indeed (IN/AE) using the persistent browser profile."""
    portal_targets = enabled & {"naukri", "naukrigulf", "indeed"}
    if not portal_targets:
        return [], []
    if not is_playwright_available():
        return [], ["[browser-portals] skipped on Vercel serverless (Playwright requires local desktop mode)."]

    jobs: list[JobRecord] = []
    logs: list[str] = []
    countries = _target_countries(profile)
    roles = _role_queries(profile)

    try:
        async with persistent_browser_context(headless=profile.headless_browser) as context:
            page = context.pages[0] if context.pages else await context.new_page()
            page.set_default_timeout(15000)

            if "naukri" in portal_targets and "India" in countries:
                for role in roles:
                    slug = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
                    search_url = f"https://www.naukri.com/{slug}-jobs-in-india?k={quote_plus(role)}&l=india"
                    try:
                        await page.goto(search_url, wait_until="domcontentloaded")
                        await page.wait_for_timeout(2500)
                        blocker = detect_page_blocker((await page.content()).lower(), page.url.lower())
                        if blocker:
                            logs.append(f"[naukri:{role}] {blocker}")
                            break
                        found = await _extract_portal_cards(
                            page,
                            source_name="naukri",
                            default_location="India",
                            role_tag=role,
                            card_selectors=["div.srp-jobtuple-wrapper", "article.jobTuple", "div.cust-job-tuple"],
                            title_selectors=["a.title", "a.jobTitle"],
                            company_selectors=["a.comp-name", "a.subTitle"],
                            loc_selectors=["span.locWdth", "span.loc"],
                            link_selectors=["a.title", "a.jobTitle"],
                            base_url="https://www.naukri.com",
                        )
                        jobs.extend(found)
                        logs.append(f"[naukri:{role}] fetched {len(found)} postings")
                    except Exception as exc:
                        logs.append(f"[naukri:{role}] warning: {exc}")

            if "naukrigulf" in portal_targets and "United Arab Emirates" in countries:
                for role in roles:
                    slug = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")
                    search_url = f"https://www.naukrigulf.com/{slug}-jobs-in-uae"
                    try:
                        await page.goto(search_url, wait_until="domcontentloaded")
                        await page.wait_for_timeout(2500)
                        blocker = detect_page_blocker((await page.content()).lower(), page.url.lower())
                        if blocker:
                            logs.append(f"[naukrigulf:{role}] {blocker}")
                            break
                        found = await _extract_portal_cards(
                            page,
                            source_name="naukrigulf",
                            default_location="UAE",
                            role_tag=role,
                            card_selectors=["div.srp-tuple", "div.ng-box", "article.job-card"],
                            title_selectors=["a.designation-title", "h2 a", "a.info-title"],
                            company_selectors=["a.company-name", "span.info-org", "p.org-name"],
                            loc_selectors=["li.location", "span.info-loc", "span.location"],
                            link_selectors=["a.designation-title", "h2 a", "a.info-title"],
                            base_url="https://www.naukrigulf.com",
                        )
                        jobs.extend(found)
                        logs.append(f"[naukrigulf:{role}] fetched {len(found)} postings")
                    except Exception as exc:
                        logs.append(f"[naukrigulf:{role}] blocked/unreachable ({exc.__class__.__name__}) — skipping remaining NaukriGulf queries")
                        break

            if "indeed" in portal_targets:
                domain_map = []
                if "India" in countries:
                    domain_map.append(("India", "https://in.indeed.com", "India"))
                if "United Arab Emirates" in countries:
                    domain_map.append(("UAE", "https://ae.indeed.com", "United Arab Emirates"))

                for label, base_domain, loc_query in domain_map:
                    blocked_domain = False
                    for role in roles:
                        if blocked_domain:
                            break
                        search_url = f"{base_domain}/jobs?q={quote_plus(role)}&l={quote_plus(loc_query)}"
                        try:
                            await page.goto(search_url, wait_until="domcontentloaded")
                            await page.wait_for_timeout(2500)
                            blocker = detect_page_blocker((await page.content()).lower(), page.url.lower())
                            if blocker:
                                logs.append(f"[indeed:{label}:{role}] {blocker}")
                                blocked_domain = True
                                continue
                            found = await _extract_portal_cards(
                                page,
                                source_name="indeed",
                                default_location=label,
                                role_tag=role,
                                card_selectors=["div.job_seen_beacon", "td.resultContent", "div.slider_item"],
                                title_selectors=["h2.jobTitle span", "a.jcs-JobTitle span", "h2.jobTitle"],
                                company_selectors=["span[data-testid='company-name']", "span.companyName"],
                                loc_selectors=["div[data-testid='text-location']", "div.companyLocation"],
                                link_selectors=["a.jcs-JobTitle", "h2.jobTitle a"],
                                base_url=base_domain,
                            )
                            jobs.extend(found)
                            logs.append(f"[indeed:{label}:{role}] fetched {len(found)} postings")
                        except Exception as exc:
                            logs.append(f"[indeed:{label}:{role}] blocked/unreachable ({exc.__class__.__name__}) — skipping remaining Indeed {label} queries")
                            blocked_domain = True
    except Exception as exc:
        logs.append(f"[browser-portals] error: {exc}")

    return jobs, logs


async def fetch_serpapi_google_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Optional Google Jobs search via SerpAPI (covers LinkedIn, Indeed, Naukri, NaukriGulf cleanly)."""
    api_key = profile.serpapi_api_key.strip()
    if not api_key:
        return [], []

    jobs: list[JobRecord] = []
    logs: list[str] = []
    countries = _target_countries(profile)
    roles = _role_queries(profile)
    gl_map = {"India": "in", "United Arab Emirates": "ae"}

    async with httpx.AsyncClient(timeout=25.0) as client:
        for country in countries:
            gl = gl_map.get(country, "in")
            for role in roles[:2]:
                try:
                    resp = await client.get(
                        "https://serpapi.com/search.json",
                        params={
                            "engine": "google_jobs",
                            "q": f"{role} in {country}",
                            "gl": gl,
                            "hl": "en",
                            "api_key": api_key,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    batch = 0
                    for item in data.get("jobs_results", [])[:15]:
                        apply_opts = item.get("apply_options") or []
                        apply_url = apply_opts[0].get("link", "") if apply_opts else ""
                        job_id = str(item.get("job_id", f"{item.get('title')}:{item.get('company_name')}"))
                        loc = item.get("location", country)
                        via = item.get("via", "google_jobs")
                        jobs.append(
                            JobRecord(
                                external_id=job_id[:120],
                                source=f"google_jobs ({via})",
                                title=item.get("title", ""),
                                company=item.get("company_name", ""),
                                location=loc,
                                remote="remote" in loc.lower(),
                                url=apply_url or item.get("share_link", ""),
                                apply_url=apply_url or item.get("share_link", ""),
                                description=item.get("description", ""),
                                tags=[role, country],
                            )
                        )
                        batch += 1
                    logs.append(f"[serpapi:{country}:{role}] fetched {batch} postings")
                except Exception as exc:
                    logs.append(f"[serpapi:{country}:{role}] warning: {exc}")
    return jobs, logs


async def fetch_jsearch_jobs(profile: CandidateProfile) -> tuple[list[JobRecord], list[str]]:
    """Optional JSearch (RapidAPI) aggregator covering LinkedIn/Indeed/Naukri in India & UAE."""
    api_key = profile.jsearch_api_key.strip()
    if not api_key:
        return [], []

    jobs: list[JobRecord] = []
    logs: list[str] = []
    countries = _target_countries(profile)
    roles = _role_queries(profile)
    headers = {
        "X-RapidAPI-Key": api_key,
        "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
    }

    async with httpx.AsyncClient(headers=headers, timeout=25.0) as client:
        for country in countries:
            code = "IN" if country == "India" else "AE"
            for role in roles[:2]:
                try:
                    resp = await client.get(
                        "https://jsearch.p.rapidapi.com/search",
                        params={"query": f"{role} in {country}", "country": code, "num_pages": "1"},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    batch = 0
                    for item in data.get("data", [])[:15]:
                        loc = ", ".join(p for p in [item.get("job_city"), item.get("job_country")] if p) or country
                        apply_url = item.get("job_apply_link", "")
                        jobs.append(
                            JobRecord(
                                external_id=str(item.get("job_id", apply_url))[:120],
                                source=f"jsearch ({item.get('job_publisher', 'aggregator')})",
                                title=item.get("job_title", ""),
                                company=item.get("employer_name", ""),
                                location=loc,
                                remote=bool(item.get("job_is_remote", False)),
                                url=apply_url,
                                apply_url=apply_url,
                                description=item.get("job_description", ""),
                                tags=[role, country],
                                published_at=str(item.get("job_posted_at_datetime_utc", "")),
                            )
                        )
                        batch += 1
                    logs.append(f"[jsearch:{country}:{role}] fetched {batch} postings")
                except Exception as exc:
                    logs.append(f"[jsearch:{country}:{role}] warning: {exc}")
    return jobs, logs
