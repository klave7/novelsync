const state = {
  view: "library",
  detailTab: "chapters",
  books: [],
  librarySearch: "",
  libraryFilter: "all",
  librarySort: "title",
  activeBookId: null,
  activeBook: null,
  chapters: [],
  allBookChapters: [],
  chapterFilter: "all",
  chapterSearch: "",
  selectedChapters: new Set(),
  previewChapter: null,
  previewMode: "cleaned",
  globalSettings: {},
  nextSyncAt: null,
  manualSyncPaused: false,
  cleanItems: [],
  cleanSelected: new Set(),
  pollTimer: null,
};

const NON_STORY_PATTERNS = [
  /\bannouncement\b/i,
  /\bhiatus\b/i,
  /\bpatreon\b/i,
  /\bauthor('s)?\s*note\b/i,
  /\ba\/n\b/i,
  /\bstub(bed|bing)?\b/i,
  /\bkindle\s+unlimited\b/i,
  /\bamazon\s+(launch|release)\b/i,
  /\bschedule\s+(update|change)\b/i,
  /\bdiscord\b/i,
  /\bupdate\s+notice\b/i,
  /\bthank\s+you\b/i,
  /\bcover\s+reveal\b/i,
];

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatDate(iso) {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatPublishedDate(iso) {
  if (!iso) return { label: "—", title: "" };
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return { label: iso, title: iso };
  }
  const label = d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
  const title = d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  return { label, title };
}

function formatLastUpdateAgo(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return { label: `Last update: ${iso}`, title: iso };
  }
  const diffMs = Date.now() - d.getTime();
  const days = Math.max(0, Math.floor(diffMs / 86400000));
  let label;
  if (days === 0) {
    label = "Last update today";
  } else if (days === 1) {
    label = "Last update 1 day ago";
  } else {
    label = `Last update ${days} days ago`;
  }
  const title = `Latest chapter published ${d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  })}`;
  return { label, title };
}

function formatNumber(n) {
  return Number(n || 0).toLocaleString();
}

function showToast(message, type = "info") {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4500);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    throw new Error((data && data.detail) || `Request failed (${res.status})`);
  }
  return data;
}

// --- View Switching ---

function switchView(viewName) {
  state.view = viewName;
  document.querySelectorAll(".view").forEach((el) => el.classList.remove("active"));
  document.getElementById(`view-${viewName}`).classList.add("active");

  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.view === viewName);
  });

  if (viewName === "library") {
    loadLibrary();
  } else if (viewName === "logs") {
    loadLogs();
  } else if (viewName === "settings") {
    loadSettings();
  }
}

// --- Library ---

async function loadLibrary() {
  try {
    const [books, status] = await Promise.all([api("/api/books"), api("/api/status")]);
    state.books = books;
    state.nextSyncAt = status.next_sync_at;
    state.manualSyncPaused = Boolean(status.manual_sync_paused);
    renderLibrary();
    ensurePolling(books.some((b) => b.status === "syncing" || b.progress));
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderBookTags(tagsStr, { maxVisible = 6, clickable = false } = {}) {
  const raw = String(tagsStr || "")
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  if (raw.length === 0) return "";

  const statusOrder = {
    stub: 0,
    hiatus: 1,
    dropped: 2,
    inactive: 3,
    completed: 4,
    ongoing: 5,
  };
  const sorted = [...raw].sort((a, b) => {
    const ka = a.toLowerCase();
    const kb = b.toLowerCase();
    const oa = Object.prototype.hasOwnProperty.call(statusOrder, ka) ? statusOrder[ka] : 99;
    const ob = Object.prototype.hasOwnProperty.call(statusOrder, kb) ? statusOrder[kb] : 99;
    return oa - ob;
  });

  const shown = maxVisible > 0 ? sorted.slice(0, maxVisible) : sorted;
  const hidden = maxVisible > 0 ? sorted.slice(maxVisible) : [];

  const chipClass = (tag) => {
    const low = tag.toLowerCase();
    if (low === "stub" || low === "dropped") return "tag-chip tag-chip-warn";
    if (low === "hiatus" || low === "inactive") return "tag-chip tag-chip-amber";
    if (low === "completed") return "tag-chip tag-chip-ok";
    if (low === "ongoing") return "tag-chip tag-chip-info";
    return "tag-chip";
  };

  const chips = shown.map((tag) => {
    const cls = `${chipClass(tag)}${clickable ? " tag-chip-btn" : ""}`;
    if (clickable) {
      return `<button type="button" class="${cls}" data-filter-tag="${escapeHtml(tag)}" title="Filter library by '${escapeHtml(tag)}'">${escapeHtml(tag)}</button>`;
    }
    return `<span class="${cls}">${escapeHtml(tag)}</span>`;
  });

  if (hidden.length > 0) {
    chips.push(
      `<span class="tag-chip" title="${escapeHtml(hidden.join(", "))}">+${hidden.length}</span>`
    );
  }

  return `<div class="book-tags-row">${chips.join("")}</div>`;
}

function renderLibrary() {
  const grid = document.getElementById("bookGrid");
  const empty = document.getElementById("emptyLibrary");
  const toolbar = document.getElementById("libraryToolbar");

  const totalBooks = state.books.length;
  const totalIncluded = state.books.reduce((s, b) => s + (b.included_chapters || 0), 0);
  const totalArchived = state.books.reduce((s, b) => s + (b.archived_chapters || 0), 0);
  const anySyncing = state.books.some((b) => b.status === "syncing" || b.progress);
  const anyManualSyncing = state.books.some(
    (b) => b.progress && b.progress.is_manual !== false
  );
  const anyManualPaused =
    state.manualSyncPaused ||
    state.books.some((b) => b.progress && b.progress.phase === "paused");

  const pauseAllBtn = document.getElementById("pauseAllBtn");
  if (pauseAllBtn) {
    pauseAllBtn.classList.toggle("hidden", !anyManualSyncing && !anyManualPaused);
    pauseAllBtn.textContent = anyManualPaused ? "▶ Resume Sync" : "⏸ Pause Sync";
    pauseAllBtn.classList.toggle("btn-primary", anyManualPaused);
    pauseAllBtn.classList.toggle("btn-warning", !anyManualPaused);
  }

  const cancelAllBtn = document.getElementById("cancelAllBtn");
  if (cancelAllBtn) {
    cancelAllBtn.classList.toggle("hidden", !anySyncing);
  }

  document.getElementById("statBooks").textContent = formatNumber(totalBooks);
  document.getElementById("statChapters").textContent = formatNumber(totalIncluded);
  document.getElementById("statArchived").textContent = formatNumber(totalArchived);
  document.getElementById("statNextSync").textContent = state.nextSyncAt
    ? formatDate(state.nextSyncAt)
    : "Disabled";

  if (totalBooks === 0) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    if (toolbar) toolbar.classList.add("hidden");
    return;
  }

  empty.classList.add("hidden");
  if (toolbar) toolbar.classList.remove("hidden");

  // Filter & sort books
  const q = (state.librarySearch || "").trim().toLowerCase();
  const filt = state.libraryFilter || "all";
  let visible = state.books.filter((b) => {
    if (q) {
      const hay = `${b.title || ""} ${b.author || ""} ${b.tags || ""} ${b.site_name || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (filt === "reading") return Boolean(b.hold_epub_updates);
    if (filt === "active") return b.auto_sync && !b.completed;
    if (filt === "paused") return !b.auto_sync && !b.completed;
    if (filt === "completed") return Boolean(b.completed);
    if (filt === "error") return b.status === "error";
    if (filt === "stubbed") return (b.archived_chapters || 0) > 0 || /\bstub\b/i.test(b.tags || "");
    if (filt === "custom_schedule") return Boolean((b.sync_time || "").trim());
    return true;
  });

  const sortBy = state.librarySort || "title";
  visible = [...visible].sort((a, b) => {
    if (sortBy === "updated") {
      return String(b.last_updated_at || "").localeCompare(String(a.last_updated_at || ""));
    }
    if (sortBy === "chapters") {
      return (b.included_chapters || 0) - (a.included_chapters || 0);
    }
    if (sortBy === "checked") {
      return String(b.last_checked_at || "").localeCompare(String(a.last_checked_at || ""));
    }
    if (sortBy === "added") {
      return String(b.created_at || "").localeCompare(String(a.created_at || ""));
    }
    return String(a.title || "").localeCompare(String(b.title || ""), undefined, { sensitivity: "base" });
  });

  if (visible.length === 0) {
    grid.innerHTML = `<div class="card" style="grid-column:1/-1; text-align:center; padding:32px; color:var(--text-muted);">No books match your current search or filter.</div>`;
    return;
  }

  grid.innerHTML = visible
    .map((book) => {
      const initials = (book.title || "?")
        .split(/\s+/)
        .slice(0, 2)
        .map((w) => w[0] || "")
        .join("")
        .toUpperCase();

      const coverHtml = book.has_cover
        ? `<img class="book-cover" src="/api/books/${book.id}/cover?v=${encodeURIComponent(book.last_updated_at || "1")}" alt="" data-open-book="${book.id}" />`
        : `<div class="book-cover" data-open-book="${book.id}">${escapeHtml(initials)}</div>`;

      const statusBadge =
        book.progress && book.progress.phase === "paused"
          ? `<span class="badge badge-amber">Paused</span>`
          : book.progress && book.progress.phase === "queued"
          ? `<span class="badge badge-amber">Queued</span>`
          : book.status === "syncing"
          ? `<span class="badge badge-site">Syncing...</span>`
          : book.pending_retry
          ? `<span class="badge badge-amber" title="Automatic retry scheduled">Retry ${book.pending_retry.attempt}/${book.pending_retry.max_attempts} @ ${formatDate(book.pending_retry.run_at)}</span>`
          : book.status === "error"
          ? `<span class="badge badge-error" title="${escapeHtml(book.last_error)}">Error</span>`
          : `<span class="badge badge-ok">Ready</span>`;

      const archivedBadge =
        book.archived_chapters > 0
          ? `<span class="badge badge-amber" title="Chapters removed from site but safely preserved locally">${book.archived_chapters} stub-protected</span>`
          : "";

      const autoSyncBadge = book.completed
        ? `<span class="badge badge-ok">Completed</span>`
        : book.auto_sync
        ? book.sync_time
          ? `<span class="badge badge-site" title="Custom daily sync time">⏰ ${escapeHtml(book.sync_time)}</span>`
          : `<span class="badge badge-muted">Daily Sync</span>`
        : `<span class="badge badge-muted">Paused</span>`;

      let progressHtml = "";
      if (book.progress) {
        const pct =
          book.progress.total > 0
            ? Math.round((book.progress.current / book.progress.total) * 100)
            : 25;
        progressHtml = `
          <div class="book-progress">
            <div class="help-text">${escapeHtml(book.progress.message || "Syncing...")}</div>
            <div class="progress-track">
              <div class="progress-fill" style="width: ${pct}%"></div>
            </div>
          </div>
        `;
      }

      const isSyncing = book.status === "syncing" || Boolean(book.progress);
      const isManualSync = Boolean(book.progress && book.progress.is_manual !== false);
      const isPausedSync = Boolean(book.progress && book.progress.phase === "paused");
      const lastUpdate = formatLastUpdateAgo(book.last_chapter_published_at);
      const tagsHtml = renderBookTags(book.tags, { maxVisible: 6, clickable: true });

      return `
        <article class="book-card">
          <div class="book-card-body">
            ${coverHtml}
            <div class="book-info">
              <div class="book-title" data-open-book="${book.id}">${escapeHtml(book.title)}</div>
              <div class="book-author">by ${escapeHtml(book.author)}</div>
              <div class="badge-row">
                <span class="badge badge-site">${escapeHtml(book.site_name)}</span>
                ${statusBadge}
                ${autoSyncBadge}
                ${book.hold_epub_updates ? `<span class="badge badge-amber" title="Marked as Reading — EPUB updates held while daily syncs continue archiving chapters">📖 Reading</span>` : ""}
                ${archivedBadge}
              </div>
              ${tagsHtml}
              <div class="book-meta-line">
                ${formatNumber(book.included_chapters)} / ${formatNumber(book.total_chapters)} chapters in EPUB
                ${book.ignored_chapters > 0 ? ` · ${book.ignored_chapters} ignored` : ""}
              </div>
              <div class="book-meta-line">
                ${lastUpdate ? `<span title="${escapeHtml(lastUpdate.title)}">${escapeHtml(lastUpdate.label)}</span> · ` : ""}Last checked: ${formatDate(book.last_checked_at)}
              </div>
            </div>
          </div>
          ${progressHtml}
          <div class="book-card-footer">
            <div style="display:flex; gap:6px; align-items:center;">
              <button class="btn btn-secondary btn-sm" data-open-book="${book.id}">Manage</button>
              <button
                class="btn ${book.hold_epub_updates ? "btn-warning" : "btn-ghost"} btn-sm"
                data-toggle-reading="${book.id}"
                data-reading-next="${book.hold_epub_updates ? "false" : "true"}"
                title="${
                  book.hold_epub_updates
                    ? "Currently marked as Reading (EPUB updates held). Click to resume EPUB updates."
                    : "Mark as Reading to hold EPUB updates while daily syncs keep archiving chapters"
                }"
              >${book.hold_epub_updates ? "📖 Reading" : "📖 Mark Reading"}</button>
            </div>
            <div style="display:flex; gap:6px;">
              ${
                isSyncing
                  ? `${
                      isManualSync
                        ? isPausedSync
                          ? `<button class="btn btn-primary btn-sm" data-resume-book="${book.id}">▶ Resume</button>`
                          : `<button class="btn btn-warning btn-sm" data-pause-book="${book.id}">⏸ Pause</button>`
                        : ""
                    }<button class="btn btn-danger btn-sm" data-cancel-book="${book.id}">✕ Cancel</button>`
                  : `<button class="btn btn-secondary btn-sm" data-sync-book="${book.id}">↻ Sync</button>`
              }
              ${
                book.has_error_log
                  ? `<a class="btn btn-danger btn-sm" href="/api/books/${book.id}/error-log" title="Download troubleshooting log">↓ Log</a>`
                  : ""
              }
              ${
                book.has_epub
                  ? `<a class="btn btn-primary btn-sm" href="/api/books/${book.id}/epub">↓ EPUB</a>`
                  : ""
              }
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

// --- Book Detail & Chapter Manager ---

async function openBookDetail(bookId, initialTab = "chapters") {
  state.activeBookId = bookId;
  state.activeBook = null;
  state.chapters = [];
  state.allBookChapters = [];
  state.detailTab = initialTab;
  state.chapterFilter = "all";
  state.chapterSearch = "";
  state.selectedChapters.clear();
  document.getElementById("chapterSearchInput").value = "";
  document.querySelectorAll("#chapterFilterPills .pill").forEach((p) => {
    p.classList.toggle("active", p.dataset.filter === "all");
  });
  switchDetailTab(initialTab);

  switchView("detail");
  await refreshBookDetail({ populateSettings: true });
}

function switchDetailTab(tabName) {
  state.detailTab = tabName;
  document.querySelectorAll("#detailSubTabs .detail-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.detailTab === tabName);
  });
  document
    .getElementById("detailTab-chapters")
    .classList.toggle("hidden", tabName !== "chapters");
  document
    .getElementById("detailTab-book-settings")
    .classList.toggle("hidden", tabName !== "book-settings");
  if (tabName === "book-settings" && state.activeBook) {
    populateBookSettingsForm(state.activeBook);
    if (state.allBookChapters.length === 0 && state.activeBookId) {
      api(`/api/books/${state.activeBookId}/chapters?filter_by=all`)
        .then((list) => {
          state.allBookChapters = list || [];
          populateChapterRangeSelects(state.activeBook);
        })
        .catch(() => {});
    }
  }
}

async function refreshBookDetail(opts = {}) {
  if (!state.activeBookId) return;
  const { isPoll = false, populateSettings = false } = opts;
  try {
    const params = new URLSearchParams({
      filter_by: state.chapterFilter,
      search: state.chapterSearch,
    });
    const needFullList = state.chapterFilter !== "all" || Boolean(state.chapterSearch.trim());
    const fetches = [
      api(`/api/books/${state.activeBookId}`),
      api(`/api/books/${state.activeBookId}/chapters?${params}`),
    ];
    if (needFullList) {
      fetches.push(api(`/api/books/${state.activeBookId}/chapters?filter_by=all`));
    }
    const [book, chapters, fullChapters] = await Promise.all(fetches);
    const prevChapterCount = state.allBookChapters.length;
    state.activeBook = book;
    state.chapters = chapters;
    state.allBookChapters = needFullList ? (fullChapters || []) : chapters;
    renderBookDetail();
    renderChaptersTable();
    if (state.detailTab === "book-settings") {
      if (!isPoll || populateSettings) {
        populateBookSettingsForm(book);
      } else if (state.allBookChapters.length !== prevChapterCount) {
        // Update chapter dropdown options during background sync without clobbering user focus/selections
        const activeEl = document.activeElement;
        const startSel = document.getElementById("bs_chapter_range_start");
        const endSel = document.getElementById("bs_chapter_range_end");
        if (activeEl !== startSel && activeEl !== endSel) {
          populateChapterRangeSelects(book, startSel.value, endSel.value);
        }
      }
    }
    ensurePolling(book.status === "syncing" || Boolean(book.progress));
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderBookDetail() {
  const b = state.activeBook;
  if (!b) return;

  const initials = (b.title || "?")
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0] || "")
    .join("")
    .toUpperCase();

  const coverHtml = b.has_cover
    ? `<img class="detail-cover" src="/api/books/${b.id}/cover?v=${encodeURIComponent(b.last_updated_at || "1")}" alt="" />`
    : `<div class="detail-cover">${escapeHtml(initials)}</div>`;

  const errorLine = b.last_error
    ? `<div class="help-text" style="color:#f87171; margin-top:6px;">Last error: ${escapeHtml(b.last_error)}</div>`
    : "";

  const retryLine = b.pending_retry
    ? `<div class="help-text" style="color:#fbbf24; margin-top:4px;">⏳ Automatic retry ${b.pending_retry.attempt}/${b.pending_retry.max_attempts} scheduled for ${formatDate(b.pending_retry.run_at)}</div>`
    : "";

  const epubLine = b.epub_path
    ? `<div class="help-text">EPUB path: <code>${escapeHtml(b.epub_path)}</code></div>`
    : `<div class="help-text">EPUB not built yet.</div>`;

  const lastUpdate = formatLastUpdateAgo(b.last_chapter_published_at);

  document.getElementById("bookDetailHeader").innerHTML = `
    ${coverHtml}
    <div class="detail-info">
      <div class="detail-title">${escapeHtml(b.title)}</div>
      <div class="detail-author">
        by ${escapeHtml(b.author)} ·
        <a href="${escapeHtml(b.source_url)}" target="_blank" rel="noopener">View on ${escapeHtml(b.site_name)} ↗</a>
      </div>
      <div class="badge-row">
        <span class="badge badge-ok">${formatNumber(b.included_chapters)} in EPUB</span>
        <span class="badge badge-muted">${formatNumber(b.total_words)} words</span>
        ${lastUpdate ? `<span class="badge badge-muted" title="${escapeHtml(lastUpdate.title)}">${escapeHtml(lastUpdate.label)}</span>` : ""}
        ${b.completed ? `<span class="badge badge-ok">Completed</span>` : ""}
        ${b.sync_time && !b.completed ? `<span class="badge badge-site">⏰ Daily @ ${escapeHtml(b.sync_time)}</span>` : ""}
        ${b.next_sync_at ? `<span class="badge badge-muted">Next sync: ${formatDate(b.next_sync_at)}</span>` : ""}
        ${b.archived_chapters > 0 ? `<span class="badge badge-amber">${b.archived_chapters} stub-protected</span>` : ""}
        ${b.detected_volumes && b.detected_volumes.length >= 2 ? `<span class="badge badge-site">${b.detected_volumes.length} books detected</span>` : ""}
        ${b.hold_epub_updates ? `<span class="badge badge-amber" title="Marked as Reading — new chapters are archived locally without overwriting the EPUB">📖 Reading (EPUB Held)</span>` : ""}
        ${b.ignored_chapters > 0 ? `<span class="badge badge-muted">${b.ignored_chapters} ignored</span>` : ""}
      </div>
      ${renderBookTags(b.tags, { maxVisible: 0, clickable: false })}
      ${b.description ? `<div class="detail-desc">${escapeHtml(b.description)}</div>` : ""}
      ${epubLine}
      ${errorLine}
      ${retryLine}
      <div class="detail-actions">
        <button class="btn btn-primary btn-sm" id="detailSyncBtn" ${b.status === "syncing" ? "disabled" : ""}>
          ${b.downloaded_chapters === 0 ? "↓ Download Chapters" : "↻ Check for Updates"}
        </button>
        <button class="btn btn-secondary btn-sm" id="detailRebuildBtn">
          ⚙ Rebuild EPUB
        </button>
        <button class="btn btn-secondary btn-sm" id="detailImportEpubBtn" title="Upload an old .epub to restore stubbed/missing chapters">
          📥 Import EPUB
        </button>
        ${b.has_epub ? `<a class="btn btn-secondary btn-sm" href="/api/books/${b.id}/epub">↓ Download EPUB</a>` : ""}
        ${b.has_error_log ? `<a class="btn btn-danger btn-sm" href="/api/books/${b.id}/error-log">↓ Download Error Log</a>` : ""}
        <label class="form-check" style="margin:0 8px;">
          <input type="checkbox" id="detailAutoSyncToggle" ${b.auto_sync ? "checked" : ""} />
          <span>Daily Auto-Sync</span>
        </label>
        <label class="form-check" style="margin:0 8px;" title="Hold EPUB updates while reading so BookOrbit progress doesn't drift">
          <input type="checkbox" id="detailReadingToggle" ${b.hold_epub_updates ? "checked" : ""} />
          <span>Reading (Hold EPUB)</span>
        </label>
        <label class="form-check" style="margin:0 8px;">
          <input type="checkbox" id="detailCompletedToggle" ${b.completed ? "checked" : ""} />
          <span>Completed</span>
        </label>
        <button class="btn btn-danger btn-sm" id="detailDeleteBtn" style="margin-left:auto;">
          Delete Book
        </button>
      </div>
    </div>
  `;

  // Update per-book override count badge
  const overrideCount = Object.keys(b.book_settings || {}).length;
  const ovBadge = document.getElementById("bookOverrideCountBadge");
  if (overrideCount > 0) {
    ovBadge.textContent = `${overrideCount} custom`;
    ovBadge.classList.remove("hidden");
  } else {
    ovBadge.classList.add("hidden");
  }

  // Stubbed intro banner on Chapters tab
  const stubBanner = document.getElementById("stubIntroBanner");
  if (stubBanner) {
    if (b.stub_intro_unignored_count > 0) {
      stubBanner.classList.remove("hidden");
      document.getElementById("stubIntroBannerText").textContent =
        `Detected ${b.stub_intro_unignored_count} stubbed intro/preview chapter(s) (${b.stub_intro_reason}).`;
    } else {
      stubBanner.classList.add("hidden");
    }
  }

  // Progress banner
  const banner = document.getElementById("detailProgressBanner");
  const pauseBtn = document.getElementById("detailPauseSyncBtn");
  if (b.progress) {
    banner.classList.remove("hidden");
    document.getElementById("detailProgressText").textContent = b.progress.message || "Syncing...";
    document.getElementById("detailProgressCount").textContent =
      b.progress.total > 0 ? `${b.progress.current} / ${b.progress.total}` : "";
    const pct =
      b.progress.total > 0 ? Math.round((b.progress.current / b.progress.total) * 100) : 25;
    document.getElementById("detailProgressFill").style.width = `${pct}%`;

    if (pauseBtn) {
      const isManual = b.progress.is_manual !== false;
      const isPaused = b.progress.phase === "paused";
      pauseBtn.classList.toggle("hidden", !isManual);
      pauseBtn.textContent = isPaused ? "▶ Resume" : "⏸ Pause";
      pauseBtn.classList.toggle("btn-primary", isPaused);
      pauseBtn.classList.toggle("btn-warning", !isPaused);
      pauseBtn.onclick = async () => {
        try {
          if (isPaused) {
            await api(`/api/books/${b.id}/resume`, { method: "POST" });
            showToast("Sync resumed!", "info");
          } else {
            await api(`/api/books/${b.id}/pause`, { method: "POST" });
            showToast("Pausing sync after current chapter...", "warning");
          }
          await refreshBookDetail({ isPoll: true });
        } catch (err) {
          showToast(err.message, "error");
        }
      };
    }
  } else {
    banner.classList.add("hidden");
  }

  // Bind detail buttons
  document.getElementById("detailSyncBtn").onclick = async () => {
    try {
      await api(`/api/books/${b.id}/sync`, { method: "POST" });
      showToast("Sync started!", "info");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailRebuildBtn").onclick = async () => {
    try {
      const res = await api(`/api/books/${b.id}/rebuild`, { method: "POST" });
      showToast(`EPUB rebuilt: ${res.epub_path}`, "success");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailImportEpubBtn").onclick = () => {
    openImportEpubModal(b);
  };

  document.getElementById("detailAutoSyncToggle").onchange = async (e) => {
    try {
      await api(`/api/books/${b.id}`, {
        method: "PATCH",
        body: JSON.stringify({ auto_sync: e.target.checked }),
      });
      showToast(e.target.checked ? "Daily auto-sync enabled." : "Daily auto-sync paused.", "info");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailReadingToggle").onchange = async (e) => {
    const isReading = e.target.checked;
    try {
      await api(`/api/books/${b.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          book_settings: { hold_epub_updates: isReading ? "true" : "false" },
        }),
      });
      showToast(
        isReading
          ? "Marked as Reading — EPUB updates held while daily syncs continue archiving chapters."
          : "Reading hold cleared — EPUB will update on next sync or Rebuild EPUB.",
        "info"
      );
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailCompletedToggle").onchange = async (e) => {
    try {
      await api(`/api/books/${b.id}`, {
        method: "PATCH",
        body: JSON.stringify({ completed: e.target.checked }),
      });
      showToast(e.target.checked ? "Book marked as Completed (auto-sync skipped)." : "Book marked as active.", "info");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailCancelSyncBtn").onclick = async () => {
    try {
      await api(`/api/books/${b.id}/cancel`, { method: "POST" });
      showToast("Cancellation requested — stopping after current chapter...", "warning");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("detailDeleteBtn").onclick = () => {
    document.getElementById("deleteBookMessage").textContent =
      `Remove "${b.title}" and all its stored chapter data from NovelSync?`;
    document.getElementById("deleteEpubCheckbox").checked = false;
    openModal("deleteBookModal");
  };
}

function renderChaptersTable() {
  const tbody = document.getElementById("chapterTableBody");
  if (state.chapters.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding:28px; color:var(--text-muted);">No chapters match this filter.</td></tr>`;
    updateBulkBar();
    return;
  }

  const stubIntroIds = new Set((state.activeBook && state.activeBook.stub_intro_chapter_ids) || []);

  tbody.innerHTML = state.chapters
    .map((ch) => {
      const checked = state.selectedChapters.has(ch.id) ? "checked" : "";
      const rowClass = ch.ignored ? "chapter-row-ignored" : "";

      const badges = [];
      if (ch.ignored) {
        badges.push(`<span class="badge badge-muted">Ignored</span>`);
      } else if (ch.downloaded) {
        badges.push(`<span class="badge badge-ok">In EPUB</span>`);
      } else {
        badges.push(`<span class="badge badge-site">Pending</span>`);
      }
      if (ch.removed_upstream) {
        badges.push(
          `<span class="badge badge-amber" title="Removed from upstream site (e.g. Amazon KU) — kept locally">Archived</span>`
        );
      }
      if (stubIntroIds.has(ch.id)) {
        badges.push(
          `<span class="badge badge-amber" title="${escapeHtml((state.activeBook && state.activeBook.stub_intro_reason) || "Detected stubbed intro/preview chapter")}">Stub Intro</span>`
        );
      }

      const volTag = ch.volume_title
        ? `<span class="badge badge-muted" style="margin-right:6px;">${escapeHtml(ch.volume_title)}</span>`
        : "";

      const toggleBtn = ch.ignored
        ? `<button class="btn btn-secondary btn-sm" data-toggle-ignore="${ch.id}" data-ignore-val="false">Restore</button>`
        : `<button class="btn btn-warning btn-sm" data-toggle-ignore="${ch.id}" data-ignore-val="true">Ignore</button>`;

      const previewBtn = ch.downloaded
        ? `<button class="btn btn-ghost btn-sm" data-preview-chapter="${ch.id}">Preview</button>`
        : "";

      const refetchBtn = !ch.removed_upstream
        ? `<button class="btn btn-ghost btn-sm" data-refetch-chapter="${ch.id}" title="Re-download this chapter from source">↻</button>`
        : "";

      const pub = formatPublishedDate(ch.published_at);

      return `
        <tr class="${rowClass}">
          <td><input type="checkbox" class="ch-checkbox" data-ch-id="${ch.id}" ${checked} /></td>
          <td class="col-num">${ch.chapter_order}</td>
          <td>${volTag}${escapeHtml(ch.title)}</td>
          <td class="col-published" title="${escapeHtml(pub.title)}">${escapeHtml(pub.label)}</td>
          <td><div class="badge-row" style="margin:0;">${badges.join("")}</div></td>
          <td class="col-words">${ch.downloaded ? formatNumber(ch.word_count) : "—"}</td>
          <td class="col-actions">${previewBtn} ${refetchBtn} ${toggleBtn}</td>
        </tr>
      `;
    })
    .join("");

  updateBulkBar();
}

function updateBulkBar() {
  const count = state.selectedChapters.size;
  const bar = document.getElementById("bulkBar");
  bar.classList.toggle("hidden", count === 0);
  document.getElementById("bulkSelectedCount").textContent = `${count} chapter(s) selected`;

  const allBox = document.getElementById("selectAllChapters");
  allBox.checked =
    state.chapters.length > 0 && state.chapters.every((c) => state.selectedChapters.has(c.id));
}

// --- Logs ---

async function loadLogs() {
  try {
    const [logs, errorFiles] = await Promise.all([
      api("/api/logs?limit=150"),
      api("/api/error-logs"),
    ]);

    const filesCard = document.getElementById("errorLogFilesCard");
    const filesList = document.getElementById("errorLogFilesList");
    if (errorFiles && errorFiles.length > 0) {
      filesCard.classList.remove("hidden");
      filesList.innerHTML = errorFiles
        .map(
          (f) => `
            <div class="log-item" style="justify-content:space-between; align-items:center;">
              <div>
                <strong>${escapeHtml(f.filename)}</strong>
                <span class="help-text" style="display:inline; margin-left:8px;">(${Math.max(1, Math.round(f.size_bytes / 1024))} KB)</span>
              </div>
              <a class="btn btn-danger btn-sm" href="/api/error-logs/${encodeURIComponent(f.filename)}">↓ Download Log</a>
            </div>
          `
        )
        .join("");
    } else {
      filesCard.classList.add("hidden");
    }

    const container = document.getElementById("logsList");
    if (logs.length === 0) {
      container.innerHTML = `<div class="help-text">No activity logged yet.</div>`;
      return;
    }
    container.innerHTML = logs
      .map((l) => {
        const badgeClass =
          l.level === "error"
            ? "badge-error"
            : l.level === "warning"
            ? "badge-amber"
            : "badge-site";
        return `
          <div class="log-item">
            <span class="log-time">${formatDate(l.created_at)}</span>
            <span class="badge ${badgeClass}">${escapeHtml(l.level)}</span>
            <span>${escapeHtml(l.message)}</span>
          </div>
        `;
      })
      .join("");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function populateChapterRangeSelects(book, preserveStartVal = null, preserveEndVal = null) {
  const ov = (book && book.book_settings) || {};
  const chapterList =
    state.allBookChapters && state.allBookChapters.length > 0
      ? state.allBookChapters
      : state.chapters || [];
  const startSel = document.getElementById("bs_chapter_range_start");
  const endSel = document.getElementById("bs_chapter_range_end");
  if (!startSel || !endSel) return;

  const startVal = preserveStartVal !== null ? preserveStartVal : (ov.chapter_range_start || "");
  const endVal = preserveEndVal !== null ? preserveEndVal : (ov.chapter_range_end || "");

  const buildChapterOptions = (defaultLabel, selectedVal) => {
    const opts = [`<option value="">${escapeHtml(defaultLabel)}</option>`];
    let matchedSelected = !selectedVal;
    for (const ch of chapterList) {
      const orderStr = String(ch.chapter_order);
      if (orderStr === String(selectedVal || "")) matchedSelected = true;
      const rawTitle = ch.title || `Chapter ${ch.chapter_order}`;
      const shortTitle = rawTitle.length > 72 ? rawTitle.slice(0, 69) + "..." : rawTitle;
      const suffix = ch.ignored ? " [ignored]" : "";
      opts.push(
        `<option value="${escapeHtml(orderStr)}">#${ch.chapter_order} — ${escapeHtml(shortTitle)}${suffix}</option>`
      );
    }
    if (selectedVal && !matchedSelected) {
      opts.push(`<option value="${escapeHtml(selectedVal)}">Chapter #${escapeHtml(selectedVal)}</option>`);
    }
    return opts.join("");
  };

  startSel.innerHTML = buildChapterOptions("First chapter (all)", startVal);
  endSel.innerHTML = buildChapterOptions("Latest chapter", endVal);
  startSel.value = startVal;
  endSel.value = endVal;
  updateChapterRangeSummary();
}

function updateChapterRangeSummary() {
  const summaryEl = document.getElementById("bs_chapter_range_summary");
  if (!summaryEl) return;
  const chapterList =
    state.allBookChapters && state.allBookChapters.length > 0
      ? state.allBookChapters
      : state.chapters || [];
  const total = chapterList.length;
  if (total === 0) {
    summaryEl.textContent = "Skip early volumes you already bought on Kindle or limit which chapters are downloaded & included in EPUBs.";
    return;
  }
  const startVal = document.getElementById("bs_chapter_range_start").value;
  const endVal = document.getElementById("bs_chapter_range_end").value;
  const startNum = startVal ? Number(startVal) : null;
  const endNum = endVal ? Number(endVal) : null;
  const inRange = chapterList.filter((ch) => {
    if (startNum !== null && ch.chapter_order < startNum) return false;
    if (endNum !== null && ch.chapter_order > endNum) return false;
    return true;
  }).length;
  summaryEl.textContent = `${inRange} of ${total} chapters in selected range. Skip early volumes you already bought on Kindle or limit which chapters are downloaded & included in EPUBs.`;
}

function populateBookSettingsForm(book) {
  const ov = book.book_settings || {};
  const eff = book.effective_settings || {};

  document.getElementById("bs_title").value = book.title || "";
  document.getElementById("bs_author").value = book.author || "";
  document.getElementById("bs_tags").value = book.tags || "";
  document.getElementById("bs_description").value = book.description || "";
  document.getElementById("bs_cover_url").value = book.cover_url || "";
  document.getElementById("bs_metadata_locked").checked = Boolean(book.metadata_locked);
  document.getElementById("bs_sync_time").value = book.sync_time || "";
  document.getElementById("bs_completed").checked = Boolean(book.completed);
  document.getElementById("bs_custom_filename").value = ov.custom_filename || "";
  document.getElementById("bs_output_layout").value = ov.output_layout || "";
  document.getElementById("bs_epub_language").value = ov.epub_language || "";
  document.getElementById("bs_request_delay_ms").value = ov.request_delay_ms || "";

  // Populate Start / Finish chapter dropdowns with the full chapter list
  populateChapterRangeSelects(book);

  const splitNInput = document.getElementById("bs_split_every_n_chapters");
  splitNInput.value = ov.split_every_n_chapters || "";
  const globalSplitN = Number(state.globalSettings.split_every_n_chapters || eff.split_every_n_chapters || 0);
  splitNInput.placeholder =
    globalSplitN > 0
      ? `Inherit Global (${globalSplitN} chapters per volume)`
      : "Inherit Global (off — enter e.g. 40 or 50)";
  document.getElementById("bs_custom_css").value = ov.custom_css || "";
  document.getElementById("bs_site_spam_terms").value = ov.site_spam_terms || "";
  document.getElementById("bs_custom_remove_selectors").value = ov.custom_remove_selectors || "";
  document.getElementById("bs_custom_regex_removals").value = ov.custom_regex_removals || "";
  document.getElementById("bs_auto_ignore_patterns").value = ov.auto_ignore_patterns || "";

  // Tri-state boolean selects: show what Global is currently set to
  document.querySelectorAll("#bookSettingsForm select[data-tri-key]").forEach((sel) => {
    const key = sel.dataset.triKey;
    const globalVal = state.globalSettings[key] ?? eff[key] ?? "false";
    const globalLabel = String(globalVal).toLowerCase() === "true" ? "On" : "Off";
    if (sel.options[0]) {
      sel.options[0].textContent = `Inherit Global (${globalLabel})`;
    }
    sel.value = key in ov ? ov[key] : "";
  });

  // Live detection summaries for Books/Volumes and Stubbed Intro Chapters
  const volInfoEl = document.getElementById("bs_detected_volumes_info");
  if (volInfoEl) {
    const vols = book.detected_volumes || [];
    if (vols.length >= 2) {
      volInfoEl.textContent =
        `Detected ${vols.length} books: ` +
        vols.map((v) => `${v.title} (${v.count} ch)`).join(" · ");
    } else {
      volInfoEl.textContent =
        "No separate books/volumes detected yet (checks RoyalRoad's built-in Books & chapter title numbering).";
    }
  }

  const stubInfoEl = document.getElementById("bs_stub_intro_info");
  if (stubInfoEl) {
    if (book.stub_intro_count > 0) {
      stubInfoEl.textContent =
        `Detected ${book.stub_intro_count} stubbed intro chapter(s) (${book.stub_intro_reason}).`;
    } else {
      stubInfoEl.textContent =
        "No stubbed intro/preview chapters detected for this book.";
    }
  }
}

function collectBookSettingsPayload() {
  const bookSettings = {};
  const setOrInherit = (key, rawVal) => {
    const val = (rawVal || "").trim();
    bookSettings[key] = val === "" ? null : val;
  };

  setOrInherit("custom_filename", document.getElementById("bs_custom_filename").value);
  setOrInherit("output_layout", document.getElementById("bs_output_layout").value);
  setOrInherit("epub_language", document.getElementById("bs_epub_language").value);
  setOrInherit("request_delay_ms", document.getElementById("bs_request_delay_ms").value);
  setOrInherit("chapter_range_start", document.getElementById("bs_chapter_range_start").value);
  setOrInherit("chapter_range_end", document.getElementById("bs_chapter_range_end").value);
  setOrInherit("split_every_n_chapters", document.getElementById("bs_split_every_n_chapters").value);
  setOrInherit("custom_css", document.getElementById("bs_custom_css").value);
  setOrInherit("site_spam_terms", document.getElementById("bs_site_spam_terms").value);
  setOrInherit("custom_remove_selectors", document.getElementById("bs_custom_remove_selectors").value);
  setOrInherit("custom_regex_removals", document.getElementById("bs_custom_regex_removals").value);
  setOrInherit("auto_ignore_patterns", document.getElementById("bs_auto_ignore_patterns").value);

  document.querySelectorAll("#bookSettingsForm select[data-tri-key]").forEach((sel) => {
    setOrInherit(sel.dataset.triKey, sel.value);
  });

  return {
    title: document.getElementById("bs_title").value.trim(),
    author: document.getElementById("bs_author").value.trim(),
    tags: document.getElementById("bs_tags").value.trim(),
    description: document.getElementById("bs_description").value,
    cover_url: document.getElementById("bs_cover_url").value.trim(),
    metadata_locked: document.getElementById("bs_metadata_locked").checked,
    sync_time: document.getElementById("bs_sync_time").value.trim(),
    completed: document.getElementById("bs_completed").checked,
    book_settings: bookSettings,
  };
}

function renderChapterPreviewBody() {
  const ch = state.previewChapter;
  if (!ch) return;
  const bodyEl = document.getElementById("previewModalBody");
  const isRaw = state.previewMode === "raw";
  document.getElementById("previewModeCleaned").classList.toggle("active", !isRaw);
  document.getElementById("previewModeRaw").classList.toggle("active", isRaw);
  if (isRaw) {
    const rawSource = ch.raw_html || ch.content_html || "(No raw HTML stored — re-fetch chapter to capture raw HTML)";
    bodyEl.innerHTML = `<pre class="preview-raw">${escapeHtml(rawSource)}</pre>`;
  } else {
    bodyEl.innerHTML = ch.content_html || "<p><em>No content.</em></p>";
  }
}

const AI_PARSER_PROMPT = `Build a NovelSync Custom Site Parser JSON for the novel website below so I can import it directly into NovelSync's Settings UI.

Target website URL (or pasted HTML):
[PASTE NOVEL BOOK PAGE URL AND/OR CHAPTER PAGE URL HERE]

Return ONLY a single valid JSON object matching this exact schema (no extra commentary needed):

{
  "name": "Site Display Name",
  "domains": ["example.com"],
  "description": "Short description of what this parser handles",
  "title_selector": "CSS selector for the book title on the book/TOC page",
  "author_selector": "CSS selector for the author name on the book/TOC page",
  "description_selector": "CSS selector for the book synopsis/description",
  "tags_selector": "CSS selector for genre/tag elements (matches multiple)",
  "cover_selector": "CSS selector for the cover <img> or its wrapper",
  "chapter_link_selector": "REQUIRED: CSS selector matching all chapter <a> links on the TOC page",
  "chapter_title_selector": "Optional sub-selector inside each chapter <a> for its title (leave empty to use link text)",
  "reverse_chapters": false,
  "toc_next_page_selector": "Optional CSS selector for the 'Next Page' <a> link if TOC is paginated",
  "content_selector": "REQUIRED: CSS selector for the chapter body container on a chapter page",
  "chapter_page_title_selector": "Optional CSS selector for chapter title on chapter page",
  "remove_selectors": [".ads", ".chapter-nav", ".comments"],
  "author_note_selectors": [".author-note", ".author-notes"],
  "watermark_terms": ["example.com", "examplesite"]
}

Rules:
- Required fields: "name", "domains" (lowercase hostnames without https:// or www.), "chapter_link_selector", and "content_selector".
- Use standard CSS selectors supported by BeautifulSoup / soupsieve (no jQuery-only selectors like :contains()).
- Set "reverse_chapters": true if the site lists newest chapters first.
- Put any site-injected watermark strings/domains into "watermark_terms" (NovelSync automatically detects obfuscated spellings, homoglyphs, and zero-width characters).
- If the site is in https://github.com/dteviot/WebToEpub/tree/ExperimentalTabMode/plugin/js/parsers, you can reference its parser selectors.`;

// --- Settings ---

async function loadCustomParsers() {
  try {
    const parsers = await api("/api/custom-parsers");
    const container = document.getElementById("customParsersList");
    if (!parsers || parsers.length === 0) {
      container.innerHTML = `<div class="help-text">No custom parsers imported yet. Built-in parsers already cover RoyalRoad, ScribbleHub, NovelCool, AO3, SpaceBattles, NovelFull/NovelBin (40+ mirrors), Madara, Ranobes, LightNovelPub, and a smart fallback.</div>`;
      return;
    }
    container.innerHTML = parsers
      .map(
        (p) => `
          <div class="site-item">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:4px;">
              <div>
                <strong>${escapeHtml(p.name)}</strong>
                <span class="badge badge-ok" style="margin-left:6px;">Custom</span>
              </div>
              <div style="display:flex; gap:6px;">
                <button type="button" class="btn btn-secondary btn-sm" data-edit-parser="${p.id}">Edit JSON</button>
                <button type="button" class="btn btn-danger btn-sm" data-delete-parser="${p.id}">Delete</button>
              </div>
            </div>
            <div class="help-text">${escapeHtml(p.domains)}</div>
          </div>
        `
      )
      .join("");
    container._parsersById = Object.fromEntries(parsers.map((p) => [p.id, p]));
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadSettings() {
  try {
    const promptBox = document.getElementById("aiPromptBox");
    if (promptBox && !promptBox.value) {
      promptBox.value = AI_PARSER_PROMPT;
    }
    loadCustomParsers();
    const data = await api("/api/settings");
    const s = data.settings;
    state.globalSettings = s;
    document.getElementById("set_output_dir").value = s.output_dir || "";
    document.getElementById("set_output_layout").value = s.output_layout || "flat";
    document.getElementById("set_auto_rebuild_on_ignore").checked =
      s.auto_rebuild_on_ignore === "true";
    document.getElementById("set_download_on_add").checked = s.download_on_add === "true";
    document.getElementById("set_split_by_book").checked = s.split_by_book === "true";
    document.getElementById("set_split_every_n_chapters").value = s.split_every_n_chapters || "0";
    document.getElementById("set_ignore_stub_intro_chapters").checked =
      s.ignore_stub_intro_chapters === "true";
    document.getElementById("set_hold_epub_updates").checked = s.hold_epub_updates === "true";
    document.getElementById("set_epub_language").value = s.epub_language || "en";
    document.getElementById("set_include_info_page").checked = s.include_info_page !== "false";
    document.getElementById("set_include_cover").checked = s.include_cover !== "false";
    document.getElementById("set_sync_enabled").checked = s.sync_enabled === "true";
    document.getElementById("set_sync_time").value = s.sync_time || "04:00";
    document.getElementById("set_request_delay_ms").value = s.request_delay_ms || "1200";
    document.getElementById("set_retry_on_error").checked = s.retry_on_error !== "false";
    document.getElementById("set_retry_delay_minutes").value = s.retry_delay_minutes || "5";
    document.getElementById("set_retry_max_attempts").value = s.retry_max_attempts || "3";
    document.getElementById("set_remove_author_notes").checked =
      s.remove_author_notes === "true";
    document.getElementById("set_remove_watermarks").checked = s.remove_watermarks === "true";
    document.getElementById("set_remove_site_spam").checked = s.remove_site_spam !== "false";
    document.getElementById("set_remove_hyperlinks").checked = s.remove_hyperlinks === "true";
    document.getElementById("set_remove_empty_paragraphs").checked =
      s.remove_empty_paragraphs !== "false";
    document.getElementById("set_remove_duplicate_chapter_title").checked =
      s.remove_duplicate_chapter_title !== "false";
    document.getElementById("set_skip_images").checked = s.skip_images === "true";
    document.getElementById("set_site_spam_terms").value = s.site_spam_terms || "";
    document.getElementById("set_custom_remove_selectors").value = s.custom_remove_selectors || "";
    document.getElementById("set_custom_regex_removals").value = s.custom_regex_removals || "";
    document.getElementById("set_custom_css").value = s.custom_css || "";
    document.getElementById("set_auto_ignore_enabled").checked = s.auto_ignore_enabled === "true";
    document.getElementById("set_auto_ignore_patterns").value = s.auto_ignore_patterns || "";
    document.getElementById("set_notify_enabled").checked = s.notify_enabled === "true";
    document.getElementById("set_notify_type").value = s.notify_type || "discord";
    document.getElementById("set_notify_url").value = s.notify_url || "";
    document.getElementById("set_notify_token").value = s.notify_token || "";
    document.getElementById("set_notify_user_key").value = s.notify_user_key || "";
    document.getElementById("set_notify_on_new_chapters").checked = s.notify_on_new_chapters !== "false";
    document.getElementById("set_notify_on_stubbed").checked = s.notify_on_stubbed !== "false";
    document.getElementById("set_notify_on_error").checked = s.notify_on_error !== "false";
    document.getElementById("set_flaresolverr_url").value = s.flaresolverr_url || "";
    document.getElementById("set_user_agent").value = s.user_agent || "";
    document.getElementById("settingsNextSync").textContent = data.next_sync_at
      ? formatDate(data.next_sync_at)
      : "Disabled";
  } catch (err) {
    showToast(err.message, "error");
  }
}

// --- Polling for active syncs ---

function ensurePolling(isActive) {
  if (isActive && !state.pollTimer) {
    state.pollTimer = setInterval(() => {
      if (state.view === "library") loadLibrary();
      else if (state.view === "detail" && state.activeBookId) refreshBookDetail({ isPoll: true });
    }, 2000);
  } else if (!isActive && state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function renderCleanLibraryList() {
  const listEl = document.getElementById("cleanLibraryList");
  const toolbarEl = document.getElementById("cleanLibraryToolbar");
  const infoEl = document.getElementById("cleanLibrarySelectionInfo");
  const confirmBtn = document.getElementById("confirmCleanLibraryBtn");

  if (!state.cleanItems || state.cleanItems.length === 0) {
    toolbarEl.classList.add("hidden");
    listEl.innerHTML = `<div class="help-text" style="padding:20px 6px; text-align:center;">Your output library is already clean — no old EPUBs, superseded splits, or empty folders were found.</div>`;
    confirmBtn.disabled = true;
    confirmBtn.textContent = "Clean Selected";
    return;
  }

  toolbarEl.classList.remove("hidden");
  const categoryBadge = (cat) => {
    if (cat === "old_layout_epub") return `<span class="badge badge-amber">Old Layout</span>`;
    if (cat === "superseded_split") return `<span class="badge badge-amber">Superseded Split</span>`;
    if (cat === "empty_dir") return `<span class="badge badge-muted">Empty Folder</span>`;
    return `<span class="badge badge-site">Unlinked EPUB</span>`;
  };

  listEl.innerHTML = state.cleanItems
    .map((item, idx) => {
      const checked = state.cleanSelected.has(item.path) ? "checked" : "";
      const sizeText = item.kind === "file" ? formatBytes(item.size_bytes) : "Folder";
      return `
        <label style="display:flex; align-items:flex-start; gap:10px; padding:10px 12px; border:1px solid var(--border); border-radius:8px; background:var(--bg-elevated); cursor:pointer;">
          <input type="checkbox" class="clean-item-cb" data-clean-idx="${idx}" ${checked} style="margin-top:3px;" />
          <div style="flex:1; min-width:0;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
              <code style="word-break:break-all; font-size:0.86rem;">${escapeHtml(item.path)}</code>
              ${categoryBadge(item.category)}
              <span class="help-text" style="margin:0;">${escapeHtml(sizeText)}</span>
            </div>
            <div class="help-text" style="margin:0;">${escapeHtml(item.reason)}</div>
          </div>
        </label>
      `;
    })
    .join("");

  const selectedItems = state.cleanItems.filter((it) => state.cleanSelected.has(it.path));
  const selectedBytes = selectedItems.reduce((sum, it) => sum + (it.size_bytes || 0), 0);
  infoEl.textContent = `${selectedItems.length} of ${state.cleanItems.length} selected (${formatBytes(selectedBytes)} to free)`;
  confirmBtn.disabled = selectedItems.length === 0;
  confirmBtn.textContent =
    selectedItems.length > 0
      ? `Delete Selected (${selectedItems.length})`
      : "Clean Selected";
}

async function openCleanLibraryModal() {
  document.getElementById("cleanLibrarySubtitle").textContent = "Scanning output folder...";
  document.getElementById("cleanLibraryList").innerHTML = `<div class="help-text" style="padding:18px 6px;">Scanning output directory...</div>`;
  document.getElementById("cleanLibraryToolbar").classList.add("hidden");
  document.getElementById("confirmCleanLibraryBtn").disabled = true;
  openModal("cleanLibraryModal");

  try {
    const data = await api("/api/library/clean-preview");
    state.cleanItems = data.items || [];
    state.cleanSelected = new Set(
      state.cleanItems.filter((it) => it.recommended).map((it) => it.path)
    );
    document.getElementById("cleanLibrarySubtitle").textContent =
      state.cleanItems.length > 0
        ? `Found ${state.cleanItems.length} item(s) in ${data.output_dir}. Review each item and explanation before confirming.`
        : `Scanned ${data.output_dir}`;
    renderCleanLibraryList();
  } catch (err) {
    document.getElementById("cleanLibraryList").innerHTML = `<div class="form-error">${escapeHtml(err.message)}</div>`;
  }
}

// --- Modals ---

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}

function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

// --- Event Listeners ---

document.addEventListener("DOMContentLoaded", () => {
  const addBookError = document.getElementById("addBookError");

  document.getElementById("brandHome").onclick = () => switchView("library");

  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.onclick = () => switchView(tab.dataset.view);
  });

  document.querySelectorAll("[data-close-modal]").forEach((el) => {
    el.onclick = () => closeModal(el.dataset.closeModal);
  });

  document.getElementById("openAddBookBtn").onclick = () => {
    addBookError.textContent = "";
    document.getElementById("bookUrlInput").value = "";
    document.getElementById("bookDownloadNowInput").checked =
      state.globalSettings.download_on_add === "true";
    openModal("addBookModal");
    setTimeout(() => document.getElementById("bookUrlInput").focus(), 50);
  };

  document.getElementById("emptyAddBookBtn").onclick = () =>
    document.getElementById("openAddBookBtn").click();

  document.getElementById("trySampleBtn").onclick = () => {
    addBookError.textContent = "";
    document.getElementById("bookUrlInput").value =
      "https://www.royalroad.com/fiction/63759/super-supportive";
    document.getElementById("bookDownloadNowInput").checked =
      state.globalSettings.download_on_add === "true";
    openModal("addBookModal");
  };

  document.getElementById("fillSampleUrlBtn").onclick = () => {
    document.getElementById("bookUrlInput").value =
      "https://www.royalroad.com/fiction/63759/super-supportive";
  };

  document.getElementById("syncAllBtn").onclick = async () => {
    try {
      await api("/api/sync-all", { method: "POST" });
      showToast("Checking all active books for updates...", "info");
      setTimeout(() => {
        if (state.view === "library") loadLibrary();
      }, 400);
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("pauseAllBtn").onclick = async () => {
    try {
      const anyPaused =
        state.manualSyncPaused ||
        state.books.some((b) => b.progress && b.progress.phase === "paused");
      if (anyPaused) {
        await api("/api/sync-all/resume", { method: "POST" });
        state.manualSyncPaused = false;
        showToast("Manual syncs resumed!", "info");
      } else {
        await api("/api/sync-all/pause", { method: "POST" });
        state.manualSyncPaused = true;
        showToast("Pausing manual syncs after current chapter...", "warning");
      }
      if (state.view === "library") loadLibrary();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("cancelAllBtn").onclick = async () => {
    try {
      await api("/api/sync-all/cancel", { method: "POST" });
      showToast("Cancellation requested for all active syncs.", "warning");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  // Library search, filter & sort
  document.getElementById("librarySearchInput").oninput = (e) => {
    state.librarySearch = e.target.value;
    renderLibrary();
  };
  document.getElementById("libraryFilterSelect").onchange = (e) => {
    state.libraryFilter = e.target.value;
    renderLibrary();
  };
  document.getElementById("librarySortSelect").onchange = (e) => {
    state.librarySort = e.target.value;
    renderLibrary();
  };

  // Clean Library Modal
  document.getElementById("cleanLibraryBtn").onclick = openCleanLibraryModal;

  document.getElementById("cleanLibraryList").onchange = (e) => {
    const cb = e.target.closest(".clean-item-cb");
    if (!cb) return;
    const item = state.cleanItems[Number(cb.dataset.cleanIdx)];
    if (!item) return;
    if (cb.checked) state.cleanSelected.add(item.path);
    else state.cleanSelected.delete(item.path);
    renderCleanLibraryList();
  };

  document.getElementById("cleanSelectRecommendedBtn").onclick = () => {
    state.cleanSelected = new Set(
      state.cleanItems.filter((it) => it.recommended).map((it) => it.path)
    );
    renderCleanLibraryList();
  };

  document.getElementById("cleanSelectAllBtn").onclick = () => {
    state.cleanSelected = new Set(state.cleanItems.map((it) => it.path));
    renderCleanLibraryList();
  };

  document.getElementById("cleanClearBtn").onclick = () => {
    state.cleanSelected.clear();
    renderCleanLibraryList();
  };

  document.getElementById("confirmCleanLibraryBtn").onclick = async () => {
    const paths = Array.from(state.cleanSelected);
    if (paths.length === 0) return;
    const btn = document.getElementById("confirmCleanLibraryBtn");
    btn.disabled = true;
    btn.textContent = "Cleaning...";
    try {
      const res = await api("/api/library/clean", {
        method: "POST",
        body: JSON.stringify({ paths }),
      });
      closeModal("cleanLibraryModal");
      showToast(
        `Cleaned library: removed ${res.deleted_files} file(s) and ${res.deleted_dirs} folder(s) (${formatBytes(res.freed_bytes)} freed).`,
        "success"
      );
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
      renderCleanLibraryList();
    }
  };

  // Add Book Form
  document.getElementById("addBookForm").onsubmit = async (e) => {
    e.preventDefault();
    addBookError.textContent = "";
    const btn = document.getElementById("submitAddBookBtn");
    btn.disabled = true;
    btn.textContent = "Fetching book...";
    try {
      const downloadNow = document.getElementById("bookDownloadNowInput").checked;
      const book = await api("/api/books", {
        method: "POST",
        body: JSON.stringify({
          url: document.getElementById("bookUrlInput").value.trim(),
          auto_sync: document.getElementById("bookAutoSyncInput").checked,
          download_now: downloadNow,
        }),
      });
      closeModal("addBookModal");
      showToast(
        downloadNow
          ? `Added "${book.title}" and started downloading!`
          : `Added "${book.title}" — review Book Settings or Chapters, then click Download Chapters.`,
        "success"
      );
      openBookDetail(book.id, downloadNow ? "chapters" : "book-settings");
    } catch (err) {
      addBookError.textContent = err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = "Add Book";
    }
  };

  // Book grid delegation
  document.getElementById("bookGrid").onclick = async (e) => {
    const tagEl = e.target.closest("[data-filter-tag]");
    if (tagEl) {
      const tag = tagEl.dataset.filterTag || "";
      const searchInput = document.getElementById("librarySearchInput");
      state.librarySearch = state.librarySearch.toLowerCase() === tag.toLowerCase() ? "" : tag;
      if (searchInput) searchInput.value = state.librarySearch;
      renderLibrary();
      return;
    }
    const readingEl = e.target.closest("[data-toggle-reading]");
    if (readingEl) {
      const id = Number(readingEl.dataset.toggleReading);
      const nextVal = readingEl.dataset.readingNext === "true";
      try {
        await api(`/api/books/${id}`, {
          method: "PATCH",
          body: JSON.stringify({
            book_settings: { hold_epub_updates: nextVal ? "true" : "false" },
          }),
        });
        showToast(
          nextVal
            ? "Marked as Reading — EPUB updates held while daily syncs keep archiving chapters."
            : "Reading hold cleared — EPUB will update on next sync or Rebuild EPUB.",
          "info"
        );
        await loadLibrary();
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }
    const openEl = e.target.closest("[data-open-book]");
    if (openEl) {
      openBookDetail(Number(openEl.dataset.openBook));
      return;
    }
    const pauseEl = e.target.closest("[data-pause-book]");
    if (pauseEl) {
      const id = Number(pauseEl.dataset.pauseBook);
      try {
        await api(`/api/books/${id}/pause`, { method: "POST" });
        showToast("Pausing sync after current chapter...", "warning");
        setTimeout(loadLibrary, 300);
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }
    const resumeEl = e.target.closest("[data-resume-book]");
    if (resumeEl) {
      const id = Number(resumeEl.dataset.resumeBook);
      try {
        await api(`/api/books/${id}/resume`, { method: "POST" });
        showToast("Sync resumed!", "info");
        setTimeout(loadLibrary, 300);
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }
    const cancelEl = e.target.closest("[data-cancel-book]");
    if (cancelEl) {
      const id = Number(cancelEl.dataset.cancelBook);
      try {
        await api(`/api/books/${id}/cancel`, { method: "POST" });
        showToast("Sync cancellation requested...", "warning");
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }
    const syncEl = e.target.closest("[data-sync-book]");
    if (syncEl) {
      const id = Number(syncEl.dataset.syncBook);
      try {
        await api(`/api/books/${id}/sync`, { method: "POST" });
        showToast("Sync started!", "info");
        setTimeout(loadLibrary, 300);
      } catch (err) {
        showToast(err.message, "error");
      }
    }
  };

  // Detail navigation, sub-tabs & chapter filters
  document.getElementById("backToLibraryBtn").onclick = () => switchView("library");

  document.querySelectorAll("#detailSubTabs .detail-tab").forEach((btn) => {
    btn.onclick = () => switchDetailTab(btn.dataset.detailTab);
  });

  // Per-Book Settings Form
  document.getElementById("bookSettingsForm").onsubmit = async (e) => {
    e.preventDefault();
    if (!state.activeBookId) return;
    try {
      await api(`/api/books/${state.activeBookId}`, {
        method: "PATCH",
        body: JSON.stringify(collectBookSettingsPayload()),
      });
      showToast("Book settings saved!", "success");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("saveAndRecleanBtn").onclick = async () => {
    if (!state.activeBookId) return;
    try {
      await api(`/api/books/${state.activeBookId}`, {
        method: "PATCH",
        body: JSON.stringify(collectBookSettingsPayload()),
      });
      const res = await api(`/api/books/${state.activeBookId}/rebuild?reclean=true`, {
        method: "POST",
      });
      showToast(`Saved, re-cleaned chapters & rebuilt EPUB: ${res.epub_path}`, "success");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("clearBookSyncTimeBtn").onclick = () => {
    document.getElementById("bs_sync_time").value = "";
  };

  document.getElementById("bs_chapter_range_start").onchange = updateChapterRangeSummary;
  document.getElementById("bs_chapter_range_end").onchange = updateChapterRangeSummary;

  document.getElementById("bs_cover_file").onchange = async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file || !state.activeBookId) return;
    const formData = new FormData();
    formData.append("file", file);
    try {
      const res = await fetch(`/api/books/${state.activeBookId}/cover`, {
        method: "POST",
        body: formData,
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error((data && data.detail) || "Cover upload failed");
      showToast("Custom cover uploaded! Rebuild EPUB to embed it.", "success");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      e.target.value = "";
    }
  };

  document.getElementById("resetBookOverridesBtn").onclick = async () => {
    if (!state.activeBookId || !state.activeBook) return;
    const clearAll = {};
    Object.keys(state.activeBook.book_settings || {}).forEach((k) => {
      clearAll[k] = null;
    });
    try {
      await api(`/api/books/${state.activeBookId}`, {
        method: "PATCH",
        body: JSON.stringify({ book_settings: clearAll }),
      });
      showToast("Per-book overrides reset to Global defaults.", "info");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.querySelectorAll("#chapterFilterPills .pill").forEach((pill) => {
    pill.onclick = () => {
      state.chapterFilter = pill.dataset.filter;
      state.selectedChapters.clear();
      document.querySelectorAll("#chapterFilterPills .pill").forEach((p) => {
        p.classList.toggle("active", p === pill);
      });
      refreshBookDetail();
    };
  });

  let searchDebounce = null;
  document.getElementById("chapterSearchInput").oninput = (e) => {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      state.chapterSearch = e.target.value;
      refreshBookDetail();
    }, 220);
  };

  document.getElementById("selectNonStoryBtn").onclick = () => {
    let matched = 0;
    state.chapters.forEach((ch) => {
      if (!ch.ignored && NON_STORY_PATTERNS.some((rx) => rx.test(ch.title))) {
        state.selectedChapters.add(ch.id);
        matched++;
      }
    });
    renderChaptersTable();
    if (matched > 0) {
      showToast(`Selected ${matched} likely non-story chapter(s). Review and click Ignore Selected.`, "info");
    } else {
      showToast("No obvious non-story chapter titles found in this view.", "info");
    }
  };

  document.getElementById("ignoreStubIntrosBannerBtn").onclick = async () => {
    if (!state.activeBookId) return;
    try {
      const res = await api(`/api/books/${state.activeBookId}/chapters/ignore-stub-intros`, {
        method: "POST",
      });
      if (res.ignored_count > 0) {
        showToast(
          `Ignored ${res.ignored_count} stubbed intro chapter(s)${res.epub_rebuilt ? " & rebuilt EPUB" : ""}.`,
          "success"
        );
        await refreshBookDetail();
      } else {
        showToast("All detected stubbed intro chapters are already ignored.", "info");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("applyAutoIgnoreBtn").onclick = async () => {
    if (!state.activeBookId) return;
    try {
      const res = await api(`/api/books/${state.activeBookId}/chapters/apply-auto-ignore`, {
        method: "POST",
      });
      if (res.ignored_count > 0) {
        showToast(
          `Auto-ignored ${res.ignored_count} chapter(s)${res.epub_rebuilt ? " & rebuilt EPUB" : ""}.`,
          "success"
        );
        await refreshBookDetail();
      } else {
        showToast("No non-ignored chapters matched your auto-ignore rules.", "info");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("selectAllChapters").onchange = (e) => {
    if (e.target.checked) {
      state.chapters.forEach((c) => state.selectedChapters.add(c.id));
    } else {
      state.selectedChapters.clear();
    }
    renderChaptersTable();
  };

  document.getElementById("chapterTableBody").onclick = async (e) => {
    const cb = e.target.closest(".ch-checkbox");
    if (cb) {
      const id = Number(cb.dataset.chId);
      if (cb.checked) state.selectedChapters.add(id);
      else state.selectedChapters.delete(id);
      updateBulkBar();
      return;
    }

    const ignoreBtn = e.target.closest("[data-toggle-ignore]");
    if (ignoreBtn) {
      const chId = Number(ignoreBtn.dataset.toggleIgnore);
      const ignored = ignoreBtn.dataset.ignoreVal === "true";
      try {
        const res = await api(`/api/books/${state.activeBookId}/chapters/${chId}`, {
          method: "PATCH",
          body: JSON.stringify({ ignored }),
        });
        showToast(
          ignored
            ? `Chapter ignored${res.epub_rebuilt ? " & EPUB rebuilt" : ""}.`
            : `Chapter restored${res.epub_rebuilt ? " & EPUB rebuilt" : ""}.`,
          "success"
        );
        await refreshBookDetail();
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }

    const refetchBtn = e.target.closest("[data-refetch-chapter]");
    if (refetchBtn) {
      const chId = Number(refetchBtn.dataset.refetchChapter);
      try {
        await api(`/api/books/${state.activeBookId}/chapters/refetch`, {
          method: "POST",
          body: JSON.stringify({ chapter_ids: [chId] }),
        });
        showToast("Re-fetching chapter from source...", "info");
        await refreshBookDetail();
      } catch (err) {
        showToast(err.message, "error");
      }
      return;
    }

    const previewBtn = e.target.closest("[data-preview-chapter]");
    if (previewBtn) {
      const chId = Number(previewBtn.dataset.previewChapter);
      try {
        const ch = await api(`/api/books/${state.activeBookId}/chapters/${chId}`);
        state.previewChapter = ch;
        state.previewMode = "cleaned";
        document.getElementById("previewModalTitle").textContent = ch.title;
        document.getElementById("previewModalMeta").textContent =
          `${formatNumber(ch.word_count)} words · Downloaded ${formatDate(ch.downloaded_at)}`;
        renderChapterPreviewBody();
        openModal("previewModal");
      } catch (err) {
        showToast(err.message, "error");
      }
    }
  };

  document.getElementById("previewModeCleaned").onclick = () => {
    state.previewMode = "cleaned";
    renderChapterPreviewBody();
  };
  document.getElementById("previewModeRaw").onclick = () => {
    state.previewMode = "raw";
    renderChapterPreviewBody();
  };

  async function runBulkIgnore(ignored) {
    const ids = Array.from(state.selectedChapters);
    if (ids.length === 0) return;
    try {
      const res = await api(`/api/books/${state.activeBookId}/chapters/bulk-ignore`, {
        method: "POST",
        body: JSON.stringify({ chapter_ids: ids, ignored }),
      });
      state.selectedChapters.clear();
      showToast(
        `${ignored ? "Ignored" : "Restored"} ${res.updated} chapter(s)${res.epub_rebuilt ? " & rebuilt EPUB" : ""}.`,
        "success"
      );
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  document.getElementById("bulkRefetchBtn").onclick = async () => {
    const ids = Array.from(state.selectedChapters);
    if (ids.length === 0) return;
    try {
      await api(`/api/books/${state.activeBookId}/chapters/refetch`, {
        method: "POST",
        body: JSON.stringify({ chapter_ids: ids }),
      });
      state.selectedChapters.clear();
      showToast(`Re-fetching ${ids.length} selected chapter(s)...`, "info");
      await refreshBookDetail();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  document.getElementById("bulkIgnoreBtn").onclick = () => runBulkIgnore(true);
  document.getElementById("bulkRestoreBtn").onclick = () => runBulkIgnore(false);
  document.getElementById("bulkClearBtn").onclick = () => {
    state.selectedChapters.clear();
    renderChaptersTable();
  };

  // Delete book confirm
  document.getElementById("confirmDeleteBookBtn").onclick = async () => {
    const deleteEpub = document.getElementById("deleteEpubCheckbox").checked;
    try {
      await api(`/api/books/${state.activeBookId}?delete_epub=${deleteEpub}`, {
        method: "DELETE",
      });
      closeModal("deleteBookModal");
      showToast("Book removed from library.", "info");
      state.activeBookId = null;
      switchView("library");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  // Logs refresh
  document.getElementById("refreshLogsBtn").onclick = loadLogs;

  // Custom Site Parser Importer events
  const customParserError = document.getElementById("customParserError");

  document.getElementById("copyAiPromptBtn").onclick = async () => {
    const box = document.getElementById("aiPromptBox");
    const text = box.value || AI_PARSER_PROMPT;
    try {
      await navigator.clipboard.writeText(text);
      showToast("Prompt & JSON schema copied! Paste it into Gemini or Claude with your novel URL.", "success");
    } catch {
      box.select();
      document.execCommand("copy");
      showToast("Prompt copied to clipboard!", "success");
    }
  };

  document.getElementById("importCustomParserBtn").onclick = async () => {
    customParserError.textContent = "";
    const raw = document.getElementById("customParserJsonInput").value.trim();
    if (!raw) {
      customParserError.textContent = "Paste a parser JSON object first.";
      return;
    }
    try {
      const saved = await api("/api/custom-parsers", {
        method: "POST",
        body: JSON.stringify({ config_json: raw }),
      });
      showToast(`Imported parser "${saved.name}" (${saved.domains})!`, "success");
      document.getElementById("customParserJsonInput").value = "";
      loadCustomParsers();
    } catch (err) {
      customParserError.textContent = err.message;
    }
  };

  document.getElementById("customParserFileInput").onchange = async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const text = await file.text();
    document.getElementById("customParserJsonInput").value = text;
    e.target.value = "";
    showToast(`Loaded ${file.name} — click Import Site Parser to save.`, "info");
  };

  document.getElementById("clearCustomParserBtn").onclick = () => {
    document.getElementById("customParserJsonInput").value = "";
    customParserError.textContent = "";
  };

  document.getElementById("customParsersList").onclick = async (e) => {
    const container = document.getElementById("customParsersList");
    const editBtn = e.target.closest("[data-edit-parser]");
    if (editBtn) {
      const p = container._parsersById && container._parsersById[Number(editBtn.dataset.editParser)];
      if (p) {
        document.getElementById("customParserJsonInput").value = p.config_json || JSON.stringify(p.config, null, 2);
        customParserError.textContent = "";
        showToast(`Loaded "${p.name}" into editor — edit and click Import Site Parser to update.`, "info");
      }
      return;
    }
    const delBtn = e.target.closest("[data-delete-parser]");
    if (delBtn) {
      const id = Number(delBtn.dataset.deleteParser);
      try {
        await api(`/api/custom-parsers/${id}`, { method: "DELETE" });
        showToast("Custom parser deleted.", "info");
        loadCustomParsers();
      } catch (err) {
        showToast(err.message, "error");
      }
    }
  };

  // Live Obfuscated Spam Cleaner Tester
  document.getElementById("runCleanerTestBtn").onclick = async () => {
    const sample = document.getElementById("cleanerTestInput").value;
    const outEl = document.getElementById("cleanerTestResult");
    if (!sample.trim()) {
      outEl.classList.add("hidden");
      return;
    }
    try {
      const res = await api("/api/tools/test-cleaner", {
        method: "POST",
        body: JSON.stringify({
          sample_text: sample,
          site_spam_terms: document.getElementById("set_site_spam_terms").value,
          custom_regex_removals: document.getElementById("set_custom_regex_removals").value,
        }),
      });
      outEl.classList.remove("hidden");
      outEl.innerHTML = res.cleaned_html
        ? `<strong>Cleaned output:</strong><div style="margin-top:6px;">${res.cleaned_html}</div>`
        : `<strong>Cleaned output:</strong> <em>(Entire watermark block removed!)</em>`;
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  // Test Notification button
  document.getElementById("testNotifyBtn").onclick = async () => {
    try {
      const res = await api("/api/settings/test-notification", {
        method: "POST",
        body: JSON.stringify({
          settings: {
            notify_type: document.getElementById("set_notify_type").value,
            notify_url: document.getElementById("set_notify_url").value.trim(),
            notify_token: document.getElementById("set_notify_token").value.trim(),
            notify_user_key: document.getElementById("set_notify_user_key").value.trim(),
          },
        }),
      });
      showToast(`Test notification sent! (${res.detail})`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  // Backup Import
  document.getElementById("importBackupFileInput").onchange = async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const res = await api("/api/backup/import", {
        method: "POST",
        body: JSON.stringify({
          payload: parsed,
          import_books: document.getElementById("importBackupBooks").checked,
          import_parsers: document.getElementById("importBackupParsers").checked,
          import_settings: document.getElementById("importBackupSettings").checked,
        }),
      });
      showToast(
        `Imported ${res.books_imported} book(s) (${res.books_skipped} skipped), ${res.parsers_imported} custom parser(s).`,
        "success"
      );
      loadSettings();
    } catch (err) {
      showToast(`Import failed: ${err.message}`, "error");
    } finally {
      e.target.value = "";
    }
  };

  // Settings form
  document.getElementById("settingsForm").onsubmit = async (e) => {
    e.preventDefault();
    const payload = {
      output_dir: document.getElementById("set_output_dir").value.trim(),
      output_layout: document.getElementById("set_output_layout").value,
      auto_rebuild_on_ignore: String(
        document.getElementById("set_auto_rebuild_on_ignore").checked
      ),
      download_on_add: String(document.getElementById("set_download_on_add").checked),
      split_by_book: String(document.getElementById("set_split_by_book").checked),
      split_every_n_chapters: String(
        Math.max(0, Number(document.getElementById("set_split_every_n_chapters").value || 0))
      ),
      ignore_stub_intro_chapters: String(
        document.getElementById("set_ignore_stub_intro_chapters").checked
      ),
      hold_epub_updates: String(document.getElementById("set_hold_epub_updates").checked),
      epub_language: document.getElementById("set_epub_language").value.trim() || "en",
      include_info_page: String(document.getElementById("set_include_info_page").checked),
      include_cover: String(document.getElementById("set_include_cover").checked),
      sync_enabled: String(document.getElementById("set_sync_enabled").checked),
      sync_time: document.getElementById("set_sync_time").value || "04:00",
      request_delay_ms: document.getElementById("set_request_delay_ms").value || "1200",
      retry_on_error: String(document.getElementById("set_retry_on_error").checked),
      retry_delay_minutes: document.getElementById("set_retry_delay_minutes").value || "5",
      retry_max_attempts: document.getElementById("set_retry_max_attempts").value || "3",
      remove_author_notes: String(document.getElementById("set_remove_author_notes").checked),
      remove_watermarks: String(document.getElementById("set_remove_watermarks").checked),
      remove_site_spam: String(document.getElementById("set_remove_site_spam").checked),
      remove_hyperlinks: String(document.getElementById("set_remove_hyperlinks").checked),
      remove_empty_paragraphs: String(
        document.getElementById("set_remove_empty_paragraphs").checked
      ),
      remove_duplicate_chapter_title: String(
        document.getElementById("set_remove_duplicate_chapter_title").checked
      ),
      skip_images: String(document.getElementById("set_skip_images").checked),
      site_spam_terms: document.getElementById("set_site_spam_terms").value,
      custom_remove_selectors: document.getElementById("set_custom_remove_selectors").value.trim(),
      custom_regex_removals: document.getElementById("set_custom_regex_removals").value,
      custom_css: document.getElementById("set_custom_css").value,
      auto_ignore_enabled: String(document.getElementById("set_auto_ignore_enabled").checked),
      auto_ignore_patterns: document.getElementById("set_auto_ignore_patterns").value,
      notify_enabled: String(document.getElementById("set_notify_enabled").checked),
      notify_type: document.getElementById("set_notify_type").value,
      notify_url: document.getElementById("set_notify_url").value.trim(),
      notify_token: document.getElementById("set_notify_token").value.trim(),
      notify_user_key: document.getElementById("set_notify_user_key").value.trim(),
      notify_on_new_chapters: String(document.getElementById("set_notify_on_new_chapters").checked),
      notify_on_stubbed: String(document.getElementById("set_notify_on_stubbed").checked),
      notify_on_error: String(document.getElementById("set_notify_on_error").checked),
      flaresolverr_url: document.getElementById("set_flaresolverr_url").value.trim(),
      user_agent: document.getElementById("set_user_agent").value.trim(),
    };
    try {
      const res = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ settings: payload }),
      });
      state.globalSettings = res.settings;
      document.getElementById("settingsNextSync").textContent = res.next_sync_at
        ? formatDate(res.next_sync_at)
        : "Disabled";
      showToast("Settings saved!", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  // --- Import EPUB Modal ---
  let importEpubState = {
    bookId: null,
    token: "",
    filename: "",
    chapters: [],
    selected: new Set(),
  };

  function openImportEpubModal(book) {
    importEpubState = {
      bookId: book.id,
      token: "",
      filename: "",
      chapters: [],
      selected: new Set(),
    };
    document.getElementById("importEpubModalTitle").textContent = `Import Old EPUB — ${book.title}`;
    document.getElementById("importEpubFileInput").value = "";
    document.getElementById("importEpubStatus").classList.add("hidden");
    document.getElementById("importEpubPreviewSection").classList.add("hidden");
    document.getElementById("importEpubChapterList").innerHTML = "";
    document.getElementById("importEpubOverwrite").checked = false;
    document.getElementById("importEpubRebuild").checked = true;
    document.getElementById("confirmImportEpubBtn").disabled = true;
    document.getElementById("confirmImportEpubBtn").textContent = "Import Selected";
    openModal("importEpubModal");
  }
  window.openImportEpubModal = openImportEpubModal;

  function renderImportEpubList() {
    const listEl = document.getElementById("importEpubChapterList");
    const infoEl = document.getElementById("importEpubSelectionInfo");
    const confirmBtn = document.getElementById("confirmImportEpubBtn");
    const overwrite = document.getElementById("importEpubOverwrite").checked;

    const count = importEpubState.selected.size;
    infoEl.textContent = `${count} of ${importEpubState.chapters.length} chapters selected`;
    confirmBtn.disabled = count === 0 || !importEpubState.token;
    confirmBtn.textContent = count > 0 ? `Import Selected (${count})` : "Import Selected";

    listEl.innerHTML = importEpubState.chapters
      .map((ch) => {
        const checked = importEpubState.selected.has(ch.index) ? "checked" : "";
        let badgeHtml = `<span class="badge badge-ok">New (Stub-Protected)</span>`;
        if (ch.action === "fill") {
          badgeHtml = `<span class="badge badge-site">Fill Undownloaded</span>`;
        } else if (ch.action === "skip") {
          badgeHtml = overwrite
            ? `<span class="badge badge-amber">Overwrite Existing</span>`
            : `<span class="badge badge-muted">Already Downloaded</span>`;
        }
        const matchSub = ch.matched_chapter_title
          ? `<div class="help-text" style="margin:2px 0 0;">Matches #${ch.matched_chapter_order}: ${escapeHtml(ch.matched_chapter_title)} (${escapeHtml(ch.match_reason)})</div>`
          : `<div class="help-text" style="margin:2px 0 0;">${escapeHtml(ch.match_reason)}</div>`;
        return `
          <label style="display:flex; align-items:flex-start; gap:10px; padding:8px 10px; border:1px solid var(--border); border-radius:8px; background:var(--bg-elevated); cursor:pointer;">
            <input type="checkbox" data-import-idx="${ch.index}" ${checked} style="margin-top:3px;" />
            <div style="flex:1; min-width:0;">
              <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                <span style="font-weight:500;">${escapeHtml(ch.title)}</span>
                ${badgeHtml}
                <span class="help-text" style="margin-left:auto;">${formatNumber(ch.word_count)} words</span>
              </div>
              ${matchSub}
            </div>
          </label>
        `;
      })
      .join("");
  }

  async function analyzeSelectedEpub() {
    const fileInput = document.getElementById("importEpubFileInput");
    const statusEl = document.getElementById("importEpubStatus");
    const previewSec = document.getElementById("importEpubPreviewSection");
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      showToast("Please choose an .epub file first.", "warning");
      return;
    }
    if (!importEpubState.bookId) return;

    statusEl.textContent = `Analyzing "${file.name}" and matching chapters...`;
    statusEl.classList.remove("hidden");
    previewSec.classList.add("hidden");
    document.getElementById("confirmImportEpubBtn").disabled = true;

    const formData = new FormData();
    formData.append("file", file);

    try {
      const resp = await fetch(`/api/books/${importEpubState.bookId}/import-epub/preview`, {
        method: "POST",
        body: formData,
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || `Upload failed (${resp.status})`);
      }

      importEpubState.token = data.import_token;
      importEpubState.filename = data.filename || file.name;
      importEpubState.chapters = data.chapters || [];
      importEpubState.selected = new Set(
        importEpubState.chapters.filter((c) => c.selected).map((c) => c.index)
      );

      document.getElementById("importEpubPlacement").value = data.suggested_placement || "smart";
      document.getElementById("importEpubVolumeLabel").value = data.detected_volume_label || "";

      const s = data.summary || {};
      document.getElementById("importEpubSummaryBadges").innerHTML = `
        <span class="badge badge-muted">${formatNumber(s.total || 0)} chapters in EPUB</span>
        <span class="badge badge-ok">${formatNumber(s.new_count || 0)} new (stub-protected)</span>
        ${s.fill_count ? `<span class="badge badge-site">${formatNumber(s.fill_count)} fill undownloaded</span>` : ""}
        <span class="badge badge-amber">${formatNumber(s.duplicate_count || 0)} already downloaded</span>
      `;

      statusEl.classList.add("hidden");
      previewSec.classList.remove("hidden");
      renderImportEpubList();
    } catch (err) {
      statusEl.textContent = `Error: ${err.message}`;
      showToast(err.message, "error");
    }
  }

  document.getElementById("analyzeEpubBtn").onclick = analyzeSelectedEpub;
  document.getElementById("importEpubFileInput").onchange = () => {
    const f = document.getElementById("importEpubFileInput").files[0];
    if (f) analyzeSelectedEpub();
  };

  document.getElementById("importEpubChapterList").onchange = (e) => {
    const cb = e.target.closest("input[data-import-idx]");
    if (!cb) return;
    const idx = Number(cb.dataset.importIdx);
    if (cb.checked) importEpubState.selected.add(idx);
    else importEpubState.selected.delete(idx);
    renderImportEpubList();
  };

  document.getElementById("importEpubOverwrite").onchange = () => {
    renderImportEpubList();
  };

  document.getElementById("importEpubSelectRecommendedBtn").onclick = () => {
    importEpubState.selected = new Set(
      importEpubState.chapters.filter((c) => c.action !== "skip").map((c) => c.index)
    );
    renderImportEpubList();
  };

  document.getElementById("importEpubSelectAllBtn").onclick = () => {
    importEpubState.selected = new Set(importEpubState.chapters.map((c) => c.index));
    renderImportEpubList();
  };

  document.getElementById("importEpubClearBtn").onclick = () => {
    importEpubState.selected.clear();
    renderImportEpubList();
  };

  document.getElementById("confirmImportEpubBtn").onclick = async () => {
    if (!importEpubState.bookId || !importEpubState.token) return;
    const btn = document.getElementById("confirmImportEpubBtn");
    btn.disabled = true;
    btn.textContent = "Importing...";
    try {
      const res = await api(`/api/books/${importEpubState.bookId}/import-epub/commit`, {
        method: "POST",
        body: JSON.stringify({
          import_token: importEpubState.token,
          selected_indices: Array.from(importEpubState.selected),
          placement: document.getElementById("importEpubPlacement").value,
          volume_label: document.getElementById("importEpubVolumeLabel").value.trim(),
          overwrite_existing: document.getElementById("importEpubOverwrite").checked,
          rebuild_epub: document.getElementById("importEpubRebuild").checked,
          filename: importEpubState.filename,
        }),
      });
      closeModal("importEpubModal");
      showToast(
        `Imported ${res.inserted} new stub-protected, ${res.filled} filled${res.overwritten ? `, ${res.overwritten} overwritten` : ""} chapter(s)!`,
        "success"
      );
      await refreshBookDetail({ populateSettings: true });
    } catch (err) {
      showToast(err.message, "error");
      btn.disabled = false;
      btn.textContent = `Import Selected (${importEpubState.selected.size})`;
    }
  };

  // Preload global settings in background so Add Book & Book Settings know global defaults
  api("/api/settings")
    .then((d) => {
      state.globalSettings = d.settings || {};
    })
    .catch(() => {});

  loadLibrary();
});
