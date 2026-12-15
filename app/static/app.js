const state = {
  user: null,
  profile: null,
  jobs: [],
  appliedJobs: [],
  selectedJobIds: new Set(),
  pollTimer: null,
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 4200);
}

async function api(url, options = {}) {
  let res;
  try {
    res = await fetch(url, options);
  } catch (err) {
    throw new Error("Cannot reach Job AI server (http://127.0.0.1:8000). Check that the server is running and refresh.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && !url.startsWith("/api/auth/")) {
      showAuthScreen();
    }
    throw new Error(data.detail || data.message || `Request failed (${res.status})`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setupTabs() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.tab).classList.add("active");
    });
  });
}

async function loadStats() {
  const stats = await api("/api/stats");
  document.getElementById("statTotal").textContent = stats.total || 0;
  document.getElementById("statMatched").textContent = stats.matched || 0;
  document.getElementById("statTailored").textContent = stats.tailored || 0;
  document.getElementById("statApplied").textContent = stats.applied || 0;
  document.getElementById("statManual").textContent = stats.needs_manual_action || 0;
  const tabBtn = document.getElementById("appliedTabBtn");
  if (tabBtn) tabBtn.textContent = `Applied Jobs (${stats.applied || 0})`;
}

async function loadProfile() {
  const p = await api("/api/profile");
  state.profile = p;

  const pf = document.getElementById("profileForm");
  for (const name of [
    "full_name", "email", "phone", "location", "country", "years_of_experience",
    "linkedin_url", "github_url", "portfolio_url", "notice_period",
    "salary_expectation", "work_authorization",
  ]) {
    if (pf.elements[name]) pf.elements[name].value = p[name] || "";
  }
  pf.elements["requires_sponsorship"].checked = !!p.requires_sponsorship;

  const sf = document.getElementById("settingsForm");
  sf.elements["gemini_api_key"].value = p.gemini_api_key || "";
  sf.elements["gemini_model"].value = p.gemini_model || "gemini-3.5-flash-lite";
  sf.elements["serpapi_api_key"].value = p.serpapi_api_key || "";
  sf.elements["jsearch_api_key"].value = p.jsearch_api_key || "";
  sf.elements["target_roles"].value = (p.target_roles || []).join(", ");
  sf.elements["target_locations"].value = (p.target_locations || []).join(", ");
  sf.elements["excluded_keywords"].value = (p.excluded_keywords || []).join(", ");
  sf.elements["min_match_score"].value = p.min_match_score ?? 70;
  sf.elements["max_applications_per_run"].value = p.max_applications_per_run ?? 10;
  sf.elements["greenhouse_boards"].value = (p.greenhouse_boards || []).join(", ");
  sf.elements["lever_boards"].value = (p.lever_boards || []).join(", ");
  sf.elements["ashby_boards"].value = (p.ashby_boards || []).join(", ");
  sf.elements["auto_apply_enabled"].checked = !!p.auto_apply_enabled;
  sf.elements["headless_browser"].checked = !!p.headless_browser;

  const enabled = new Set(p.enabled_sources || []);
  document.querySelectorAll(".src-chk").forEach((chk) => {
    chk.checked = enabled.has(chk.value);
  });

  const statusEl = document.getElementById("resumeStatus");
  const profileTabBtn = document.getElementById("profileTabBtn");
  const uploadBtn = document.getElementById("uploadResumeBtn");
  const hasResume = !!(p.structured_resume || p.master_resume_text);
  if (profileTabBtn) {
    profileTabBtn.textContent = hasResume ? "Master PDF ✓ & Profile" : "Master PDF & Profile";
  }
  if (uploadBtn) {
    uploadBtn.textContent = hasResume ? "Replace Master PDF" : "Upload & Parse PDF";
  }
  if (p.structured_resume) {
    const r = p.structured_resume;
    statusEl.textContent =
      `✅ Master Resume Saved (${(p.master_resume_text || "").length} chars) — no need to re-upload on refresh.\n` +
      `Parsed Candidate: ${r.full_name || "Unknown"}\n` +
      `Skills (${(r.skills || []).length}): ${(r.skills || []).join(", ")}\n` +
      `Experience Roles: ${(r.experience || []).map((e) => `${e.title} @ ${e.company}`).join(" | ")}\n\n` +
      `Extracted Raw Text Preview:\n${(p.master_resume_text || "").slice(0, 900)}`;
  } else if (p.master_resume_text) {
    statusEl.textContent =
      `✅ Master Resume Saved (${p.master_resume_text.length} chars) — add Gemini key and re-upload or run to parse.\n\n` +
      p.master_resume_text.slice(0, 900);
  } else {
    statusEl.textContent = "No master PDF resume uploaded yet.";
  }
}

function collectFullProfilePayload() {
  const base = state.profile ? structuredClone(state.profile) : {};
  const pf = document.getElementById("profileForm");
  const sf = document.getElementById("settingsForm");

  for (const name of [
    "full_name", "email", "phone", "location", "country", "years_of_experience",
    "linkedin_url", "github_url", "portfolio_url", "notice_period",
    "salary_expectation", "work_authorization",
  ]) {
    base[name] = pf.elements[name].value.trim();
  }
  base.requires_sponsorship = pf.elements["requires_sponsorship"].checked;

  const csv = (val) => val.split(",").map((s) => s.trim()).filter(Boolean);
  base.gemini_api_key = sf.elements["gemini_api_key"].value.trim();
  base.gemini_model = sf.elements["gemini_model"].value.trim() || "gemini-3.5-flash-lite";
  base.serpapi_api_key = sf.elements["serpapi_api_key"].value.trim();
  base.jsearch_api_key = sf.elements["jsearch_api_key"].value.trim();
  base.target_roles = csv(sf.elements["target_roles"].value);
  base.target_locations = csv(sf.elements["target_locations"].value);
  base.excluded_keywords = csv(sf.elements["excluded_keywords"].value);
  base.min_match_score = Number(sf.elements["min_match_score"].value || 70);
  base.max_applications_per_run = Number(sf.elements["max_applications_per_run"].value || 10);
  base.greenhouse_boards = csv(sf.elements["greenhouse_boards"].value);
  base.lever_boards = csv(sf.elements["lever_boards"].value);
  base.ashby_boards = csv(sf.elements["ashby_boards"].value);
  base.auto_apply_enabled = sf.elements["auto_apply_enabled"].checked;
  base.headless_browser = sf.elements["headless_browser"].checked;
  base.enabled_sources = Array.from(document.querySelectorAll(".src-chk"))
    .filter((c) => c.checked)
    .map((c) => c.value);

  return base;
}

async function saveProfileForms(e) {
  e.preventDefault();
  try {
    const payload = collectFullProfilePayload();
    const res = await api("/api/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast(res.message);
    await loadProfile();
  } catch (err) {
    showToast(err.message);
  }
}

async function uploadResume() {
  const input = document.getElementById("resumeFile");
  if (!input.files.length) {
    showToast("Select a PDF file first.");
    return;
  }
  const fd = new FormData();
  fd.append("file", input.files[0]);
  try {
    showToast("Uploading & parsing PDF...");
    const res = await api("/api/resume/upload", { method: "POST", body: fd });
    showToast(res.message);
    await loadProfile();
  } catch (err) {
    showToast(err.message);
  }
}

async function loadJobs() {
  const status = document.getElementById("statusFilter").value;
  state.jobs = await api(`/api/jobs?status=${encodeURIComponent(status)}`);
  renderJobs();
}

async function loadAppliedJobs() {
  state.appliedJobs = await api("/api/jobs?status=applied");
  renderAppliedJobs();
}

const _INDIA_LOC_RE = /\b(india|bengaluru|bangalore|mumbai|hyderabad|pune|chennai|delhi|new delhi|ncr|gurgaon|gurugram|noida|kochi|cochin|trivandrum|thiruvananthapuram|kolkata|calcutta|ahmedabad|jaipur|chandigarh|indore|coimbatore|nagpur|surat|vadodara|karnataka|maharashtra|tamil nadu|telangana|kerala)\b/;
const _UAE_LOC_RE = /\b(uae|u\.a\.e\.|united arab emirates|dubai|abu dhabi|abudhabi|sharjah|ajman|ras al khaimah|fujairah|umm al quwain|al ain|jebel ali|difc|emirates)\b/;
const _REMOTE_LOC_RE = /\b(remote|worldwide|anywhere|work from home|wfh|distributed)\b/;

function isRemoteJob(job) {
  return !!job.remote || _REMOTE_LOC_RE.test(`${job.location || ""} ${job.title || ""}`.toLowerCase());
}

function detectJobCountry(job) {
  const loc = (job.location || "").toLowerCase();
  const title = (job.title || "").toLowerCase();
  const url = `${job.apply_url || ""} ${job.url || ""}`.toLowerCase();
  const src = (job.source || "").toLowerCase();

  if (_INDIA_LOC_RE.test(loc) || _INDIA_LOC_RE.test(title)) return { key: "india", label: "India" };
  if (_UAE_LOC_RE.test(loc) || _UAE_LOC_RE.test(title)) return { key: "uae", label: "UAE" };
  if (url.includes("naukri.com") || url.includes("in.indeed.com") || url.includes("in.talent.com") || url.includes("/in/jobs")) {
    return { key: "india", label: "India" };
  }
  if (url.includes("naukrigulf.com") || url.includes("ae.indeed.com") || url.includes("uae.talent.com") || url.includes("/en/uae/")) {
    return { key: "uae", label: "UAE" };
  }
  if (src === "naukri" && (!loc || loc === "india")) return { key: "india", label: "India" };
  if (src === "naukrigulf" && (!loc || loc.includes("uae") || loc.includes("gulf"))) return { key: "uae", label: "UAE" };
  if (isRemoteJob(job)) return { key: "remote", label: "Remote" };
  return { key: "other", label: "Other" };
}

function matchesCountryFilter(job, countryFilter) {
  if (!countryFilter || countryFilter === "all") return true;
  if (countryFilter === "remote") return isRemoteJob(job);
  return detectJobCountry(job).key === countryFilter;
}

function sortJobsList(list, sortMode) {
  const countryOrder = { india: 1, uae: 2, remote: 3, other: 4 };
  const statusOrder = {
    applied: 1,
    tailored: 2,
    matched: 3,
    needs_manual_action: 4,
    discovered: 5,
    filtered_out: 6,
    failed: 7,
  };
  return list.slice().sort((a, b) => {
    switch (sortMode) {
      case "match_asc":
        return (a.match_score || 0) - (b.match_score || 0) || (b.id || 0) - (a.id || 0);
      case "newest":
        return (b.id || 0) - (a.id || 0);
      case "country": {
        const ca = countryOrder[detectJobCountry(a).key] || 9;
        const cb = countryOrder[detectJobCountry(b).key] || 9;
        return ca - cb || (b.match_score || 0) - (a.match_score || 0) || (b.id || 0) - (a.id || 0);
      }
      case "company":
        return (a.company || "").localeCompare(b.company || "") || (b.match_score || 0) - (a.match_score || 0);
      case "title":
        return (a.title || "").localeCompare(b.title || "") || (b.match_score || 0) - (a.match_score || 0);
      case "status":
        return (statusOrder[a.status] || 9) - (statusOrder[b.status] || 9) || (b.match_score || 0) - (a.match_score || 0);
      case "match_desc":
      default:
        return (b.match_score || 0) - (a.match_score || 0) || (b.id || 0) - (a.id || 0);
    }
  });
}

function filterAndSortJobs(list, { search = "", country = "all", sort = "match_desc" } = {}) {
  const q = search.trim().toLowerCase();
  const filtered = list.filter((j) => {
    if (!matchesCountryFilter(j, country)) return false;
    if (!q) return true;
    return `${j.title} ${j.company} ${j.location} ${j.source} ${(j.tags || []).join(" ")} ${(j.matched_skills || []).join(" ")}`
      .toLowerCase()
      .includes(q);
  });
  return sortJobsList(filtered, sort);
}

function renderAppliedJobs() {
  const tbody = document.getElementById("appliedTableBody");
  if (!tbody) return;
  const q = document.getElementById("appliedSearchInput")?.value || "";
  const country = document.getElementById("appliedCountryFilter")?.value || "all";
  const sort = document.getElementById("appliedSortFilter")?.value || "newest";
  const filtered = filterAndSortJobs(state.appliedJobs, { search: q, country, sort });

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty">No applied jobs matching these filters.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((j) => {
      const countryInfo = detectJobCountry(j);
      const pdfBtn = j.tailored_resume_path
        ? `<a class="btn btn-secondary btn-sm" href="/api/jobs/${j.id}/resume-pdf" target="_blank">Resume PDF</a>`
        : "";
      const coverBtn = j.cover_letter
        ? `<a class="btn btn-secondary btn-sm" href="/api/jobs/${j.id}/cover-letter-pdf" target="_blank">Cover PDF</a>`
        : "";
      const shotBtn = j.screenshot_path
        ? `<a class="btn btn-secondary btn-sm" href="/api/jobs/${j.id}/screenshot" target="_blank">Shot</a>`
        : "";
      return `
        <tr>
          <td><span class="score-pill">${j.match_score || 0}%</span></td>
          <td>
            <div class="job-title">${escapeHtml(j.title)}</div>
            <div class="job-meta">${escapeHtml(j.company)}</div>
          </td>
          <td>
            <div>${escapeHtml(j.source)} <span class="chip">${escapeHtml(countryInfo.label)}</span></div>
            <div class="job-meta">${escapeHtml(j.location)}</div>
          </td>
          <td>
            <span class="badge badge-applied">Applied</span>
            <div class="job-meta" style="margin-top:0.25rem;">${escapeHtml(j.application_notes || "Submitted")}</div>
          </td>
          <td>
            <div class="actions-cell">
              <button class="btn btn-secondary btn-sm" onclick="openJobModal(${j.id})">Details</button>
              <button class="btn btn-secondary btn-sm" onclick="openCoverLetterModal(${j.id})">Cover</button>
              <a class="btn btn-secondary btn-sm" href="${escapeHtml(j.apply_url)}" target="_blank">Open</a>
              ${pdfBtn}
              ${coverBtn}
              ${shotBtn}
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

function getFilteredJobs() {
  return filterAndSortJobs(state.jobs, {
    search: document.getElementById("searchInput")?.value || "",
    country: document.getElementById("countryFilter")?.value || "all",
    sort: document.getElementById("sortFilter")?.value || "match_desc",
  });
}

function updateSelectionControls() {
  const filtered = getFilteredJobs();
  const count = state.selectedJobIds.size;
  const delBtn = document.getElementById("deleteSelectedBtn");
  if (delBtn) delBtn.textContent = `Delete Selected (${count})`;

  const headerChk = document.getElementById("selectAllJobs");
  if (headerChk) {
    const allSelected = filtered.length > 0 && filtered.every((j) => state.selectedJobIds.has(j.id));
    headerChk.checked = allSelected;
  }

  const selectAllBtn = document.getElementById("selectAllBtn");
  if (selectAllBtn) {
    const allSelected = filtered.length > 0 && filtered.every((j) => state.selectedJobIds.has(j.id));
    selectAllBtn.textContent = allSelected ? "Unselect All" : "Select All";
  }
}

function renderJobs() {
  const tbody = document.getElementById("jobsTableBody");
  const filtered = getFilteredJobs();
  const countEl = document.getElementById("jobsCountLabel");
  if (countEl) {
    countEl.textContent = state.jobs.length ? `Showing ${filtered.length} of ${state.jobs.length}` : "";
  }

  if (!filtered.length) {
    const hasResume = !!(state.profile && (state.profile.master_resume_text || state.profile.structured_resume));
    const emptyMsg = state.jobs.length
      ? "No matching jobs in this view."
      : hasResume
        ? 'Master resume is saved and ready. Click "Dry Run" or "Run Full Auto" to discover matching jobs.'
        : 'No jobs yet. Upload your PDF resume in "Master PDF & Profile", then click "Run Full Auto".';
    tbody.innerHTML = `<tr><td colspan="6" class="empty">${emptyMsg}</td></tr>`;
    updateSelectionControls();
    return;
  }

  tbody.innerHTML = filtered
    .map((j) => {
      const checked = state.selectedJobIds.has(j.id) ? "checked" : "";
      const countryInfo = detectJobCountry(j);
      const remoteChip = isRemoteJob(j) && countryInfo.key !== "remote" ? ` <span class="chip chip-ok">Remote</span>` : "";
      const pdfBtn = j.tailored_resume_path
        ? `<a class="btn btn-secondary btn-sm" href="/api/jobs/${j.id}/resume-pdf" target="_blank">PDF</a>`
        : "";
      const shotBtn = j.screenshot_path
        ? `<a class="btn btn-secondary btn-sm" href="/api/jobs/${j.id}/screenshot" target="_blank">Shot</a>`
        : "";
      const manualBtn = j.status !== "applied"
        ? `<button class="btn btn-secondary btn-sm" onclick="markApplied(${j.id})">Mark Applied</button>`
        : "";
      return `
        <tr>
          <td><input type="checkbox" class="job-select-chk" data-id="${j.id}" ${checked} /></td>
          <td><span class="score-pill">${j.match_score || 0}%</span></td>
          <td>
            <div class="job-title">${escapeHtml(j.title)}</div>
            <div class="job-meta">${escapeHtml(j.company)}</div>
            ${j.application_notes ? `<div class="job-meta">${escapeHtml(j.application_notes.slice(0, 120))}</div>` : ""}
          </td>
          <td>
            <div>${escapeHtml(j.source)} <span class="chip">${escapeHtml(countryInfo.label)}</span>${remoteChip}</div>
            <div class="job-meta">${escapeHtml(j.location)}</div>
          </td>
          <td><span class="badge badge-${escapeHtml(j.status)}">${escapeHtml(j.status.replaceAll("_", " "))}</span></td>
          <td>
            <div class="actions-cell">
              <button class="btn btn-secondary btn-sm" onclick="openJobModal(${j.id})">Details</button>
              <button class="btn btn-secondary btn-sm" onclick="openAtsForJob(${j.id})">ATS Gaps</button>
              <button class="btn btn-secondary btn-sm" onclick="tailorJob(${j.id})">Tailor</button>
              <button class="btn btn-secondary btn-sm" onclick="openCoverLetterModal(${j.id})">Cover</button>
              <button class="btn btn-primary btn-sm" onclick="applyJob(${j.id}, false)">Apply</button>
              <a class="btn btn-secondary btn-sm" href="${escapeHtml(j.apply_url)}" target="_blank">Open</a>
              ${pdfBtn}
              ${shotBtn}
              ${manualBtn}
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".job-select-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      const id = Number(chk.dataset.id);
      if (chk.checked) state.selectedJobIds.add(id);
      else state.selectedJobIds.delete(id);
      updateSelectionControls();
    });
  });

  updateSelectionControls();
  populateAtsJobSelector();
}

let atsState = { jobId: null, analysis: null };

function populateAtsJobSelector() {
  const sel = document.getElementById("atsJobSelect");
  if (!sel) return;
  const current = sel.value;
  sel.innerHTML = `<option value="">-- Or paste custom JD below --</option>` +
    state.jobs.slice(0, 100).map((j) => `<option value="${j.id}">[${j.match_score || 0}%] ${escapeHtml(j.title)} — ${escapeHtml(j.company)}</option>`).join("");
  if (current) sel.value = current;
}

function switchTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === tabId));
}

window.openAtsForJob = async (id) => {
  const j = state.jobs.find((x) => x.id === id);
  if (!j) return;
  atsState.jobId = id;
  document.getElementById("atsJobSelect").value = String(id);
  document.getElementById("atsTitle").value = j.title || "";
  document.getElementById("atsCompany").value = j.company || "";
  document.getElementById("atsDescription").value = j.description || "";
  switchTab("atsTab");
  await runAtsAnalysis();
};

function updateProjectedScoreBanner() {
  const a = atsState.analysis;
  const banner = document.getElementById("atsScoreBanner");
  if (!a || !banner) return;
  const selectedBoost = Array.from(document.querySelectorAll(".ats-gap-chk:checked"))
    .reduce((acc, el) => acc + Number(el.dataset.boost || 0), 0);
  const dynamicProjected = Math.min(98, Math.max(a.current_ats_score, Math.min(a.projected_ats_score, a.current_ats_score + selectedBoost)));
  banner.textContent =
    `Current ATS Score: ${a.current_ats_score}%\n` +
    `Projected ATS Score (with selected points): ${dynamicProjected}% (Full Potential: ${a.projected_ats_score}%)\n\n` +
    `${a.summary_assessment || ""}`;
}

function renderAtsAnalysis(a) {
  atsState.analysis = a;
  const kwBox = document.getElementById("atsKeywordsBox");
  const matchedChips = (a.matched_keywords || []).map((k) => `<span class="chip chip-ok">✓ ${escapeHtml(k)}</span>`).join("");
  const missingChips = (a.missing_keywords || []).map((k) => `<span class="chip chip-miss">Missing: ${escapeHtml(k)}</span>`).join("");
  kwBox.innerHTML = `<div class="chip-list">${matchedChips}${missingChips}</div>`;

  const list = document.getElementById("atsGapsList");
  const gaps = a.gaps || [];
  if (!gaps.length) {
    list.innerHTML = `<div class="hint">No major gaps detected! You can still click "Build ATS Resume PDF" to optimize formatting and keyword ordering.</div>`;
    updateProjectedScoreBanner();
    return;
  }

  list.innerHTML = gaps.map((g, idx) => `
    <div class="gap-card">
      <div class="gap-header">
        <label class="checkbox-label">
          <input type="checkbox" class="ats-gap-chk" data-idx="${idx}" data-boost="${g.estimated_score_boost || 5}" ${g.requires_candidate_confirmation ? "" : "checked"} />
          <strong>${escapeHtml(g.gap_title)}</strong>
          <span class="badge badge-idle">${escapeHtml(g.category)}</span>
        </label>
        <span class="badge badge-applied">+${g.estimated_score_boost || 5}% ATS</span>
      </div>
      <div class="job-meta"><strong>JD Requirement:</strong> ${escapeHtml(g.jd_requirement)}</div>
      <div class="job-meta"><strong>Gap:</strong> ${escapeHtml(g.why_missing)} ${g.requires_candidate_confirmation ? "(Confirm you have this before adding)" : "(Safe rephrase from your resume)"}</div>
      <label style="font-size:0.78rem;color:var(--muted);">Skill Keyword to Add:
        <input class="ats-gap-skill" data-idx="${idx}" value="${escapeHtml(g.suggested_skill || "")}" placeholder="Optional skill keyword" />
      </label>
      <label style="font-size:0.78rem;color:var(--muted);">Suggested Resume Bullet (editable):
        <textarea class="ats-gap-bullet" data-idx="${idx}" rows="2">${escapeHtml(g.suggested_bullet || "")}</textarea>
      </label>
    </div>
  `).join("");

  list.querySelectorAll(".ats-gap-chk").forEach((chk) => {
    chk.addEventListener("change", updateProjectedScoreBanner);
  });
  updateProjectedScoreBanner();
}

async function runAtsAnalysis() {
  const description = document.getElementById("atsDescription").value.trim();
  if (!description) return showToast("Paste a Job Description or choose a job first.");
  const btn = document.getElementById("atsAnalyzeBtn");
  const banner = document.getElementById("atsScoreBanner");
  btn.disabled = true;
  btn.textContent = "Analyzing...";
  banner.textContent = "Analyzing your resume against the Job Description with Gemini (may take a few seconds)...";
  try {
    showToast("Analyzing resume vs JD for ATS gaps...");
    document.getElementById("atsDownloadPdfLink").classList.add("hidden");
    const res = await api("/api/ats/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: atsState.jobId,
        title: document.getElementById("atsTitle").value.trim(),
        company: document.getElementById("atsCompany").value.trim(),
        description,
      }),
    });
    renderAtsAnalysis(res.data);
    showToast(`ATS Score: ${res.data.current_ats_score}% → Potential ${res.data.projected_ats_score}%`);
  } catch (err) {
    banner.textContent = `Error: ${err.message}`;
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Analyze JD & Find Gaps";
  }
}

async function buildAtsPdf() {
  const description = document.getElementById("atsDescription").value.trim();
  if (!description) return showToast("Paste a Job Description first.");

  const approvedSkills = [];
  const approvedBullets = [];
  document.querySelectorAll(".ats-gap-chk:checked").forEach((chk) => {
    const idx = chk.dataset.idx;
    const sk = document.querySelector(`.ats-gap-skill[data-idx="${idx}"]`)?.value.trim();
    const bl = document.querySelector(`.ats-gap-bullet[data-idx="${idx}"]`)?.value.trim();
    if (sk) approvedSkills.push(sk);
    if (bl) approvedBullets.push(bl);
  });

  const btn = document.getElementById("atsBuildBtn");
  const banner = document.getElementById("atsScoreBanner");
  btn.disabled = true;
  btn.textContent = "Building PDF...";
  try {
    showToast("Building ATS Resume PDF with approved points...");
    const res = await api("/api/ats/build-pdf", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: atsState.jobId,
        title: document.getElementById("atsTitle").value.trim(),
        company: document.getElementById("atsCompany").value.trim(),
        description,
        approved_skills: approvedSkills,
        approved_bullets: approvedBullets,
        extra_notes: document.getElementById("atsExtraNotes").value.trim(),
      }),
    });
    const d = res.data;
    const link = document.getElementById("atsDownloadPdfLink");
    link.href = d.pdf_url;
    link.classList.remove("hidden");
    banner.textContent =
      `ATS Resume Built! Updated ATS Score: ${d.final_ats_score}%\n\nChanges Applied:\n` +
      (d.changes_made || []).map((c) => `• ${c}`).join("\n");
    showToast(res.message);
    await Promise.all([loadJobs(), loadStats()]);
  } catch (err) {
    banner.textContent = `Error: ${err.message}`;
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Build ATS Resume PDF";
  }
}

function toggleSelectAllVisible(forceState) {
  const filtered = getFilteredJobs();
  const shouldSelect =
    typeof forceState === "boolean"
      ? forceState
      : !(filtered.length > 0 && filtered.every((j) => state.selectedJobIds.has(j.id)));

  filtered.forEach((j) => {
    if (shouldSelect) state.selectedJobIds.add(j.id);
    else state.selectedJobIds.delete(j.id);
  });
  renderJobs();
}

async function deleteSelectedJobs() {
  const ids = Array.from(state.selectedJobIds);
  if (!ids.length) {
    showToast("Select at least one job first.");
    return;
  }
  if (!confirm(`Delete ${ids.length} selected job(s)?`)) return;
  try {
    const res = await api("/api/jobs/delete-bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_ids: ids }),
    });
    ids.forEach((id) => state.selectedJobIds.delete(id));
    showToast(res.message);
    await Promise.all([loadJobs(), loadStats()]);
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteAllJobs() {
  if (!confirm("Delete all non-applied jobs? Your Applied Jobs history, profile, and master resume will be kept.")) return;
  try {
    const res = await api("/api/jobs", { method: "DELETE" });
    state.selectedJobIds.clear();
    showToast(res.message);
    await Promise.all([loadJobs(), loadAppliedJobs(), loadStats()]);
  } catch (err) {
    showToast(err.message);
  }
}

window.tailorJob = async (id) => {
  try {
    showToast("Tailoring resume PDF with Gemini...");
    await api(`/api/jobs/${id}/tailor`, { method: "POST" });
    showToast("Tailored PDF generated!");
    await Promise.all([loadJobs(), loadStats()]);
  } catch (err) {
    showToast(err.message);
  }
};

window.applyJob = async (id, dryRun) => {
  try {
    showToast(dryRun ? "Running dry-run form fill..." : "Running Playwright auto-apply...");
    const res = await api(`/api/jobs/${id}/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dryRun }),
    });
    const moved = res.data && res.data.status === "applied" ? " Moved to Applied Jobs!" : "";
    showToast(`${res.message}${moved}`);
    await Promise.all([loadJobs(), loadAppliedJobs(), loadStats()]);
  } catch (err) {
    showToast(err.message);
  }
};

window.markApplied = async (id) => {
  try {
    await api(`/api/jobs/${id}/mark-applied`, { method: "POST" });
    showToast("Moved to Applied Jobs!");
    await Promise.all([loadJobs(), loadAppliedJobs(), loadStats()]);
  } catch (err) {
    showToast(err.message);
  }
};

function findJobById(id) {
  return state.jobs.find((x) => x.id === id) || state.appliedJobs.find((x) => x.id === id);
}

window.openJobModal = (id) => {
  const j = findJobById(id);
  if (!j) return;
  document.getElementById("modalTitle").textContent = `${j.title} — ${j.company}`;
  document.getElementById("modalSubtitle").textContent = `${j.source} • ${j.location} • Match ${j.match_score}%`;
  document.getElementById("modalBody").innerHTML = `
    <div><strong>Match Assessment:</strong><div class="detail-box">${escapeHtml(j.match_reason || "Not scored yet.")}\nMatched Skills: ${(j.matched_skills || []).join(", ")}\nMissing Skills: ${(j.missing_skills || []).join(", ")}</div></div>
    ${j.tailored_summary ? `<div><strong>Tailoring Summary:</strong><div class="detail-box">${escapeHtml(j.tailored_summary)}</div></div>` : ""}
    ${j.cover_letter ? `<div><strong>Tailored Cover Letter:</strong><div class="detail-box">${escapeHtml(j.cover_letter)}</div></div>` : ""}
    ${j.application_notes ? `<div><strong>Application Notes:</strong><div class="detail-box">${escapeHtml(j.application_notes)}</div></div>` : ""}
    <div><strong>Job Description:</strong><div class="detail-box">${escapeHtml(j.description || "No description")}</div></div>
  `;
  document.getElementById("jobModal").classList.remove("hidden");
};

let activeCoverLetterJobId = null;

window.openCoverLetterModal = async (id) => {
  const j = findJobById(id);
  if (!j) return;
  activeCoverLetterJobId = id;
  document.getElementById("clModalTitle").textContent = `Cover Letter — ${j.title}`;
  document.getElementById("clModalSubtitle").textContent = `${j.company} • ${j.location}`;
  document.getElementById("clModalText").value = j.cover_letter || "";
  document.getElementById("clModalHighlights").textContent = "";
  const pdfLink = document.getElementById("clModalPdfLink");
  if (j.cover_letter) {
    pdfLink.href = `/api/jobs/${id}/cover-letter-pdf`;
    pdfLink.classList.remove("hidden");
  } else {
    pdfLink.classList.add("hidden");
  }
  document.getElementById("coverLetterModal").classList.remove("hidden");

  if (!j.cover_letter) {
    await generateModalCoverLetter();
  }
};

async function generateModalCoverLetter() {
  if (!activeCoverLetterJobId) return;
  try {
    showToast("Generating cover letter from job description...");
    const res = await api(`/api/jobs/${activeCoverLetterJobId}/cover-letter`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tone: document.getElementById("clModalTone").value,
        extra_notes: document.getElementById("clModalNotes").value.trim(),
      }),
    });
    document.getElementById("clModalText").value = res.data.cover_letter || "";
    const highlights = res.data.key_highlights || [];
    document.getElementById("clModalHighlights").textContent = highlights.length
      ? `Addressed JD Highlights: ${highlights.join(" • ")}`
      : "";
    const pdfLink = document.getElementById("clModalPdfLink");
    pdfLink.href = `/api/jobs/${activeCoverLetterJobId}/cover-letter-pdf`;
    pdfLink.classList.remove("hidden");
    showToast(res.message);
    await loadJobs();
  } catch (err) {
    showToast(err.message);
  }
}

async function startPipeline(dryRun) {
  try {
    const res = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dryRun, auto_apply: !dryRun }),
    });
    showToast(res.message);
    await loadRuns();
    startPolling();
  } catch (err) {
    showToast(err.message);
  }
}

async function stopPipeline() {
  try {
    const res = await api("/api/runs/stop", { method: "POST" });
    showToast(res.message);
    await loadRuns();
  } catch (err) {
    showToast(err.message);
  }
}

async function loadRuns() {
  const runs = await api("/api/runs");
  const container = document.getElementById("runsList");
  const badge = document.getElementById("runBadge");
  const stopTopBtn = document.getElementById("stopTopBtn");
  const stopRunBtn = document.getElementById("stopRunBtn");

  if (!runs.length) {
    container.textContent = "No runs recorded yet.";
    badge.textContent = "Idle";
    badge.className = "badge badge-idle";
    if (stopTopBtn) stopTopBtn.classList.add("hidden");
    if (stopRunBtn) stopRunBtn.classList.add("hidden");
    return null;
  }

  const latest = runs[0];
  const running = latest.status === "running";
  badge.textContent = running ? "Running" : latest.status;
  badge.className = `badge ${
    running ? "badge-running" : latest.status === "failed" ? "badge-failed" : latest.status === "stopped" ? "badge-stopped" : latest.status === "completed" ? "badge-applied" : "badge-idle"
  }`;
  if (stopTopBtn) stopTopBtn.classList.toggle("hidden", !running);
  if (stopRunBtn) stopRunBtn.classList.toggle("hidden", !running);

  container.innerHTML = runs
    .map(
      (r) => `
      <div class="run-item">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;">
          <div><strong>Run #${r.id}</strong> • <span class="badge badge-${r.status === "running" ? "matched" : r.status === "failed" ? "failed" : r.status === "stopped" ? "stopped" : "applied"}">${escapeHtml(r.status)}</span></div>
          ${r.status === "running" ? `<button type="button" class="btn btn-danger btn-sm" onclick="stopPipeline()">Stop Run</button>` : ""}
        </div>
        <div class="job-meta">Fetched: ${r.fetched_count} | Matched: ${r.matched_count} | Tailored: ${r.tailored_count} | Applied: ${r.applied_count} | Manual Action: ${r.manual_action_count}</div>
        ${r.error ? `<div class="job-meta" style="color:#f87171;margin-top:0.35rem;">Error: ${escapeHtml(r.error)}</div>` : ""}
        <div class="run-logs">${escapeHtml((r.logs || []).join("\n"))}</div>
      </div>`
    )
    .join("");
  return latest;
}

window.stopPipeline = stopPipeline;

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    const latest = await loadRuns();
    await Promise.all([loadStats(), loadJobs(), loadAppliedJobs()]);
    if (!latest || latest.status !== "running") {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      if (latest && latest.status === "failed") {
        showToast(latest.error || "Run failed. Check Run Logs tab.");
      } else if (latest && latest.status === "stopped") {
        showToast(`Run #${latest.id} stopped.`);
      } else if (latest && latest.status === "completed") {
        showToast(`Run #${latest.id} completed: ${latest.matched_count} matched, ${latest.applied_count} applied.`);
      }
    }
  }, 2500);
}

function showAuthScreen(mode = "login") {
  state.user = null;
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  document.getElementById("authScreen")?.classList.remove("hidden");
  document.getElementById("dashboardContent")?.classList.add("hidden");
  document.getElementById("topActions")?.classList.add("hidden");
  switchAuthMode(mode);
}

function switchAuthMode(mode) {
  const isLogin = mode !== "register";
  document.getElementById("showLoginTabBtn")?.classList.toggle("active", isLogin);
  document.getElementById("showRegisterTabBtn")?.classList.toggle("active", !isLogin);
  document.getElementById("loginForm")?.classList.toggle("hidden", !isLogin);
  document.getElementById("registerForm")?.classList.toggle("hidden", isLogin);
}

async function enterAuthenticatedApp(user) {
  state.user = user;
  document.getElementById("authScreen")?.classList.add("hidden");
  document.getElementById("dashboardContent")?.classList.remove("hidden");
  document.getElementById("topActions")?.classList.remove("hidden");
  const badge = document.getElementById("userBadge");
  if (badge) badge.textContent = user.full_name ? `${user.full_name} (${user.email})` : user.email;
  await Promise.all([loadProfile(), loadStats(), loadJobs(), loadAppliedJobs()]);
  renderJobs();
  const latest = await loadRuns();
  if (latest && latest.status === "running") startPolling();
}

async function loadEnvironmentNotice() {
  try {
    const env = await api("/api/env");
    const box = document.getElementById("envNotice");
    if (!box) return;
    if (env.vercel) {
      const dbMsg = env.persistent_db
        ? env.db_backend === "supabase"
          ? "Connected to persistent Supabase database."
          : "Connected to persistent Postgres database."
        : env.db_error
          ? `Database connection issue (${env.db_error}) — using temporary /tmp SQLite (resets on refresh).`
          : "Using temporary /tmp SQLite on Vercel — uploaded resumes & jobs reset on refresh until you add SUPABASE_URL + SUPABASE_KEY + GEMINI_API_KEY in Vercel Settings -> Environment Variables and Redeploy.";
      box.textContent = `Vercel Serverless Mode: Job Finder, ATS Gap & Builder, and Cover Letter Generator are active. ${dbMsg} Desktop browser auto-apply & Open Login Browser require running locally (.\\run.ps1).`;
      box.classList.remove("hidden");
      const loginBtn = document.getElementById("loginBrowserBtn");
      if (loginBtn) loginBtn.disabled = true;
    } else if (env.db_error) {
      box.textContent = `Database warning: ${env.db_error} — currently using local SQLite fallback.`;
      box.classList.remove("hidden");
    }
  } catch (e) {}
}

window.addEventListener("DOMContentLoaded", async () => {
  setupTabs();
  document.getElementById("profileForm").addEventListener("submit", saveProfileForms);
  document.getElementById("settingsForm").addEventListener("submit", saveProfileForms);
  document.getElementById("uploadResumeBtn").addEventListener("click", uploadResume);
  document.getElementById("statusFilter").addEventListener("change", () => {
    state.selectedJobIds.clear();
    loadJobs();
  });
  document.getElementById("countryFilter").addEventListener("change", () => {
    state.selectedJobIds.clear();
    renderJobs();
  });
  document.getElementById("sortFilter").addEventListener("change", renderJobs);
  document.getElementById("searchInput").addEventListener("input", renderJobs);
  document.getElementById("selectAllJobs").addEventListener("change", (e) => toggleSelectAllVisible(e.target.checked));
  document.getElementById("selectAllBtn").addEventListener("click", () => toggleSelectAllVisible());
  document.getElementById("deleteSelectedBtn").addEventListener("click", deleteSelectedJobs);
  document.getElementById("deleteAllBtn").addEventListener("click", deleteAllJobs);
  document.getElementById("selectAllSourcesBtn").addEventListener("click", () => {
    document.querySelectorAll(".src-chk").forEach((c) => (c.checked = true));
  });
  document.getElementById("clearAllSourcesBtn").addEventListener("click", () => {
    document.querySelectorAll(".src-chk").forEach((c) => (c.checked = false));
  });
  document.getElementById("refreshJobsBtn").addEventListener("click", () => Promise.all([loadJobs(), loadAppliedJobs(), loadStats()]));
  document.getElementById("appliedCountryFilter").addEventListener("change", renderAppliedJobs);
  document.getElementById("appliedSortFilter").addEventListener("change", renderAppliedJobs);
  document.getElementById("appliedSearchInput").addEventListener("input", renderAppliedJobs);
  document.getElementById("refreshAppliedBtn").addEventListener("click", () => Promise.all([loadAppliedJobs(), loadStats()]));
  document.getElementById("refreshRunsBtn").addEventListener("click", loadRuns);
  document.getElementById("clearRunsBtn").addEventListener("click", async () => {
    if (!confirm("Clear all completed and failed run logs?")) return;
    try {
      const res = await api("/api/runs", { method: "DELETE" });
      showToast(res.message);
      await loadRuns();
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("stopTopBtn").addEventListener("click", stopPipeline);
  document.getElementById("stopRunBtn").addEventListener("click", stopPipeline);
  document.getElementById("dryRunBtn").addEventListener("click", () => startPipeline(true));
  document.getElementById("fullAutoBtn").addEventListener("click", () => startPipeline(false));
  document.getElementById("loginBrowserBtn").addEventListener("click", async () => {
    try {
      const res = await api("/api/browser/login", { method: "POST" });
      showToast(res.message);
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("closeModalBtn").addEventListener("click", () => document.getElementById("jobModal").classList.add("hidden"));
  document.getElementById("atsJobSelect").addEventListener("change", (e) => {
    const id = Number(e.target.value);
    if (!id) {
      atsState.jobId = null;
      return;
    }
    const j = state.jobs.find((x) => x.id === id);
    if (j) {
      atsState.jobId = id;
      document.getElementById("atsTitle").value = j.title || "";
      document.getElementById("atsCompany").value = j.company || "";
      document.getElementById("atsDescription").value = j.description || "";
    }
  });
  document.getElementById("atsAnalyzeBtn").addEventListener("click", runAtsAnalysis);
  document.getElementById("atsBuildBtn").addEventListener("click", buildAtsPdf);
  document.getElementById("atsSelectAllGapsBtn").addEventListener("click", () => {
    document.querySelectorAll(".ats-gap-chk").forEach((c) => (c.checked = true));
    updateProjectedScoreBanner();
  });
  document.getElementById("atsClearGapsBtn").addEventListener("click", () => {
    document.querySelectorAll(".ats-gap-chk").forEach((c) => (c.checked = false));
    updateProjectedScoreBanner();
  });
  document.getElementById("closeClModalBtn").addEventListener("click", () => document.getElementById("coverLetterModal").classList.add("hidden"));
  document.getElementById("clModalGenBtn").addEventListener("click", generateModalCoverLetter);
  document.getElementById("clModalSaveBtn").addEventListener("click", async () => {
    if (!activeCoverLetterJobId) return;
    try {
      const res = await api(`/api/jobs/${activeCoverLetterJobId}/cover-letter`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cover_letter: document.getElementById("clModalText").value }),
      });
      const pdfLink = document.getElementById("clModalPdfLink");
      pdfLink.href = `/api/jobs/${activeCoverLetterJobId}/cover-letter-pdf`;
      pdfLink.classList.remove("hidden");
      showToast(res.message);
      await loadJobs();
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("clModalCopyBtn").addEventListener("click", async () => {
    const txt = document.getElementById("clModalText").value;
    if (!txt.trim()) return showToast("Nothing to copy.");
    await navigator.clipboard.writeText(txt);
    showToast("Cover letter copied to clipboard!");
  });

  document.getElementById("standaloneCoverForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      showToast("Generating tailored cover letter from JD...");
      const res = await api("/api/cover-letter/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: f.elements["title"].value.trim(),
          company: f.elements["company"].value.trim(),
          location: f.elements["location"].value.trim(),
          tone: f.elements["tone"].value,
          extra_notes: f.elements["extra_notes"].value.trim(),
          description: f.elements["description"].value.trim(),
        }),
      });
      document.getElementById("clSubjectBox").textContent = res.data.subject
        ? `Subject: ${res.data.subject}`
        : "Cover Letter Ready";
      document.getElementById("clHighlightsBox").textContent =
        (res.data.key_highlights || []).map((h) => `• ${h}`).join("\n") || "Tailored to JD requirements.";
      document.getElementById("clOutputText").value = res.data.cover_letter || "";
      showToast(res.message);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("copyStandaloneClBtn").addEventListener("click", async () => {
    const txt = document.getElementById("clOutputText").value;
    if (!txt.trim()) return showToast("Generate a cover letter first.");
    await navigator.clipboard.writeText(txt);
    showToast("Cover letter copied to clipboard!");
  });

  document.getElementById("downloadStandaloneClPdfBtn").addEventListener("click", async () => {
    const txt = document.getElementById("clOutputText").value.trim();
    if (!txt) return showToast("Generate a cover letter first.");
    const f = document.getElementById("standaloneCoverForm");
    try {
      const resp = await fetch("/api/cover-letter/pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: f.elements["title"].value.trim() || "Target Role",
          company: f.elements["company"].value.trim(),
          cover_letter: txt,
        }),
      });
      if (!resp.ok) throw new Error("Failed to export cover letter PDF.");
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "cover_letter.pdf";
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("addManualJobBtn").addEventListener("click", () => document.getElementById("manualJobModal").classList.remove("hidden"));
  document.getElementById("closeManualModalBtn").addEventListener("click", () => document.getElementById("manualJobModal").classList.add("hidden"));
  document.getElementById("manualJobForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      showToast("Saving job & tailoring PDF with Gemini...");
      const res = await api("/api/jobs/manual", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: f.elements["title"].value.trim(),
          company: f.elements["company"].value.trim(),
          location: f.elements["location"].value.trim(),
          source: f.elements["source"].value,
          url: f.elements["url"].value.trim(),
          description: f.elements["description"].value.trim(),
          auto_tailor: true,
        }),
      });
      showToast(res.message);
      f.reset();
      document.getElementById("manualJobModal").classList.add("hidden");
      await Promise.all([loadJobs(), loadStats()]);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("showLoginTabBtn")?.addEventListener("click", () => switchAuthMode("login"));
  document.getElementById("showRegisterTabBtn")?.addEventListener("click", () => switchAuthMode("register"));
  document.getElementById("loginForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: f.elements["email"].value.trim(),
          password: f.elements["password"].value,
        }),
      });
      showToast(res.message);
      f.reset();
      await enterAuthenticatedApp(res.data.user);
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("registerForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      const res = await api("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: f.elements["full_name"].value.trim(),
          email: f.elements["email"].value.trim(),
          password: f.elements["password"].value,
        }),
      });
      showToast(res.message);
      f.reset();
      await enterAuthenticatedApp(res.data.user);
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("logoutBtn")?.addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    showToast("Signed out.");
    showAuthScreen("login");
  });

  await loadEnvironmentNotice();
  try {
    const me = await api("/api/auth/me");
    if (me.authenticated && me.user) {
      await enterAuthenticatedApp(me.user);
    } else {
      showAuthScreen("login");
    }
  } catch (err) {
    showAuthScreen("login");
  }
});
