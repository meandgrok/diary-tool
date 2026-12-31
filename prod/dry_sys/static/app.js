/* roseDIARY (cc.dry) — Rosewood OS Diary ROM frontend */
(function () {
  "use strict";

  const qs = new URLSearchParams(window.location.search);
  const IS_POP = qs.get("pop") === "1";
  const IS_SEATED = (window.parent && window.parent !== window && qs.get("standalone") !== "1") || qs.get("seated") === "1";
  if (IS_SEATED) document.body.classList.add("seated");

  const initialSkin = (qs.get("skin") || localStorage.getItem("dry.skin") || "dark").toLowerCase();

  const state = {
    skin: document.documentElement.getAttribute("data-theme") || "dark",
    status: null,
    volumes: [],
    activeVolumeId: null,
    nights: [],
    searchQuery: "",
    searchHits: null,
    selectedTarget: qs.get("night") || "today",
    nightData: null, // stamps only when clasped; full when open
    viewMode: "night", // "night" | "shelf"
    railCollapsed: false,
    snapOpen: false,
    snapDataUrl: null,
    snapFilename: null,
    snapTranscribe: false,
    addVolOpen: false,
    importPageOpen: false,
    importDataUrl: null,
    importFilename: null,
    promptEditing: false,
    transcriptionEditing: false,
    compactFacing: false,
    openMenu: null, // "cartridge" | "more" | "cabinet" | "context"
    lastViewSeq: 0,
    lastBroadcastPath: null,
    hasBroadcastOnce: false,
    saveStatus: "Saved · private roseDOC",
    saveTimer: null,
    draft: null,
    conflict: null,
    offline: false,
    saving: null,
    saveAgain: false,
    retryTimer: null,
    firstDirtyAt: 0,
    lastDirtySent: null,
    lastToastSeq: 0,
    lastContentSeq: null,
    photoIndex: null,
    photoNight: null,
  };

  function applySkin(mode) {
    const theme = mode === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("dry.skin", theme);
    state.skin = theme;
  }
  applySkin(initialSkin === "light" || initialSkin === "alabaster" ? "light" : "dark");

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  // ---------- Saving the entry (autosave, flush, conflicts, recovery) ----------
  const SAVE_DEBOUNCE_MS = 450;
  const SAVE_MAX_WAIT_MS = 2000;
  const SAVE_RETRY_MS = 2500;

  function isPlaceholderDraft(t) {
    const v = String(t || "").trim();
    return v.startsWith("[Draft transcription ready for your review") || /^Draft transcription of .* edit to verify\.$/.test(v);
  }

  function typedTranscription(t) {
    return isPlaceholderDraft(t) ? "" : (t || "");
  }

  function nightKey(nd) {
    return nd ? (nd.id || nd.path || "") : "";
  }

  function currentEntryText() {
    const el = document.getElementById("entry-textarea");
    if (el) return el.value;
    if (state.draft && state.nightData && state.draft.id === nightKey(state.nightData)) return state.draft.text;
    return null;
  }

  function hasUnsaved() {
    // Text stays unsaved while the autosave timer waits, a save is in flight, or a save failed.
    if (state.draft && state.draft.dirty) return true;
    if (state.conflict) return true;
    const el = document.getElementById("entry-textarea");
    if (el && state.draft && state.nightData && state.draft.id === nightKey(state.nightData) &&
        el.value !== state.draft.text) return true;
    return false;
  }

  function captureUnsavedEntry() {
    const el = document.getElementById("entry-textarea");
    if (el && state.draft && state.nightData && state.draft.id === nightKey(state.nightData) &&
        el.value !== state.draft.text) {
      state.draft.text = el.value;
      state.draft.dirty = true;
    }
  }

  async function saveBeforeNavigation() {
    captureUnsavedEntry();
    if (!hasUnsaved()) return true;
    if (!state.conflict) await flushSave();
    if (hasUnsaved()) {
      showToast("These words are not saved yet, so this page stays open.");
      return false;
    }
    return true;
  }

  function reportDirty() {
    const dirty = hasUnsaved();
    document.documentElement.dataset.dirty = dirty ? "true" : "false";
    window.__rosewoodDirty = dirty;
    if (dirty !== state.lastDirtySent) {
      state.lastDirtySent = dirty;
      try {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage({ type: "rosewood:dirty", desk: "cc.srf", t: "dirty", dirty, rom: "cc.dry", source: "roseDIARY" }, "*");
        }
      } catch (_) {}
    }
  }

  function setSaveStatus(text, kind) {
    state.saveStatus = text;
    const ss = document.getElementById("save-status");
    if (ss) {
      ss.textContent = text;
      ss.classList.toggle("dry-save-warn", kind === "warn");
    }
  }

  function showSaveBanner(html) {
    let el = document.getElementById("dry-save-banner");
    if (!html) { if (el) el.remove(); return; }
    const canvas = document.getElementById("dry-canvas");
    if (!canvas) return;
    if (!el) {
      el = document.createElement("div");
      el.id = "dry-save-banner";
      el.className = "dry-save-banner";
      el.setAttribute("role", "status");
      const strip = canvas.querySelector(".dry-top-strip");
      if (strip && strip.nextSibling) canvas.insertBefore(el, strip.nextSibling);
      else canvas.appendChild(el);
    }
    el.innerHTML = html;
  }

  function refreshBanners() {
    const clasped = !state.status || state.status.clasp !== "open";
    if (state.draft && state.draft.dirty && clasped) {
      showSaveBanner("<strong>Your latest words are not saved yet.</strong> They are held in this window, hidden while the clasp is closed, and come back when you unlatch. Keep this window open: closing or reloading it loses them.");
    } else if (state.draft && state.draft.dirty && state.offline) {
      showSaveBanner("<strong>Not saved.</strong> roseDIARY can't reach its server, so your latest words are not on disk. They stay in this window and saving retries by itself. Keep this window open: closing or reloading it loses them.");
    } else if (state.draft && state.draft.dirty && state.draft.claspedRefusal) {
      showSaveBanner("<strong>Not saved.</strong> The clasp closed before these words were saved. They are held in this window.");
    } else {
      showSaveBanner("");
    }
  }

  function markEntryDirty(text) {
    const nd = state.nightData;
    if (!nd) return;
    const same = state.draft && state.draft.id === nightKey(nd);
    state.draft = { id: nightKey(nd), target: nd.id || state.selectedTarget, text, baseRev: same ? state.draft.baseRev : (nd.entry_rev || 0), dirty: true, claspedRefusal: false,
      unconfirmed: same ? (state.draft.unconfirmed || []) : [] };
    if (!state.firstDirtyAt) state.firstDirtyAt = Date.now();
    setSaveStatus(state.offline ? "Not saved · retrying" : "Saving...", state.offline ? "warn" : "");
    reportDirty();
    clearTimeout(state.saveTimer);
    const waited = Date.now() - state.firstDirtyAt;
    // While a save is in flight, let its completion schedule the next autosave
    // instead of treating every further keystroke as an overdue max-wait save.
    const delay = state.saving ? SAVE_DEBOUNCE_MS : Math.max(0, Math.min(SAVE_DEBOUNCE_MS, SAVE_MAX_WAIT_MS - waited));
    state.saveTimer = setTimeout(autosaveTimer, delay);
  }

  function autosaveTimer() {
    state.saveTimer = null;
    if (state.saving) return; // completion of the in-flight save schedules another autosave
    flushSave();
  }

  async function flushSave(opts) {
    opts = opts || {};
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
    while (state.saving) {
      state.saveAgain = true;
      try { await state.saving; } catch (_) {}
    }
    if (!state.draft || !state.draft.dirty) return true;
    if (state.conflict) return false;
    const d = state.draft;
    const text = currentEntryText();
    if (text !== null && d.id === nightKey(state.nightData)) d.text = text;
    const sentText = d.text;
    const latestDraft = () => state.draft && state.draft.id === d.id ? state.draft : d;
    const latestText = (cur) => {
      const now = nightKey(state.nightData) === d.id ? currentEntryText() : null;
      return now === null ? cur.text : now;
    };
    const writeId = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2) + "-" + Math.random().toString(36).slice(2);
    const unconfirmed = (d.unconfirmed || []).slice(-20);
    let run;
    run = (async () => {
      try {
        const res = await apiPost("/api/entry/write", {
          target: d.target || d.id,
          mode: "set",
          text: sentText,
          base_rev: d.baseRev,
          write_id: writeId,
          unconfirmed_writes: unconfirmed,
        }, null, opts.keepalive);
        state.offline = false;
        // Typing during a save replaces the draft object. Carry the revision returned
        // for this window's own save over to whichever draft holds the newest words.
        const cur = latestDraft();
        cur.unconfirmed = [];
        const rev = typeof res.entry_rev === "number" ? res.entry_rev : d.baseRev;
        cur.claspedRefusal = false;
        cur.baseRev = rev;
        if (state.nightData && nightKey(state.nightData) === d.id) {
          state.nightData.entry = sentText;
          state.nightData.entry_rev = rev;
        }
        const now = cur === d ? currentEntryText() : latestText(cur);
        if (now === null || now === sentText) {
          cur.dirty = false;
          state.firstDirtyAt = 0;
          setSaveStatus("Saved · private roseDOC");
        } else {
          cur.text = now;
          cur.dirty = true;
          state.firstDirtyAt = Date.now();
          clearTimeout(state.saveTimer);
          state.saveTimer = setTimeout(autosaveTimer, SAVE_DEBOUNCE_MS);
        }
        state.lastSaveOk = true;
      } catch (err) {
        state.lastSaveOk = false;
        const cur = latestDraft();
        if (err && err.status === 409 && err.data && err.data.conflict) {
          state.conflict = { id: d.id, target: d.target, mine: latestText(cur), theirs: err.data.entry || "", rev: err.data.entry_rev || 0 };
          setSaveStatus("Not saved · changed in another window", "warn");
          render();
        } else if (err && err.status === 423) {
          cur.claspedRefusal = true;
          setSaveStatus("Not saved · clasp closed", "warn");
        } else if (err && err.status && err.status < 500) {
          setSaveStatus("Not saved · " + (err.message || "refused"), "warn");
        } else {
          cur.unconfirmed = unconfirmed.concat([writeId]).slice(-20);
          state.offline = true;
          setSaveStatus("Not saved · retrying", "warn");
          scheduleRetry();
        }
      } finally {
        if (state.saving === run) state.saving = null;
      }
      reportDirty();
      refreshBanners();
    })();
    state.saving = run;
    await run;
    if (state.saveAgain && !state.saving) {
      state.saveAgain = false;
      if (state.draft && state.draft.dirty && !state.conflict && !state.offline) return flushSave(opts);
    }
    return state.lastSaveOk;
  }

  function scheduleRetry() {
    if (state.retryTimer) return;
    state.retryTimer = setTimeout(async () => {
      state.retryTimer = null;
      if (state.draft && state.draft.dirty && !state.conflict) {
        if (state.status && state.status.clasp !== "open") { scheduleRetry(); return; }
        await flushSave();
        if (state.offline) scheduleRetry();
      }
    }, SAVE_RETRY_MS);
  }

  // Try to save, but never wait forever on a stalled request.
  async function flushBeforeLock() {
    const t = currentEntryText();
    if (state.draft && state.draft.dirty && t !== null && state.draft.id === nightKey(state.nightData)) state.draft.text = t;
    if (!(state.draft && state.draft.dirty) || state.conflict) return;
    await Promise.race([flushSave(), new Promise((r) => setTimeout(r, 2500))]);
    if (state.draft && state.draft.dirty && t !== null) state.draft.text = t;
  }

  function flushOnLeave() {
    if (!state.draft || !state.draft.dirty || state.conflict) return;
    const d = state.draft;
    const text = currentEntryText();
    if (text !== null && d.id === nightKey(state.nightData)) d.text = text;
    try {
      fetch("/api/entry/write", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: d.target || d.id, mode: "set", text: d.text, base_rev: d.baseRev }),
        keepalive: true,
      }).catch(() => {});
    } catch (_) {}
  }

  function renderConflictPanel() {
    const c = state.conflict;
    if (!c) return "";
    return `
      <section class="dry-inline-sheet dry-conflict" aria-label="Two versions of this page">
        <div class="dry-inline-hd">
          <span class="dry-inline-title">This page was changed in another window</span>
        </div>
        <p class="dry-conflict-note">Nothing was overwritten. Both versions are kept in this night's history. Choose which one this page keeps.</p>
        <div class="dry-conflict-cols">
          <div class="dry-conflict-col"><div class="dry-conflict-lbl">In this window</div><div class="dry-conflict-text">${esc(c.mine)}</div></div>
          <div class="dry-conflict-col"><div class="dry-conflict-lbl">Saved on disk</div><div class="dry-conflict-text">${esc(c.theirs)}</div></div>
        </div>
        <div class="dry-inline-actions">
          <button type="button" class="rw-btn-quiet" id="btn-conflict-theirs">Use the saved version</button>
          <button type="button" class="rw-btn-quiet" id="btn-conflict-both">Keep both</button>
          <button type="button" class="rw-cta" id="btn-conflict-mine">Keep this window's version</button>
        </div>
      </section>`;
  }

  async function resolveConflict(choice) {
    const c = state.conflict;
    if (!c) return;
    let text = c.mine;
    if (choice === "theirs") text = c.theirs;
    if (choice === "both") {
      const a = (c.theirs || "").replace(/\s+$/, "");
      const b = (c.mine || "").replace(/^\s+/, "");
      text = a && b ? a + "\n\n" + b : (a || b);
    }
    try {
      const res = await apiPost("/api/entry/write", { target: c.target || c.id, mode: "set", text, base_rev: c.rev, resolution: "conflict-" + choice });
      state.conflict = null;
      if (state.draft) { state.draft.dirty = false; state.draft.baseRev = res.entry_rev || 0; state.draft.text = text; }
      state.firstDirtyAt = 0;
      await loadSelectedNight();
      state.saveStatus = "Saved · private roseDOC";
      render();
      reportDirty();
      showToast(choice === "theirs" ? "Kept the saved version · the other is in history" : "Saved · the other version is in history");
    } catch (err) {
      if (err && err.status === 409 && err.data && err.data.conflict) {
        state.conflict = { id: c.id, target: c.target, mine: text, theirs: err.data.entry || "", rev: err.data.entry_rev || 0 };
        render();
        return;
      }
      showToast("Could not save that choice yet. Both versions are still here.");
    }
  }

  // ---------- API ----------
  async function api(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({ ok: false, error: "Bad response" }));
    if (!res.ok) {
      const err = new Error(data.error || "Request failed");
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async function apiPost(url, body, extraHeaders, keepalive) {
    return api(url, {
      keepalive: Boolean(keepalive),
      method: "POST",
      headers: Object.assign({ "Content-Type": "application/json" }, extraHeaders || {}),
      body: JSON.stringify(body || {}),
    });
  }

  // ---------- Host bridges (Toast bus + sideCAB Selection Rule) ----------
  function showToast(message, kind = "info", undoCb = null) {
    if (IS_SEATED && !undoCb) {
      try {
        window.parent.postMessage(
          { type: "rosewood:toast", message, kind, rom: "cc.dry", source: "roseDIARY" },
          "*"
        );
        return;
      } catch (_) {}
    }
    const host = document.getElementById("rw-toast-host");
    if (!host) return;
    host.innerHTML = "";
    const el = document.createElement("div");
    el.className = "rw-toast";
    el.innerHTML = `<span>${esc(message)}</span>`;
    if (undoCb) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rw-toast-undo";
      btn.textContent = "Undo";
      btn.addEventListener("click", () => {
        el.remove();
        undoCb();
      });
      el.appendChild(btn);
    }
    host.appendChild(el);
    setTimeout(() => el.remove(), undoCb ? 7000 : 3200);
  }

  function broadcastSideCAB(path) {
    const p = path || "";
    if (!state.hasBroadcastOnce && !p) return; // HIG: never clear on startup before showing an item
    if (state.lastBroadcastPath === p) return;
    state.lastBroadcastPath = p;
    state.hasBroadcastOnce = true;
    try {
      if (window.__DESK_EMBED && typeof window.__DESK_EMBED.post === "function") {
        window.__DESK_EMBED.post("active", { path: p });
      }
    } catch (_) {}
  }

  // ---------- Utilities ----------
  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function ic(name, cls = "rw-ic") {
    return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><use href="#rw-ic-${name}"/></svg>`;
  }

  function moonSvg(frac, size = 24, ariaLabel = "") {
    const r = 10, cx = 12, cy = 12;
    const f = ((Number(frac) % 1) + 1) % 1;
    const rx = Math.abs(Math.cos(2 * Math.PI * f) * r);
    const lit = "var(--dry-moon-lit)";
    const dark = "var(--dry-moon-dark)";
    const stroke = "var(--dry-moon-stroke)";
    let path = "";
    if (f < 0.02 || f > 0.98) {
      path = "";
    } else if (f > 0.48 && f < 0.52) {
      path = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${lit}"/>`;
    } else if (f < 0.5) {
      const sweepInner = f < 0.25 ? 0 : 1;
      path = `<path d="M ${cx} ${cy - r} A ${r} ${r} 0 0 1 ${cx} ${cy + r} A ${rx.toFixed(2)} ${r} 0 0 ${sweepInner} ${cx} ${cy - r} Z" fill="${lit}"/>`;
    } else {
      const sweepInner = f < 0.75 ? 0 : 1;
      path = `<path d="M ${cx} ${cy - r} A ${r} ${r} 0 0 0 ${cx} ${cy + r} A ${rx.toFixed(2)} ${r} 0 0 ${sweepInner} ${cx} ${cy - r} Z" fill="${lit}"/>`;
    }
    const roleAttr = ariaLabel ? `role="img" aria-label="${esc(ariaLabel)}"` : 'aria-hidden="true"';
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" ${roleAttr}>
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="${dark}" stroke="${stroke}" stroke-width="1"/>
      ${path}
    </svg>`;
  }

  function cartridgeSvg() {
    return `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3" y="3" width="18" height="18" rx="3.5" stroke="var(--dry-brass)" stroke-width="1.6"/>
      <rect x="6.5" y="6.5" width="11" height="11" rx="2" fill="var(--dex-role-select)" stroke="var(--dry-brass)" stroke-width="1"/>
      <path d="M13.5 9.2a3.2 3.2 0 1 0 0 5.6 2.5 2.5 0 1 1 0-5.6Z" fill="var(--dry-brass)"/>
    </svg>`;
  }

  function wordCount(text) {
    const t = (text || "").trim();
    return t ? t.split(/\s+/).length : 0;
  }

  function activeVolume() {
    return state.volumes.find((v) => v.id === state.activeVolumeId) || state.volumes[state.volumes.length - 1] || null;
  }

  // ---------- Data loading ----------
  async function loadAll(preserveScroll = false) {
    if (state.status && !(await saveBeforeNavigation())) return;
    const [st, vols] = await Promise.all([api("/api/status"), api("/api/volumes")]);
    state.status = st;
    state.lastViewSeq = st.view_seq || 0;
    if (state.lastContentSeq === null && st.content_seq) state.lastContentSeq = st.content_seq;
    state.volumes = vols.volumes || [];
    if (!state.activeVolumeId) {
      const live = state.volumes.find((v) => v.live) || state.volumes[state.volumes.length - 1];
      state.activeVolumeId = live ? live.id : null;
    }
    await loadVolumeNights(state.activeVolumeId);
    await loadSelectedNight();
    render();
    if (!preserveScroll) scrollRailToTonight();
  }

  async function loadVolumeNights(volId) {
    const q = volId ? `?volume=${encodeURIComponent(volId)}` : "";
    const res = await api(`/api/nights${q}`);
    state.nights = res.nights || [];
  }

  async function loadSelectedNight() {
    const target = state.selectedTarget || "today";
    try {
      const res = await api(`/api/night?target=${encodeURIComponent(target)}`);
      state.nightData = res.night;
      if (state.status) state.status.clasp = res.clasped ? "clasped" : "open";
      syncDraftWithLoaded();
      if (state.viewMode === "night" && state.nightData && state.nightData.path) {
        broadcastSideCAB(state.nightData.path);
      }
    } catch (_) {
      // Fallback to first night in volume or today
      if (state.nights.length) {
        state.selectedTarget = state.nights[state.nights.length - 1].id;
        const res = await api(`/api/night?target=${encodeURIComponent(state.selectedTarget)}`);
        state.nightData = res.night;
      }
    }
  }

  function scrollRailToTonight() {
    requestAnimationFrame(() => {
      const list = document.querySelector(".dry-night-list");
      if (list) list.scrollTop = list.scrollHeight;
    });
  }

  function scrollShelfToLive() {
    requestAnimationFrame(() => {
      const shelf = document.querySelector(".dry-shelf-scroll");
      if (!shelf) return;
      if (prefersReducedMotion()) {
        shelf.scrollLeft = shelf.scrollWidth;
      } else {
        shelf.scrollTo({ left: shelf.scrollWidth, behavior: "smooth" });
      }
    });
  }


  function syncDraftWithLoaded() {
    const nd = state.nightData;
    if (!nd || state.status && state.status.clasp !== "open") return;
    const key = nightKey(nd);
    if (state.draft && state.draft.id === key && state.draft.dirty) return; // keep unsaved words
    if (state.conflict && state.conflict.id === key) return;
    state.draft = { id: key, target: nd.id || state.selectedTarget, text: nd.entry || "", baseRev: nd.entry_rev || 0, dirty: false, claspedRefusal: false };
  }

  function shownEntry(nd) {
    if (state.conflict && state.conflict.id === nightKey(nd)) return state.conflict.mine;
    if (state.draft && state.draft.id === nightKey(nd) && state.draft.dirty) return state.draft.text;
    return nd.entry || "";
  }

  // ---------- Clasp open / lock ----------
  async function unlatchClasp() {
    const book = document.querySelector(".dry-closed-book");
    if (book && !prefersReducedMotion()) {
      book.classList.add("unlatching");
      await new Promise((r) => setTimeout(r, 220));
      book.classList.add("opening");
      await new Promise((r) => setTimeout(r, 420));
    } else if (book) {
      book.classList.add("opening");
      await new Promise((r) => setTimeout(r, 180));
    }
    await apiPost("/api/clasp/open", {}, { "X-RoseDiary-UI": "1" });
    state.status.clasp = "open";
    await loadSelectedNight();
    render();
    showToast("Clasp unlatched");
    if (state.draft && state.draft.dirty) {
      refreshBanners();
      await flushSave();
    }
    refreshBanners();
  }

  async function lockClasp() {
    closeMenus();
    await flushBeforeLock();
    if (state.draft && state.draft.dirty) {
      const t = currentEntryText();
      if (t !== null) state.draft.text = t;
    }
    await apiPost("/api/clasp/lock", {});
    state.status.clasp = "clasped";
    state.snapOpen = false;
    state.promptEditing = false;
    state.transcriptionEditing = false;
    await loadSelectedNight();
    render();
    refreshBanners();
    reportDirty();
    showToast(state.draft && state.draft.dirty ? "Clasp closed · unsaved words are held in this window" : "Clasp closed");
  }

  // ---------- Menus, Popovers, Modals, Tooltips ----------
  function closeMenus() {
    state.openMenu = null;
    const layer = document.getElementById("rw-menu-layer");
    if (layer) layer.innerHTML = "";
    document.querySelectorAll("[aria-expanded='true']").forEach((el) => {
      if (el.dataset.keepExpanded !== "1") el.setAttribute("aria-expanded", "false");
    });
  }

  function closeModal() {
    const layer = document.getElementById("rw-modal-layer");
    if (layer) layer.innerHTML = "";
  }

  function openMenuAt(kind, x, y, items) {
    if (state.openMenu === kind && kind !== "context") {
      closeMenus();
      return;
    }
    closeMenus();
    state.openMenu = kind;
    const layer = document.getElementById("rw-menu-layer");
    const menu = document.createElement("div");
    menu.className = "rw-menu";
    menu.setAttribute("role", "menu");
    for (const it of items) {
      if (it.sep) {
        const sep = document.createElement("div");
        sep.className = "rw-menu-sep";
        menu.appendChild(sep);
        continue;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rw-menu-item" + (it.danger ? " danger" : "");
      btn.setAttribute("role", "menuitem");
      btn.innerHTML = `<span class="rw-menu-item-l">${it.icon ? ic(it.icon, "rw-ic-sm") : ""}${esc(it.label)}</span>${it.kbd ? `<span class="rw-menu-kbd">${esc(it.kbd)}</span>` : ""}`;
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeMenus();
        it.onClick();
      });
      menu.appendChild(btn);
    }
    layer.appendChild(menu);
    const rect = menu.getBoundingClientRect();
    const left = Math.min(window.innerWidth - rect.width - 10, Math.max(8, x));
    const top = Math.min(window.innerHeight - rect.height - 10, Math.max(8, y));
    menu.style.left = left + "px";
    menu.style.top = top + "px";
  }

  function toggleCabinetPopover(anchorEl) {
    if (state.openMenu === "cabinet") {
      closeMenus();
      return;
    }
    closeMenus();
    if (!state.nightData) return;
    state.openMenu = "cabinet";
    if (anchorEl) anchorEl.setAttribute("aria-expanded", "true");
    const layer = document.getElementById("rw-menu-layer");
    const pop = document.createElement("div");
    pop.className = "dry-popover";
    const st = state.nightData.stamps || {};
    const tags = (state.nightData.tags || []).join(" ");
    const rows = [
      ["diary.date", st["diary.date"]],
      ["diary.moon", `${st["diary.moon"]} · ${st["diary.moon_illum"]}`],
      ["diary.volume", st["diary.volume_title"]],
      ["diary.source", st["diary.source"]],
      ["diary.photos", st["diary.photos"]],
      ["diary.transcription", st["diary.transcription"]],
      ["diary.prompt", st["diary.prompt"]],
      ["diary.privacy", st["diary.privacy"]],
      ["tags", tags],
    ];
    pop.innerHTML = `
      <div class="dry-pop-title">${ic("cabinet-info", "rw-ic-sm")} sideCAB · ${esc(st["diary.date"] || "")}</div>
      ${rows.map(([k, v]) => `<div class="dry-stamp-row"><span class="dry-stamp-k">${esc(k)}</span><span class="dry-stamp-v">${esc(v)}</span></div>`).join("")}
      <div class="dry-pop-privacy-box">
        ${ic("lock", "rw-ic-sm")}
        <div><strong>Stamps only in cabinets.</strong> Entry text, paper photos, transcriptions and prompt text stay inside roseDIARY — sideCAB and datBOX never read <code>clasped/</code>.</div>
      </div>
    `;
    layer.appendChild(pop);
    const r = anchorEl ? anchorEl.getBoundingClientRect() : { right: window.innerWidth - 20, bottom: 88 };
    const pr = pop.getBoundingClientRect();
    pop.style.left = Math.max(10, Math.min(window.innerWidth - pr.width - 12, r.right - pr.width)) + "px";
    pop.style.top = Math.min(window.innerHeight - pr.height - 12, r.bottom + 6) + "px";
  }

  function showConfirmModal(title, body, confirmLabel, onConfirm, danger = false) {
    closeModal();
    const layer = document.getElementById("rw-modal-layer");
    layer.innerHTML = `
      <div class="rw-modal-backdrop" role="dialog" aria-modal="true" aria-label="${esc(title)}">
        <div class="rw-modal">
          <div class="rw-modal-title">${esc(title)}</div>
          <div class="rw-modal-body">${esc(body)}</div>
          <div class="rw-modal-actions">
            <button type="button" class="rw-btn-quiet" data-modal-cancel>Cancel</button>
            <button type="button" class="${danger ? "rw-btn-quiet" : "rw-cta"}" style="${danger ? "color:var(--dex-role-danger);border-color:var(--dex-role-danger)" : ""}" data-modal-ok>${esc(confirmLabel)}</button>
          </div>
        </div>
      </div>
    `;
    layer.querySelector("[data-modal-cancel]").addEventListener("click", closeModal);
    layer.querySelector("[data-modal-ok]").addEventListener("click", () => { closeModal(); onConfirm(); });
  }

  function showRenameVolumeModal(vol) {
    closeModal();
    const layer = document.getElementById("rw-modal-layer");
    layer.innerHTML = `
      <div class="rw-modal-backdrop" role="dialog" aria-modal="true" aria-label="Rename volume">
        <div class="rw-modal">
          <div class="rw-modal-title">Rename volume</div>
          <label class="dry-field-label">Volume title
            <input type="text" class="dry-input" id="rename-vol-input" value="${esc(vol.title)}" />
          </label>
          <div class="rw-modal-actions">
            <button type="button" class="rw-btn-quiet" data-modal-cancel>Cancel</button>
            <button type="button" class="rw-cta" data-modal-ok>Rename</button>
          </div>
        </div>
      </div>
    `;
    const inp = layer.querySelector("#rename-vol-input");
    inp.focus(); inp.select();
    layer.querySelector("[data-modal-cancel]").addEventListener("click", closeModal);
    layer.querySelector("[data-modal-ok]").addEventListener("click", async () => {
      const next = inp.value.trim();
      if (!next) return;
      closeModal();
      await apiPost("/api/volume/rename", { volume: vol.id, title: next });
      await loadAll(true);
      showToast(`Renamed to ${next}`);
    });
  }

  function showShortcutsModal() {
    closeModal();
    const rows = [
      ["← / →", "Previous / next night"],
      ["T", "Jump to tonight"],
      ["S", "All volumes shelf (toggle)"],
      ["P", "Snap paper page (toggle)"],
      ["I", "Cabinet data (toggle)"],
      ["Ctrl / ⌘ + L", "Close clasp"],
      ["Ctrl / ⌘ + F", "Search nights"],
      ["Ctrl / ⌘ + Z", "Undo prompt change"],
      ["Esc", "Close open menu, popover, or inline sheet"],
      ["?", "Keyboard shortcuts"],
    ];
    const layer = document.getElementById("rw-modal-layer");
    layer.innerHTML = `
      <div class="rw-modal-backdrop" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts">
        <div class="rw-modal">
          <div class="rw-modal-title">roseDIARY · Keyboard shortcuts</div>
          <div>${rows.map(([k, v]) => `<div class="dry-stamp-row"><span class="dry-stamp-k">${esc(k)}</span><span class="dry-stamp-v">${esc(v)}</span></div>`).join("")}</div>
          <div class="rw-modal-actions">
            <button type="button" class="rw-cta" data-modal-cancel>Done</button>
          </div>
        </div>
      </div>
    `;
    layer.querySelector("[data-modal-cancel]").addEventListener("click", closeModal);
  }

  // ---------- Actions ----------
  async function copyCurrentPath(pathStr) {
    const p = pathStr || (state.nightData && state.nightData.path) || "";
    if (!p) return;
    try { await navigator.clipboard.writeText(p); } catch (_) {}
    showToast("Copied roseDOC path (stamps folder only)");
  }

  function popOutNight() {
    const target = (state.nightData && state.nightData.id) || state.selectedTarget || "today";
    const url = `${window.location.origin}/?pop=1&night=${encodeURIComponent(target)}&skin=${encodeURIComponent(state.skin)}`;
    const title = `roseDIARY · ${(state.nightData && state.nightData.title) || "Tonight"}`;
    if (IS_SEATED) {
      try {
        window.parent.postMessage({ desk: "cc.srf", t: "popout", url, key: "dry-pop", title, w: 980, h: 660 }, "*");
        return;
      } catch (_) {}
    }
    window.open(url, "rosediary-pop", "width=980,height=660");
  }

  async function selectNight(target) {
    if (!(await saveBeforeNavigation())) return;
    state.viewMode = "night";
    state.selectedTarget = target;
    state.promptEditing = false;
    state.transcriptionEditing = false;
    await loadSelectedNight();
    render();
  }

  async function selectVolume(volId) {
    if (!(await saveBeforeNavigation())) return;
    state.activeVolumeId = volId;
    state.viewMode = "night";
    state.addVolOpen = false;
    state.importPageOpen = false;
    await loadVolumeNights(volId);
    const vol = activeVolume();
    if (vol && vol.live) {
      state.selectedTarget = state.status.tonight;
    } else if (state.nights.length) {
      state.selectedTarget = state.nights[0].id;
    } else {
      state.nightData = null;
    }
    if (state.nights.length || (vol && vol.live)) {
      await loadSelectedNight();
    }
    render();
    scrollRailToTonight();
  }

  function toggleShelf() {
    closeMenus();
    if (state.viewMode !== "shelf" && hasUnsaved()) {
      saveBeforeNavigation().then((ok) => { if (ok && state.viewMode !== "shelf") toggleShelf(); });
      return;
    }
    state.viewMode = state.viewMode === "shelf" ? "night" : "shelf";
    state.snapOpen = false;
    if (state.viewMode === "shelf") {
      broadcastSideCAB("");
    } else if (state.nightData && state.nightData.path) {
      broadcastSideCAB(state.nightData.path);
    }
    render();
    if (state.viewMode === "shelf") scrollShelfToLive();
  }

  // ---------- Rendering ----------
  let renderedEntryNight = null;
  let preservedEntryForRender = null;
  let restoringEntryFocus = false;

  // Reuse the writing area when the same open night is redrawn, preserving focus,
  // selection, scroll position and the browser's undo history.
  function render() {
    const app = document.getElementById("app");
    if (!app || !state.status) return;
    const previous = document.getElementById("entry-textarea");
    const open = state.status.clasp === "open";
    const preserve = Boolean(previous && open && renderedEntryNight === nightKey(state.nightData));
    const selectors = [".dry-night-list", ".dry-canvas"];
    let kept = null;
    if (preserve) {
      kept = {
        focused: document.activeElement === previous,
        start: previous.selectionStart,
        end: previous.selectionEnd,
        direction: previous.selectionDirection,
        top: previous.scrollTop,
        left: previous.scrollLeft,
        parents: selectors.map((selector) => {
          const el = document.querySelector(selector);
          return el ? { selector, top: el.scrollTop, left: el.scrollLeft } : null;
        }).filter(Boolean),
      };
    }
    preservedEntryForRender = preserve ? previous : null;
    try { renderContents(); } finally { preservedEntryForRender = null; }
    renderedEntryNight = state.status && state.status.clasp === "open" ? nightKey(state.nightData) : null;
    const current = document.getElementById("entry-textarea");
    if (kept && current === previous) {
      if (kept.focused) {
        restoringEntryFocus = true;
        try { current.focus({ preventScroll: true }); }
        finally { restoringEntryFocus = false; }
      }
      try { current.setSelectionRange(kept.start, kept.end, kept.direction); } catch (_) {}
      current.scrollTop = kept.top;
      current.scrollLeft = kept.left;
      for (const parent of kept.parents) {
        const el = document.querySelector(parent.selector);
        if (el) { el.scrollTop = parent.top; el.scrollLeft = parent.left; }
      }
    }
  }

  function restoreEntryElement(previous) {
    if (!previous || !state.status || state.status.clasp !== "open") return;
    const next = document.getElementById("entry-textarea");
    if (!next) return;
    if (previous.value !== next.value) previous.value = next.value;
    next.replaceWith(previous);
  }

  function renderContents() {
    const app = document.getElementById("app");
    if (!app || !state.status) return;
    const clasped = state.status.clasp !== "open";
    const vol = activeVolume();
    const nd = state.nightData;

    const titleSub = state.viewMode === "shelf"
      ? "All volumes"
      : (nd ? nd.title : (vol ? vol.title : state.status.tonight_title));
    document.title = `roseDIARY · ${titleSub}`;

    if (IS_POP) {
      app.innerHTML = renderPopSheet(clasped, vol, nd);
      restoreEntryElement(preservedEntryForRender);
      wireEvents();
      return;
    }

    const shownNights = state.searchHits !== null ? state.searchHits : state.nights;
    const volCountLabel = `${state.volumes.length} ${state.volumes.length === 1 ? "vol" : "vols"}`;

    const monthHeader = nd && nd.date
      ? new Date(nd.date + "T12:00:00").toLocaleDateString("en-US", { month: "long", year: "numeric" }).toUpperCase()
      : "NIGHTS";

    app.innerHTML = `
      <header class="rw-win-bar">
        <div class="rw-bar-left">
          <button type="button" class="rw-cart-btn" id="btn-cartridge" aria-expanded="${state.openMenu === "cartridge"}" aria-label="roseDIARY menu" data-tip="roseDIARY menu">
            ${cartridgeSvg()}
          </button>
          <div class="rw-win-title">
            <span class="rw-app-name">roseDIARY</span>
            <span class="rw-title-sep">·</span>
            <span class="rw-title-sub">${esc(titleSub)}</span>
          </div>
        </div>
        <div class="rw-win-ctrls" aria-hidden="true">
          <button type="button" class="rw-win-ctrl" tabindex="-1">−</button>
          <button type="button" class="rw-win-ctrl" tabindex="-1">□</button>
          <button type="button" class="rw-win-ctrl" tabindex="-1">×</button>
        </div>
      </header>

      <div class="dry-body">
        <aside class="dry-rail ${state.railCollapsed ? "collapsed" : ""}" aria-label="Diary navigation">
          <div class="dry-rail-top">
            <div class="dry-search-wrap">
              ${ic("search", "rw-ic-sm dry-search-ic")}
              <input type="search" class="dry-search-input" id="rail-search"
                placeholder="${clasped ? "Search stamps..." : "Search nights..."}"
                value="${esc(state.searchQuery)}" aria-label="Search nights" />
            </div>
            <button type="button" class="rw-ghost-btn" id="btn-rail-toggle"
              data-keep-expanded="1"
              aria-expanded="${!state.railCollapsed}"
              aria-label="${state.railCollapsed ? "Expand rail" : "Collapse rail"}"
              data-tip="${state.railCollapsed ? "Expand rail" : "Collapse rail"}">
              ${ic("rail")}
            </button>
          </div>

          ${vol ? `
            <div class="dry-rail-section-hd">
              <span>ACTIVE VOLUME</span>
              <span>VOL. ${esc(vol.roman || "I")}</span>
            </div>
            <button type="button" class="dry-vol-card" id="btn-active-vol" data-tip="${esc(vol.title)} · ${vol.pages} pages">
              <span class="dry-mini-spine"></span>
              <span class="dry-vol-card-text">
                <div class="dry-vol-card-title">${esc(vol.title)}</div>
                <div class="dry-vol-card-sub">${esc((state.status.cover_presets && state.status.cover_presets[vol.cover]?.label) || vol.cover)} · ${vol.pages} ${vol.live ? (vol.pages === 1 ? "night" : "nights") : (vol.pages === 1 ? "page" : "pages")}</div>
              </span>
            </button>
          ` : ""}

          <div class="dry-rail-section-hd">
            <span>${esc(state.searchHits !== null ? "SEARCH MATCHES" : monthHeader)}</span>
            <span aria-hidden="true">☾</span>
          </div>

          <div class="dry-night-list-wrap">
            <div class="dry-night-list" role="listbox" aria-label="Nights">
              ${shownNights.length ? shownNights.map((n) => {
                const isTonight = n.date === state.status.tonight;
                const isActive = state.viewMode === "night" && nd && nd.id === n.id;
                const sub = isTonight ? `Tonight · ${n.moon.illum_label}` : `${n.moon.short} · ${n.moon.illum_label}`;
                return `
                  <button type="button" class="dry-night-row ${isActive ? "active" : ""}"
                    role="option" aria-selected="${isActive}"
                    data-night-id="${esc(n.id)}" data-night-path="${esc(n.path)}">
                    ${moonSvg(n.moon.frac, 16, n.moon.aria)}
                    <span class="dry-night-row-text">
                      <div class="dry-night-row-date">${esc(n.title.replace(/, \d{4}$/, ""))}</div>
                      <div class="dry-night-row-sub">${esc(sub)}</div>
                    </span>
                    ${isTonight ? '<span class="dry-ribbon-dot" aria-label="Tonight"></span>' : ""}
                  </button>
                `;
              }).join("") : `<div style="padding:14px 8px;font-size:11.5px;color:var(--dry-ink-muted)">${state.searchHits !== null ? "No matching stamps." : "No pages in this volume yet."}</div>`}
            </div>
          </div>

          <div class="dry-rail-footer">
            <button type="button" class="dry-shelf-btn" id="btn-shelf"
              data-keep-expanded="1"
              aria-expanded="${state.viewMode === "shelf"}"
              aria-label="All volumes"
              data-tip="All volumes (S)">
              <span class="dry-shelf-btn-l">${ic("shelf", "rw-ic-sm")}<span class="dry-shelf-label">All volumes</span></span>
              <span class="dry-shelf-count">${esc(volCountLabel)}</span>
            </button>
          </div>
        </aside>

        <main class="dry-canvas" id="dry-canvas">
          ${renderTopStrip(clasped, vol, nd)}
          ${!clasped && state.conflict ? renderConflictPanel() : ""}
          ${state.snapOpen && !clasped && state.viewMode === "night" ? renderSnapInlineSheet() : ""}
          ${state.importPageOpen && !clasped && vol && !vol.live && state.viewMode === "night" ? renderImportPageInlineSheet(vol) : ""}
          ${state.viewMode === "shelf"
            ? renderShelf(clasped)
            : (clasped ? renderClaspedCover(vol, nd) : renderOpenSpread(vol, nd))}
        </main>
      </div>
    `;
    restoreEntryElement(preservedEntryForRender);
    wireEvents();
    refreshBanners();
    reportDirty();
  }

  function renderTopStrip(clasped, vol, nd) {
    const showSnap = !clasped && state.viewMode === "night" && vol && vol.live;
    const showImportToggle = !clasped && state.viewMode === "night" && vol && !vol.live;
    return `
      <div class="dry-top-strip">
        <div class="dry-strip-left">
          <button type="button" class="dry-pill brass" id="btn-clasp-pill"
            data-tip="${clasped ? "Diary is clasped" : "Close clasp (Ctrl+L)"}">
            ${ic("lock", "rw-ic-sm")}
            <span>${clasped ? "Private · Clasped" : "Private · Clasp armed"}</span>
          </button>
          <span class="dry-pill">
            ${ic("cabinet-info", "rw-ic-sm")}
            <span>roseDOC · stamps only in cabinets</span>
          </span>
        </div>
        <div class="dry-strip-right">
          ${showSnap ? `
            <button type="button" class="rw-cta" id="btn-snap"
              data-keep-expanded="1"
              aria-expanded="${state.snapOpen}"
              data-tip="Snap paper page (P)">
              ${ic("camera", "rw-ic-sm")}
              <span>Snap paper page</span>
            </button>
          ` : ""}
          ${showImportToggle ? `
            <button type="button" class="rw-form-toggle" id="btn-import-page"
              data-keep-expanded="1"
              aria-expanded="${state.importPageOpen}"
              data-tip="Import paper page into this volume">
              ${ic(state.importPageOpen ? "minus" : "plus", "rw-ic-sm")}
              <span>Import paper page</span>
            </button>
          ` : ""}
          ${nd && state.viewMode === "night" ? `
            <button type="button" class="rw-ghost-btn" id="btn-cabinet"
              aria-expanded="${state.openMenu === "cabinet"}"
              aria-label="Cabinet data" data-tip="Cabinet data (I)">
              ${ic("cabinet-info")}
            </button>
            <button type="button" class="rw-ghost-btn" id="btn-pop"
              aria-label="Pop onto desk" data-tip="Pop onto desk">
              ${ic("pop")}
            </button>
            <button type="button" class="rw-ghost-btn" id="btn-more"
              aria-expanded="${state.openMenu === "more"}"
              aria-label="More actions" data-tip="More actions">
              ${ic("more")}
            </button>
          ` : ""}
        </div>
      </div>
    `;
  }

  function renderClaspedCover(vol, nd) {
    const moon = (nd && nd.moon) || state.status.moon_detail;
    const title = (vol && vol.title) || "Winter 2026";
    const roman = (vol && vol.roman) || "I";
    return `
      <section class="dry-clasped-stage" aria-label="Diary clasped">
        <div class="dry-closed-book">
          ${moonSvg(moon.frac, 40, moon.aria)}
          <div class="dry-closed-title">${esc(title)}</div>
          <div class="dry-closed-sub">VOL. ${esc(roman)} · PRIVATE</div>
          <button type="button" class="rw-cta" id="btn-unlatch" style="margin-top:8px">
            Unlatch clasp
          </button>
          <div class="dry-clasp-latch" aria-hidden="true"><div class="dry-clasp-keyhole"></div></div>
          <div class="dry-closed-ribbon" aria-hidden="true"></div>
        </div>
        <div class="dry-closed-note">
          Entry text, Moon prompt, photos and transcriptions stay hidden until you unlatch the clasp.
        </div>
      </section>
    `;
  }

  function renderOpenSpread(vol, nd) {
    if (!nd) {
      return `
        <section class="dry-clasped-stage">
          <div class="dry-empty-facing" style="max-width:420px">
            <div class="dry-empty-facing-title">${esc(vol ? vol.title : "Empty volume")}</div>
            <div style="font-size:12px">No pages imported yet. Use <strong>+ Import paper page</strong> above to file photographed pages one by one.</div>
          </div>
        </section>
      `;
    }

    // Back-catalog volume spread: Left = paper photo, Right = transcription
    if (vol && !vol.live) {
      return renderBackCatalogSpread(vol, nd);
    }

    const isTonight = nd.date === state.status.tonight;
    const moon = nd.moon;
    const pr = nd.prompt;
    const photos = nd.photos || [];
    if (state.photoNight !== nightKey(nd) || state.photoIndex === null || state.photoIndex >= photos.length) {
      state.photoNight = nightKey(nd);
      state.photoIndex = photos.length ? photos.length - 1 : 0;
    }
    const photoIdx = Math.max(0, Math.min(state.photoIndex || 0, photos.length - 1));
    const ph = photos.length ? photos[photoIdx] : null;
    const isLatestPhoto = photoIdx === photos.length - 1;
    const timeStr = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
    const wc = wordCount(shownEntry(nd));

    let promptAttrHtml = "";
    if (pr && pr.text) {
      if (pr.owner_edited || (pr.by || "").toLowerCase() === "you") {
        promptAttrHtml = `<span class="dry-prompt-attr">Written by you</span>`;
      } else {
        const who = (pr.by || "Grok").toLowerCase() === "grok" ? "Grok" : pr.by;
        promptAttrHtml = `
          <span class="dry-prompt-attr">
            <svg class="rw-ic-sm" viewBox="0 0 24 24" aria-hidden="true" alt=""><use href="#rw-ic-grok"/></svg>
            <span>Written by ${esc(who)}${pr.at_display ? ` · ${esc(pr.at_display)}` : ""}</span>
          </span>`;
      }
    }

    const undoPromptBtn = (nd.prompt_history_count || 0) > 0
      ? `<button type="button" class="rw-btn-quiet" id="btn-prompt-undo" data-tip="Restore previous prompt">${ic("undo", "rw-ic-sm")} Undo</button>`
      : "";

    return `
      <section class="dry-folio-wrap" id="dry-spread-area">
        <div class="dry-folio-cover">
          <div class="dry-gilt l" aria-hidden="true"></div>
          <div class="dry-spread">
            <div class="linen-wash l" aria-hidden="true"></div>
            <div class="linen-wash r" aria-hidden="true"></div>
            ${isTonight ? '<div class="dry-ribbon" aria-hidden="true"></div>' : ""}

            <!-- Left page -->
            <div class="dry-page dry-page-left ${state.compactFacing ? "compact-hidden" : ""}">
              <div class="dry-date-hd">
                <div class="dry-date-left">
                  <div class="dry-moon-badge">${moonSvg(moon.frac, 26, moon.aria)}</div>
                  <div>
                    <div class="dry-kicker">${esc(nd.weekday)} · NIGHT ${esc(nd.stamps["diary.page"])}</div>
                    <h1 class="dry-date-title">${esc(nd.long_date)}</h1>
                    <div class="dry-moon-sub">${esc(moon.label)}</div>
                  </div>
                </div>
                <div class="dry-date-meta">
                  <div>${esc(timeStr)} EST</div>
                  <div>VOL. ${esc(vol ? vol.roman : "I")} · P. ${esc(nd.stamps["diary.page"])}</div>
                </div>
              </div>

              <div class="dry-prompt-box">
                <div class="dry-prompt-hd">
                  <span class="dry-prompt-kicker">☾ ${isTonight ? "TONIGHT'S MOON PROMPT" : "MOON PROMPT"}</span>
                  <div style="display:flex;align-items:center;gap:6px">
                    ${promptAttrHtml}
                    ${undoPromptBtn}
                  </div>
                </div>
                ${state.promptEditing ? `
                  <textarea class="dry-prompt-edit-area" id="prompt-edit-input" spellcheck="true" placeholder="Write a prompt for tonight...">${esc(pr ? pr.text : "")}</textarea>
                  <div class="dry-prompt-actions">
                    <button type="button" class="rw-btn-quiet" id="btn-prompt-cancel">Cancel</button>
                    <button type="button" class="rw-cta" id="btn-prompt-save">Save prompt</button>
                  </div>
                ` : (pr && pr.text ? `
                  <div class="dry-prompt-text" id="prompt-display" tabindex="0" data-tip="Click to edit prompt">“${esc(pr.text)}”</div>
                ` : `
                  <div class="dry-prompt-empty" id="prompt-display" tabindex="0">Waiting for tonight's Moon prompt — click to write your own.</div>
                `)}
              </div>

              <div class="dry-entry-wrap">
                <textarea class="dry-entry-area" id="entry-textarea" spellcheck="true"
                  placeholder="Write tonight's page...">${esc(shownEntry(nd))}</textarea>
              </div>

              <div class="dry-page-foot">
                <span id="save-status">${esc(state.saveStatus)}</span>
                <span><span id="word-count">${wc}</span> ${wc === 1 ? "word" : "words"} · fountain ink</span>
              </div>
            </div>

            <!-- Right page: Facing sheet / paper page -->
            <div class="dry-page dry-page-right ${!state.compactFacing ? "" : ""}">
              <div class="dry-facing-hd">
                <span>FACING SHEET · PAPER PAGE</span>
                <span>${photos.length ? `${photos.length} ${photos.length === 1 ? "PHOTO" : "PHOTOS"} ATTACHED` : "NO PHOTO YET"}</span>
              </div>
              <div class="dry-facing-body">
                ${ph ? `
                  <div class="dry-tipped-photo">
                    <span class="dry-pc tl"></span><span class="dry-pc tr"></span>
                    <span class="dry-pc bl"></span><span class="dry-pc br"></span>
                    <img src="/api/photo/raw/${encodeURIComponent(nd.id)}/${encodeURIComponent(ph.filename)}" alt="Paper journal page" />
                  </div>
                  ${photos.length > 1 ? `
                  <div class="dry-photo-pager" role="group" aria-label="Attached photos">
                    <button type="button" class="rw-btn-quiet" id="btn-photo-prev" ${photoIdx === 0 ? "disabled" : ""} aria-label="Previous photo">‹ Previous</button>
                    <span class="dry-photo-pager-lbl">Photo ${photoIdx + 1} of ${photos.length}</span>
                    <button type="button" class="rw-btn-quiet" id="btn-photo-next" ${photoIdx === photos.length - 1 ? "disabled" : ""} aria-label="Next photo">Next ›</button>
                  </div>` : ""}
                  <div class="dry-caption-bar">
                    <div>
                      <div class="dry-caption-title">Paper journal page · snapped ${esc(ph.attached_display || "")}</div>
                      <div class="dry-caption-sub">Filed beside tonight's typed entry · ${ph.transcription_state === "verified" ? "Transcribed" : ph.transcription_state === "draft" ? "Draft transcription" : "Photo only"}</div>
                    </div>
                    ${isLatestPhoto && ph.transcription_state !== "verified" ? `
                      <button type="button" class="rw-btn-quiet" id="btn-transcribe" data-tip="${ph.transcription_state === "draft" ? "Edit the typed transcription" : "Opens a blank draft for you to type the page yourself. It does not read handwriting."}">
                        ${ph.transcription_state === "draft" ? "Edit / Verify" : "Type transcription"}
                      </button>
                    ` : ""}
                  </div>
                  ${((ph.transcription && !(isLatestPhoto && state.transcriptionEditing && isPlaceholderDraft(ph.transcription))) || (isLatestPhoto && state.transcriptionEditing)) ? `
                    <div class="dry-transcription-box">
                      ${state.transcriptionEditing ? `
                        <textarea class="dry-prompt-edit-area" id="transcribe-edit-input" spellcheck="true" style="font-style:normal" placeholder="Type what this paper page says...">${esc(typedTranscription(ph.transcription))}</textarea>
                        <div class="dry-prompt-actions">
                          <button type="button" class="rw-btn-quiet" id="btn-tr-cancel">Cancel</button>
                          <button type="button" class="rw-btn-quiet" id="btn-tr-draft">Save draft</button>
                          <button type="button" class="rw-cta" id="btn-tr-verify">Mark verified</button>
                        </div>
                      ` : `
                        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
                          <span class="dry-state-chip">${ph.transcription_state === "verified" ? "✓ Transcribed" : "Draft"}</span>
                          <button type="button" class="rw-btn-quiet" id="btn-tr-open-edit">Edit text</button>
                        </div>
                        <div>${esc(isPlaceholderDraft(ph.transcription) ? "Blank draft. Click Edit text to type what this page says." : ph.transcription)}</div>
                      `}
                    </div>
                  ` : ""}
                ` : `
                  <div class="dry-empty-facing">
                    <div class="dry-empty-facing-title">Paper facing sheet</div>
                    <div style="font-size:12px;max-width:250px">Tip in a photo of a handwritten notebook page with <strong>Snap paper page</strong>.</div>
                  </div>
                `}
              </div>
              <div class="dry-page-foot">
                <span>${ph ? `Attachment · ${esc(ph.original_name)}` : "Facing sheet"}</span>
                <span>${esc(nd.stamps["diary.page"])}</span>
              </div>
            </div>
          </div>
          <div class="dry-gilt r" aria-hidden="true"></div>
        </div>
      </section>
    `;
  }

  function renderBackCatalogSpread(vol, nd) {
    const photos = nd.photos || [];
    const ph = photos.length ? photos[photos.length - 1] : null;
    const trState = ph ? ph.transcription_state : "none";
    const chipLabel = trState === "verified" ? "✓ Transcribed" : trState === "draft" ? "Draft" : "Photo only";
    return `
      <section class="dry-folio-wrap" id="dry-spread-area">
        <div class="dry-folio-cover">
          <div class="dry-gilt l" aria-hidden="true"></div>
          <div class="dry-spread">
            <div class="linen-wash l" aria-hidden="true"></div>
            <div class="linen-wash r" aria-hidden="true"></div>

            <!-- Left page: Original paper photo -->
            <div class="dry-page dry-page-left">
              <div class="dry-facing-hd">
                <span>ORIGINAL PHOTO · P. ${esc(nd.stamps["diary.page"])}</span>
                <span class="dry-state-chip">Paper scan</span>
              </div>
              <div class="dry-facing-body">
                ${ph ? `
                  <div class="dry-tipped-photo">
                    <span class="dry-pc tl"></span><span class="dry-pc tr"></span>
                    <span class="dry-pc bl"></span><span class="dry-pc br"></span>
                    <img src="/api/photo/raw/${encodeURIComponent(nd.id)}/${encodeURIComponent(ph.filename)}" alt="Original paper page" />
                  </div>
                ` : `<div class="dry-empty-facing"><div class="dry-empty-facing-title">No scan attached</div></div>`}
              </div>
              <div class="dry-page-foot">
                <span>source: paper_photo ${ph ? "· " + esc(ph.original_name) : ""}</span>
                <span>${esc(nd.stamps["diary.page"])}</span>
              </div>
            </div>

            <!-- Right page: Transcription -->
            <div class="dry-page dry-page-right">
              <div class="dry-date-hd">
                <div>
                  <h1 class="dry-date-title">${esc(nd.long_date)}</h1>
                  <div class="dry-moon-sub">${esc(nd.moon.name)} · Vol. ${esc(vol.roman)} · ${esc(vol.title)}</div>
                </div>
                <span class="dry-state-chip">${esc(chipLabel)}</span>
              </div>

              <div class="dry-entry-wrap" style="margin-top:8px">
                ${state.transcriptionEditing ? `
                  <textarea class="dry-entry-area" id="transcribe-edit-input" spellcheck="true" placeholder="Transcribe this paper page...">${esc(ph ? ph.transcription : "")}</textarea>
                  <div class="dry-prompt-actions">
                    <button type="button" class="rw-btn-quiet" id="btn-tr-cancel">Cancel</button>
                    <button type="button" class="rw-btn-quiet" id="btn-tr-draft">Save draft</button>
                    <button type="button" class="rw-cta" id="btn-tr-verify">Mark verified</button>
                  </div>
                ` : `
                  <div style="font-family:'Newsreader',Georgia,serif;font-size:15px;line-height:26px;color:var(--dry-page-ink);white-space:pre-wrap">${esc((ph && ph.transcription) || "Photo only — click Edit text to transcribe this page.")}</div>
                `}
              </div>

              <div class="dry-page-foot">
                <span>roseDOC · stamps only in cabinets</span>
                ${!state.transcriptionEditing ? '<button type="button" class="rw-btn-quiet" id="btn-tr-open-edit">Edit text</button>' : ""}
              </div>
            </div>
          </div>
          <div class="dry-gilt r" aria-hidden="true"></div>
        </div>
      </section>
    `;
  }

  function renderSnapInlineSheet() {
    return `
      <section class="dry-inline-sheet" aria-label="Snap paper page">
        <div class="dry-inline-hd">
          <span class="dry-inline-title">Snap paper page · tip into facing sheet</span>
          <button type="button" class="rw-btn-quiet" id="btn-snap-close">Close</button>
        </div>
        <div class="dry-snap-preview-row">
          <div class="dry-snap-frame">
            ${state.snapDataUrl
              ? `<img src="${state.snapDataUrl}" alt="Paper page preview" />`
              : `<span style="font-size:11.5px;color:var(--dry-ink-muted);text-align:center;padding:12px">Choose a paper page photo</span>`}
          </div>
          <div class="dry-snap-options">
            <label class="dry-field-label">Paper page photo
              <input type="file" id="snap-file-input" accept="image/*" capture="environment" class="dry-input" style="padding-top:5px" />
            </label>
            <label class="dry-radio-row">
              <input type="radio" name="snap-mode" value="photo" ${!state.snapTranscribe ? "checked" : ""} />
              <span>File photo beside typed entry (Photo only)</span>
            </label>
            <div class="dry-snap-help">roseDIARY does not read handwriting. The draft option opens an empty transcription box for you to type the page.</div>
            <label class="dry-radio-row">
              <input type="radio" name="snap-mode" value="transcribe" ${state.snapTranscribe ? "checked" : ""} />
              <span>File + start a blank transcription draft to type yourself</span>
            </label>
            <div class="dry-inline-actions">
              ${state.snapDataUrl ? '<button type="button" class="rw-btn-quiet" id="btn-snap-retake">Retake</button>' : ""}
              <button type="button" class="rw-cta" id="btn-snap-submit">Tip in photo</button>
            </div>
          </div>
        </div>
      </section>
    `;
  }

  function renderImportPageInlineSheet(vol) {
    return `
      <section class="dry-inline-sheet" aria-label="Import paper page">
        <div class="dry-inline-hd">
          <span class="dry-inline-title">Import paper page into ${esc(vol.title)}</span>
          <button type="button" class="rw-btn-quiet" id="btn-import-close">Close</button>
        </div>
        <div class="dry-inline-grid">
          <label class="dry-field-label">Page date
            <input type="date" id="import-date" class="dry-input" value="${esc(state.status.tonight)}" />
          </label>
          <label class="dry-field-label">Paper page photo
            <input type="file" id="import-file" accept="image/*" class="dry-input" style="padding-top:5px" />
          </label>
        </div>
        <label class="dry-radio-row">
          <input type="checkbox" id="import-transcribe" />
          <span>Start a blank transcription draft to type yourself (no handwriting reading)</span>
        </label>
        <div class="dry-inline-actions">
          <button type="button" class="rw-cta" id="btn-import-submit">Add page to volume</button>
        </div>
      </section>
    `;
  }

  function renderShelf(clasped) {
    const presets = state.status.cover_presets || {};
    return `
      <section class="dry-shelf-stage" aria-label="All volumes shelf">
        <div class="dry-shelf-hd">
          <div>
            <div class="dry-shelf-title">All Volumes · Oldest to Tonight</div>
            <div class="dry-shelf-sub">Every physical journal photographed page-by-page sits beside tonight's live diary.</div>
          </div>
          <button type="button" class="rw-form-toggle" id="btn-add-vol-toggle"
            data-keep-expanded="1" aria-expanded="${state.addVolOpen}">
            ${ic(state.addVolOpen ? "minus" : "plus", "rw-ic-sm")}
            <span>Add volume</span>
          </button>
        </div>

        ${state.addVolOpen ? `
          <div class="dry-inline-sheet" style="max-width:none">
            <div class="dry-inline-title">New back-catalog volume</div>
            <div class="dry-inline-grid">
              <label class="dry-field-label">Title
                <input type="text" id="new-vol-title" class="dry-input" placeholder="e.g. Kraft Bullet Journal" />
              </label>
              <label class="dry-field-label">Era label
                <input type="text" id="new-vol-era" class="dry-input" placeholder="e.g. Bujo era" />
              </label>
              <label class="dry-field-label">From year
                <input type="text" id="new-vol-from" class="dry-input" placeholder="2018" />
              </label>
              <label class="dry-field-label">To year
                <input type="text" id="new-vol-to" class="dry-input" placeholder="2019" />
              </label>
              <label class="dry-field-label">Cover material
                <select id="new-vol-cover" class="dry-select">
                  ${Object.entries(presets).map(([k, v]) => `<option value="${esc(k)}">${esc(v.label)}</option>`).join("")}
                </select>
              </label>
            </div>
            <div class="dry-inline-actions">
              <button type="button" class="rw-btn-quiet" id="btn-add-vol-cancel">Cancel</button>
              <button type="button" class="rw-cta" id="btn-add-vol-save">Create volume</button>
            </div>
          </div>
        ` : ""}

        <div>
          <div class="dry-shelf-scroll">
            ${state.volumes.map((v) => `
              <button type="button" class="dry-vol-book ${v.live ? "live" : ""}"
                data-cover="${esc(v.cover)}" data-vol-id="${esc(v.id)}" data-vol-path="${esc(v.path)}">
                ${v.live ? '<span class="dry-vol-ribbon" aria-hidden="true"></span>' : ""}
                <div class="dry-vol-book-era">${v.live ? "WINTER 2026 · LIVE" : `${esc(v.from || "")}${v.to ? ` – ${esc(v.to)}` : ""}`}</div>
                <div>
                  ${v.live ? moonSvg(state.status.moon_detail.frac, 22, state.status.moon_detail.aria) : ""}
                  <div class="dry-vol-book-name">${esc(v.title)}</div>
                  <div style="font-size:11.5px;opacity:0.8;margin-top:4px">${esc(v.era || "")}</div>
                </div>
                <div class="dry-vol-book-foot">
                  ${v.pages} ${v.live ? (v.pages === 1 ? "night" : "nights") : (v.pages === 1 ? "page" : "pages")}${!v.live && v.pages ? ` · ${v.transcribed} transcribed` : ""}
                </div>
              </button>
            `).join("")}
          </div>
          <div class="dry-shelf-plank" aria-hidden="true"></div>
        </div>
      </section>
    `;
  }

  function renderPopSheet(clasped, vol, nd) {
    if (clasped || !nd) {
      const moon = (nd && nd.moon) || state.status.moon_detail;
      const st = (nd && nd.stamps) || {};
      return `
        <main class="dry-canvas" style="justify-content:center;align-items:center">
          <div class="dry-closed-book" style="height:auto;width:320px;padding:24px">
            ${moonSvg(moon.frac, 36, moon.aria)}
            <div class="dry-closed-title">${esc((nd && nd.title) || state.status.tonight_title)}</div>
            <div class="dry-closed-sub">PRIVATE · CLASPED</div>
            <div style="width:100%;margin-top:8px">
              ${Object.entries(st).slice(0, 6).map(([k, v]) => `<div class="dry-stamp-row"><span class="dry-stamp-k">${esc(k)}</span><span class="dry-stamp-v">${esc(v)}</span></div>`).join("")}
            </div>
          </div>
        </main>
      `;
    }
    return `<main class="dry-canvas">${renderOpenSpread(vol, nd)}</main>`;
  }

  // ---------- Event wiring ----------
  function wireEvents() {
    const byId = (id) => document.getElementById(id);

    // Cartridge menu
    byId("btn-cartridge")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const r = e.currentTarget.getBoundingClientRect();
      openMenuAt("cartridge", r.left, r.bottom + 6, [
        {
          label: state.skin === "dark" ? "Dress-up: Solar Alabaster (Light)" : "Dress-up: Orbital Obsidian (Dark)",
          icon: "edit",
          onClick: () => { applySkin(state.skin === "dark" ? "light" : "dark"); render(); showToast(`Wore ${state.skin === "dark" ? "Orbital Obsidian" : "Solar Alabaster"}`); },
        },
        { label: "Keyboard shortcuts", kbd: "?", onClick: showShortcutsModal },
        { sep: true },
        { label: "Restart ROM", onClick: () => window.location.reload() },
      ]);
      e.currentTarget.setAttribute("aria-expanded", String(state.openMenu === "cartridge"));
    });

    // Rail collapse
    byId("btn-rail-toggle")?.addEventListener("click", () => {
      state.railCollapsed = !state.railCollapsed;
      render();
    });

    // Search
    const searchEl = byId("rail-search");
    searchEl?.addEventListener("input", async (e) => {
      const q = e.target.value;
      state.searchQuery = q;
      if (!q.trim()) {
        state.searchHits = null;
        render();
        byId("rail-search")?.focus();
        return;
      }
      const res = await api(`/api/search?q=${encodeURIComponent(q)}`);
      state.searchHits = res.hits || [];
      render();
      const inp = byId("rail-search");
      if (inp) { inp.focus(); inp.setSelectionRange(q.length, q.length); }
    });

    // Active volume card -> return to night view
    byId("btn-active-vol")?.addEventListener("click", () => {
      if (state.viewMode === "shelf") toggleShelf();
    });

    // Night list rows
    document.querySelectorAll(".dry-night-row").forEach((row) => {
      row.addEventListener("click", () => selectNight(row.dataset.nightId));
      row.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const nid = row.dataset.nightId;
        const npath = row.dataset.nightPath;
        openMenuAt("context", e.clientX, e.clientY, [
          { label: "Open night", onClick: () => selectNight(nid) },
          { label: "Cabinet data", icon: "cabinet-info", kbd: "I", onClick: async () => { await selectNight(nid); toggleCabinetPopover(byId("btn-cabinet")); } },
          { label: "Copy path", icon: "copy-path", onClick: () => copyCurrentPath(npath) },
        ]);
      });
    });

    // All volumes shelf toggle
    byId("btn-shelf")?.addEventListener("click", toggleShelf);

    // Clasp pill
    byId("btn-clasp-pill")?.addEventListener("click", () => {
      if (state.status.clasp === "open") lockClasp();
    });

    // Unlatch clasp
    byId("btn-unlatch")?.addEventListener("click", unlatchClasp);

    // Snap paper page toggle
    byId("btn-snap")?.addEventListener("click", () => {
      state.snapOpen = !state.snapOpen;
      render();
    });
    byId("btn-snap-close")?.addEventListener("click", () => { state.snapOpen = false; render(); });
    byId("btn-snap-retake")?.addEventListener("click", () => { state.snapDataUrl = null; state.snapFilename = null; render(); });
    byId("snap-file-input")?.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      state.snapFilename = f.name;
      const reader = new FileReader();
      reader.onload = () => { state.snapDataUrl = reader.result; render(); };
      reader.readAsDataURL(f);
    });
    document.querySelectorAll("input[name='snap-mode']").forEach((r) => {
      r.addEventListener("change", (e) => { state.snapTranscribe = e.target.value === "transcribe"; });
    });
    byId("btn-snap-submit")?.addEventListener("click", async () => {
      if (!state.snapDataUrl) { showToast("Choose a paper page photo first"); return; }
      await apiPost("/api/photo/attach", {
        target: state.nightData.id,
        data_url: state.snapDataUrl,
        filename: state.snapFilename || "paper-page.png",
        transcribe: state.snapTranscribe,
      });
      state.snapOpen = false;
      state.snapDataUrl = null;
      state.snapFilename = null;
      await loadSelectedNight();
      render();
      showToast("Paper page tipped in");
    });

    // Cabinet data popover toggle
    byId("btn-cabinet")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleCabinetPopover(e.currentTarget);
    });

    // Pop out
    byId("btn-pop")?.addEventListener("click", popOutNight);

    // More menu
    byId("btn-more")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const r = e.currentTarget.getBoundingClientRect();
      const clasped = state.status.clasp !== "open";
      const items = [
        { label: "Copy path", icon: "copy-path", onClick: () => copyCurrentPath() },
        { label: "Pop onto desk", icon: "pop", onClick: popOutNight },
      ];
      if (!clasped) {
        items.push({ sep: true }, { label: "Close clasp", icon: "lock", kbd: "Ctrl+L", onClick: lockClasp });
      }
      openMenuAt("more", r.right - 210, r.bottom + 6, items);
      e.currentTarget.setAttribute("aria-expanded", String(state.openMenu === "more"));
    });

    // Prompt inline edit & undo
    byId("prompt-display")?.addEventListener("click", () => { state.promptEditing = true; render(); byId("prompt-edit-input")?.focus(); });
    byId("btn-prompt-cancel")?.addEventListener("click", () => { state.promptEditing = false; render(); });
    byId("btn-prompt-save")?.addEventListener("click", async () => {
      const txt = (byId("prompt-edit-input")?.value || "").trim();
      if (!txt) return;
      await apiPost("/api/prompt/set", { date: state.nightData.date, text: txt, replace: true });
      state.promptEditing = false;
      await loadSelectedNight();
      render();
      showToast("Moon prompt saved");
    });
    byId("btn-prompt-undo")?.addEventListener("click", async () => {
      await apiPost("/api/prompt/undo", { date: state.nightData.date });
      await loadSelectedNight();
      render();
      showToast("Restored previous Moon prompt");
    });

    // Entry autosave + EDITING flag
    const entryEl = byId("entry-textarea");
    if (entryEl && !entryEl.__dryEntryWired) {
      entryEl.__dryEntryWired = true;
      entryEl.addEventListener("focus", () => {
        if (restoringEntryFocus) return;
        apiPost("/api/editing", { editing: true, night_id: state.nightData.id }).catch(() => {});
      });
      entryEl.addEventListener("blur", () => {
        apiPost("/api/editing", { editing: false, night_id: null }).catch(() => {});
      });
      entryEl.addEventListener("input", () => {
        const wcEl = byId("word-count");
        if (wcEl) wcEl.textContent = String(wordCount(entryEl.value));
        if (state.conflict && state.conflict.id === nightKey(state.nightData)) {
          state.conflict.mine = entryEl.value;
          reportDirty();
          return;
        }
        markEntryDirty(entryEl.value);
      });
      entryEl.addEventListener("blur", () => { flushSave(); });
    }

    byId("btn-photo-prev")?.addEventListener("click", () => { state.photoIndex = Math.max(0, (state.photoIndex || 0) - 1); state.transcriptionEditing = false; render(); });
    byId("btn-photo-next")?.addEventListener("click", () => { const n = (state.nightData.photos || []).length; state.photoIndex = Math.min(n - 1, (state.photoIndex || 0) + 1); state.transcriptionEditing = false; render(); });

    // Transcription controls
    byId("btn-transcribe")?.addEventListener("click", async () => {
      const ph = state.nightData.photos[state.nightData.photos.length - 1];
      if (ph && ph.transcription_state === "photo_only") {
        await apiPost("/api/transcribe", { target: state.nightData.id, text: "" });
        await loadSelectedNight();
      }
      state.transcriptionEditing = true;
      render();
      byId("transcribe-edit-input")?.focus();
    });
    byId("btn-tr-open-edit")?.addEventListener("click", () => { state.transcriptionEditing = true; render(); byId("transcribe-edit-input")?.focus(); });
    byId("btn-tr-cancel")?.addEventListener("click", () => { state.transcriptionEditing = false; render(); });
    byId("btn-tr-draft")?.addEventListener("click", async () => {
      const txt = byId("transcribe-edit-input")?.value || "";
      await apiPost("/api/transcribe", { target: state.nightData.id, text: txt, verify: false });
      state.transcriptionEditing = false;
      await loadSelectedNight();
      render();
      showToast("Draft transcription saved");
    });
    byId("btn-tr-verify")?.addEventListener("click", async () => {
      const txt = byId("transcribe-edit-input")?.value || "";
      await apiPost("/api/transcribe", { target: state.nightData.id, text: txt, verify: true });
      state.transcriptionEditing = false;
      await loadSelectedNight();
      render();
      showToast("Transcription marked verified");
    });

    byId("btn-conflict-mine")?.addEventListener("click", () => resolveConflict("mine"));
    byId("btn-conflict-theirs")?.addEventListener("click", () => resolveConflict("theirs"));
    byId("btn-conflict-both")?.addEventListener("click", () => resolveConflict("both"));

    // Spread right-click menu
    byId("dry-spread-area")?.addEventListener("contextmenu", (e) => {
      if (e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT") return;
      e.preventDefault();
      const ph = state.nightData && state.nightData.photos && state.nightData.photos[state.nightData.photos.length - 1];
      const items = [
        { label: "Snap paper page", icon: "camera", kbd: "P", onClick: () => { state.snapOpen = true; render(); } },
      ];
      if (ph && ph.transcription_state !== "verified") {
        items.push({ label: "Type transcription", icon: "edit", onClick: () => { state.transcriptionEditing = true; render(); } });
      }
      const volNow = activeVolume();
      if (!volNow || volNow.live) {
        items.push({ label: "Edit Moon prompt", icon: "edit", onClick: () => { state.promptEditing = true; render(); byId("prompt-edit-input")?.focus(); } });
        if ((state.nightData && state.nightData.prompt_history_count || 0) > 0) {
          items.push({ label: "Undo prompt change", icon: "undo", onClick: async () => {
            await apiPost("/api/prompt/undo", { date: state.nightData.date });
            await refreshNightKeepingText();
            showToast("Restored previous Moon prompt");
          } });
        }
      }
      items.push(
        { label: "Cabinet data", icon: "cabinet-info", kbd: "I", onClick: () => toggleCabinetPopover(byId("btn-cabinet")) },
        { label: "Pop", icon: "pop", onClick: popOutNight },
        { label: "Copy path", icon: "copy-path", onClick: () => copyCurrentPath() },
        { sep: true },
        { label: "Close clasp", icon: "lock", kbd: "Ctrl+L", onClick: lockClasp }
      );
      openMenuAt("context", e.clientX, e.clientY, items);
    });

    // Shelf: Add volume inline form
    byId("btn-add-vol-toggle")?.addEventListener("click", () => { state.addVolOpen = !state.addVolOpen; render(); });
    byId("btn-add-vol-cancel")?.addEventListener("click", () => { state.addVolOpen = false; render(); });
    byId("btn-add-vol-save")?.addEventListener("click", async () => {
      const title = (byId("new-vol-title")?.value || "").trim();
      if (!title) { showToast("Enter a volume title"); return; }
      await apiPost("/api/volume/create", {
        title,
        era: byId("new-vol-era")?.value || "",
        from: byId("new-vol-from")?.value || "",
        to: byId("new-vol-to")?.value || "",
        cover: byId("new-vol-cover")?.value || "sage-linen",
      });
      state.addVolOpen = false;
      await loadAll(true);
      state.viewMode = "shelf";
      render();
      scrollShelfToLive();
      showToast(`Added volume "${title}"`);
    });

    // Shelf volume books click & right-click
    document.querySelectorAll(".dry-vol-book").forEach((bk) => {
      const vid = bk.dataset.volId;
      const vpath = bk.dataset.volPath;
      bk.addEventListener("click", () => selectVolume(vid));
      bk.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const vol = state.volumes.find((v) => v.id === vid);
        if (!vol) return;
        const items = [
          { label: "Open volume", onClick: () => selectVolume(vid) },
          { label: "Rename volume", icon: "rename", onClick: () => showRenameVolumeModal(vol) },
          { label: "Copy path", icon: "copy-path", onClick: () => copyCurrentPath(vpath) },
        ];
        if (!vol.live) {
          items.push(
            { sep: true },
            {
              label: "Move to trash",
              icon: "trash",
              danger: true,
              onClick: () => showConfirmModal(
                `Move "${vol.title}" to trash?`,
                "This moves the volume into roseDIARY's recoverable _trash folder.",
                "Move to trash",
                async () => {
                  await apiPost("/api/volume/trash", { volume: vol.id });
                  await loadAll(true);
                  state.viewMode = "shelf";
                  render();
                  showToast(`Moved "${vol.title}" to trash`);
                },
                true
              ),
            }
          );
        }
        openMenuAt("context", e.clientX, e.clientY, items);
      });
    });

    // Back-catalog Import paper page inline form
    byId("btn-import-page")?.addEventListener("click", () => { state.importPageOpen = !state.importPageOpen; render(); });
    byId("btn-import-close")?.addEventListener("click", () => { state.importPageOpen = false; render(); });
    byId("import-file")?.addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      state.importFilename = f.name;
      const reader = new FileReader();
      reader.onload = () => { state.importDataUrl = reader.result; };
      reader.readAsDataURL(f);
    });
    byId("btn-import-submit")?.addEventListener("click", async () => {
      if (!state.importDataUrl) { showToast("Choose a paper page photo first"); return; }
      const vol = activeVolume();
      const res = await apiPost("/api/volume/import-page", {
        volume: vol.id,
        date: byId("import-date")?.value || state.status.tonight,
        data_url: state.importDataUrl,
        filename: state.importFilename || "journal-page.png",
        transcribe: Boolean(byId("import-transcribe")?.checked),
      });
      state.importPageOpen = false;
      state.importDataUrl = null;
      state.importFilename = null;
      await loadVolumeNights(vol.id);
      await selectNight(res.page_id);
      showToast("Paper page imported");
    });
  }

  // ---------- Global listeners: click outside, custom tooltips, keyboard shortcuts, host messages ----------
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".rw-menu") && !e.target.closest(".dry-popover")) {
      closeMenus();
    }
  });

  // Custom data-tip tooltips (zero native title attributes)
  const tipEl = document.getElementById("rw-tooltip");
  document.addEventListener("pointerover", (e) => {
    const t = e.target.closest("[data-tip]");
    if (!t || !tipEl) return;
    tipEl.textContent = t.getAttribute("data-tip");
    tipEl.hidden = false;
    const r = t.getBoundingClientRect();
    const tr = tipEl.getBoundingClientRect();
    tipEl.style.left = Math.max(8, Math.min(window.innerWidth - tr.width - 8, r.left + r.width / 2 - tr.width / 2)) + "px";
    tipEl.style.top = (r.bottom + 7 + tr.height > window.innerHeight ? r.top - tr.height - 7 : r.bottom + 7) + "px";
  });
  document.addEventListener("pointerout", (e) => {
    if (e.target.closest("[data-tip]") && tipEl) tipEl.hidden = true;
  });

  // Keyboard shortcuts (§9.1)
  document.addEventListener("keydown", async (e) => {
    const inField = e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT";
    const mod = e.metaKey || e.ctrlKey;

    if (e.key === "Escape") {
      // Esc closes open menu/popover/inline sheet/modal; NEVER closes the clasp
      closeMenus();
      closeModal();
      if (state.snapOpen || state.addVolOpen || state.importPageOpen || state.promptEditing || state.transcriptionEditing) {
        state.snapOpen = false;
        state.addVolOpen = false;
        state.importPageOpen = false;
        state.promptEditing = false;
        state.transcriptionEditing = false;
        render();
      }
      return;
    }

    if (mod && e.key.toLowerCase() === "l") {
      e.preventDefault();
      if (state.status && state.status.clasp === "open") lockClasp();
      return;
    }
    if (mod && e.key.toLowerCase() === "f") {
      e.preventDefault();
      if (state.railCollapsed) { state.railCollapsed = false; render(); }
      document.getElementById("rail-search")?.focus();
      return;
    }
    if (mod && e.key.toLowerCase() === "z" && !inField) {
      if (state.status && state.status.clasp === "open" && state.nightData && state.nightData.prompt_history_count > 0) {
        e.preventDefault();
        await apiPost("/api/prompt/undo", { date: state.nightData.date });
        await loadSelectedNight();
        render();
        showToast("Restored previous Moon prompt");
      }
      return;
    }
    if (inField) return;

    if (e.key === "?") { showShortcutsModal(); return; }
    if (e.key.toLowerCase() === "t") { selectNight(state.status.tonight); return; }
    if (e.key.toLowerCase() === "s") { toggleShelf(); return; }
    if (e.key.toLowerCase() === "p" && state.status.clasp === "open" && state.viewMode === "night") {
      state.snapOpen = !state.snapOpen; render(); return;
    }
    if (e.key.toLowerCase() === "i" && state.viewMode === "night") {
      toggleCabinetPopover(document.getElementById("btn-cabinet")); return;
    }
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      if (!state.nights.length || !state.nightData) return;
      const idx = state.nights.findIndex((n) => n.id === state.nightData.id);
      if (idx === -1) return;
      const next = e.key === "ArrowLeft" ? idx - 1 : idx + 1;
      if (next >= 0 && next < state.nights.length) selectNight(state.nights[next].id);
    }
  });

  // Host postMessage listener (skin & open-path)
  window.addEventListener("message", (ev) => {
    const d = ev.data;
    if (!d || typeof d !== "object") return;
    if (d.desk === "cc.srf" && (d.t === "skin" || d.t === "mindset")) {
      let id;
      if (d.skin && typeof d.skin === "object") {
        const scheme = String(d.skin.scheme || "").toLowerCase();
        id = (scheme === "light" || scheme === "dark")
          ? scheme
          : String([d.skin.code, d.skin.name, d.skin.label].filter(Boolean).join(" ")).toLowerCase();
        if (id.includes("cc.dxl")) id = "light";
        else if (id.includes("cc.dex")) id = "dark";
      } else {
        id = String(d.id || d.skin || "").toLowerCase();
      }
      if (id.includes("alabaster") || id.includes("light")) applySkin("light");
      else if (id.includes("obsidian") || id.includes("dark")) applySkin("dark");
    }
  });

  function toastFromStatus(st) {
    const lt = st.last_toast;
    if (!lt) return;
    const undoCb = lt.action === "prompt_undo"
      ? async () => { await apiPost("/api/prompt/undo", { date: lt.date }); await refreshNightKeepingText(); showToast("Restored previous Moon prompt"); }
      : lt.action === "view_undo" && lt.prev
        ? async () => {
            if (lt.prev.mode === "shelf") {
              saveBeforeNavigation().then((ok) => { if (ok) { state.viewMode = "shelf"; render(); } });
            }
            else if (lt.prev.target) { await selectNight(lt.prev.target); }
          }
        : null;
    showToast(lt.message, "info", undoCb);
  }

  // Reload the open night from disk without losing words typed in this window or the cursor.
  async function refreshNightKeepingText() {
    if (!state.status || state.status.clasp !== "open" || state.viewMode !== "night") return;
    if (state.promptEditing) return; // don't disturb an open prompt edit
    const target = state.selectedTarget || "today";
    const before = nightKey(state.nightData);
    try {
      const res = await api("/api/night?target=" + encodeURIComponent(target));
      if (res.clasped) return;
      if (!state.status || state.status.clasp !== "open" || state.viewMode !== "night" ||
          state.promptEditing || (state.selectedTarget || "today") !== target ||
          nightKey(state.nightData) !== before) return;
      const nd = res.night;
      const key = nightKey(nd);
      captureUnsavedEntry();
      const dirtyHere = Boolean(state.draft && state.draft.dirty && state.draft.id === key);
      // A refresh can return a snapshot taken before this window's latest save.
      const draftRev = state.draft && state.draft.id === key ? Number(state.draft.baseRev || 0) : 0;
      if (state.nightData && before === key && Number(nd.entry_rev || 0) < draftRev) {
        nd.entry = state.nightData.entry;
        nd.entry_rev = draftRev;
      }
      state.nightData = nd;
      if (!dirtyHere && !(state.conflict && state.conflict.id === key)) {
        state.draft = { id: key, target: nd.id || state.selectedTarget, text: nd.entry || "", baseRev: nd.entry_rev || 0, dirty: false, claspedRefusal: false };
      }
      render();
      const ss = document.getElementById("save-status");
      if (ss && dirtyHere) ss.textContent = state.saveStatus;
    } catch (_) {}
  }

  // Poll for Drive view commands, prompt toasts, content changes, and server-side 10-min auto-lock
  setInterval(async () => {
    let st;
    try {
      st = await api("/api/status");
    } catch (_) {
      // Server unreachable: keep the page and any unsaved words exactly as they are.
      if (!state.offline) {
        state.offline = true;
        if (state.draft && state.draft.dirty) setSaveStatus("Not saved · retrying", "warn");
        refreshBanners();
      }
      return;
    }
    const wasOffline = state.offline;
    state.offline = false;
    const prevClasp = state.status && state.status.clasp;
    state.status = st;
    if (state.lastContentSeq === null) state.lastContentSeq = st.content_seq;
    if (prevClasp === "open" && st.clasp !== "open") {
      // Auto-locked or locked via dry lock. Save first; if that fails, hold the words in memory.
      const t = currentEntryText();
      if (state.draft && state.draft.dirty && t !== null) state.draft.text = t;
      await flushBeforeLock();
      if (state.draft && state.draft.dirty && t !== null) state.draft.text = t;
      await loadSelectedNight();
      render();
      refreshBanners();
      reportDirty();
      showToast(state.draft && state.draft.dirty ? "Diary re-clasped · unsaved words are held in this window" : "Diary re-clasped");
      return;
    }
    if (prevClasp && prevClasp !== "open" && st.clasp === "open") {
      await loadSelectedNight();
      render();
      if (state.draft && state.draft.dirty) await flushSave();
      refreshBanners();
    }
    if (wasOffline && state.draft && state.draft.dirty && st.clasp === "open") {
      await flushSave();
    }
    if (wasOffline) refreshBanners();
    if ((st.view_seq || 0) > state.lastViewSeq) {
      state.lastViewSeq = st.view_seq;
      if (!(await saveBeforeNavigation())) return;
      const v = st.active_view || {};
      if (v.mode === "shelf") {
        state.viewMode = "shelf";
        render();
        scrollShelfToLive();
      } else if (v.mode === "volume" && v.volume) {
        await selectVolume(v.volume);
      } else if (v.mode === "night" && v.target) {
        await selectNight(v.target);
      } else {
        await loadSelectedNight();
        render();
      }
      if (st.last_toast && st.last_toast.seq === st.view_seq && !st.last_toast.toast_seq) toastFromStatus(st);
    }
    const tseq = st.toast_seq || 0;
    if (tseq > (state.lastToastSeq || 0)) {
      state.lastToastSeq = tseq;
      if (st.last_toast && st.last_toast.toast_seq === tseq) toastFromStatus(st);
    }
    if (st.content_seq && st.content_seq !== state.lastContentSeq) {
      state.lastContentSeq = st.content_seq;
      if (st.clasp === "open") await refreshNightKeepingText();
    }
  }, 2500);

  // Flush unsaved words when the page is hidden, closed, or reloaded.
  window.addEventListener("pagehide", flushOnLeave);
  window.addEventListener("beforeunload", (ev) => {
    if (!hasUnsaved()) return;
    captureUnsavedEntry();
    flushOnLeave();
    ev.preventDefault();
    ev.returnValue = "";
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushOnLeave();
  });
  window.addEventListener("message", (ev) => {
    const d = ev.data;
    if (!d || typeof d !== "object") return;
    if (d.desk === "cc.srf" && d.t === "query-dirty") {
      try {
        ev.source.postMessage({ desk: "cc.srf", t: "dirty-state", query_id: d.query_id, dirty: hasUnsaved() }, "*");
      } catch (_) {}
    }
  });

  loadAll(false);
})();
