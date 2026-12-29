/* VeriTextAI dashboard. Render all untrusted values with textContent. */
"use strict";
document.addEventListener("DOMContentLoaded", () => {
  const $ = id => document.getElementById(id);
  const tabs = [...document.querySelectorAll(".nav-tab")];
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let selectedFiles = [], mode = "file", result = null, scanning = false, lastFocus = null;

  const show = (el, visible) => el.classList.toggle("hidden", !visible);
  const set = (id, text) => { $(id).textContent = text; };
  const pct = n => n == null ? "—" : n + "%";
  const readable = bytes => bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + " MB" : (bytes / 1024).toFixed(1) + " KB";
  const when = t => new Date(t).toLocaleString();
  const make = (tag, value, css) => {
    const el = document.createElement(tag);
    if (css) el.className = css;
    if (value != null) el.textContent = value;
    return el;
  };
  const error = err => alert(err.message || "Request failed.");

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options, credentials: "same-origin",
      headers: {"X-CSRF-Token": csrf, ...(options.headers || {})}
    });
    if (response.status === 401) {
      window.location.assign("/login");
      throw new Error("Session expired. Please sign in again.");
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new Error(data?.error || "Request failed (" + response.status + ").");
    return data;
  }

  function switchTab(name) {
    tabs.forEach(tab => tab.classList.toggle("active", tab.dataset.tab === name));
    document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === name + "-tab"));
    if (name === "repository") loadLibrary();
    if (name === "history") { show($("batch-list"), false); loadHistory(); }
  }
  tabs.forEach(tab => tab.addEventListener("click", () => {
    if (!tab.disabled) switchTab(tab.dataset.tab);
  }));
  $("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    $("theme-toggle").querySelector("i").className = next === "dark" ? "fa-solid fa-moon" : "fa-solid fa-sun";
    try { localStorage.setItem("veritext-theme", next); } catch (_) {}
  });
  try {
    if (localStorage.getItem("veritext-theme") === "light") {
      document.documentElement.dataset.theme = "light";
      $("theme-toggle").querySelector("i").className = "fa-solid fa-sun";
    }
  } catch (_) {}

  function inputMode(next) {
    mode = next;
    $("btn-mode-file").classList.toggle("active", next === "file");
    $("btn-mode-text").classList.toggle("active", next === "text");
    show($("dropzone-area"), next === "file");
    show($("ocr-settings"), next === "file");
    show($("text-area-container"), next === "text");
    if (next === "text") $("text-input").focus();
  }
  $("btn-mode-file").onclick = () => inputMode("file");
  $("btn-mode-text").onclick = () => inputMode("text");
  $("btn-browse-file").onclick = () => $("file-input").click();
  function checkFile(file) {
    if (!file || !/\.(txt|pdf|docx|png|jpe?g)$/i.test(file.name)) throw new Error("Select a TXT, PDF, DOCX, PNG or JPEG file.");
    if (!file.size || file.size > 16 * 1024 * 1024 - 1024) throw new Error("File is empty or too large (16 MB request limit).");
  }
  function chooseFile(files) {
    try {
      const items = Array.from(files);
      if (items.length > 5) throw new Error("Choose up to five files.");
      items.forEach(checkFile);
      selectedFiles = items;
      const file = {name:items.map(item => item.name).join(", "), size:items.reduce((sum,item)=>sum+item.size,0)};
      set("preview-filename", file.name); set("preview-filesize", readable(file.size));
      show($("file-preview"), true); show($("dropzone-area").querySelector(".dropzone-content"), false);
    } catch (err) { error(err); }
  }
  $("file-input").onchange = () => { if ($("file-input").files.length) chooseFile($("file-input").files); };
  $("btn-remove-file").onclick = () => {
    selectedFiles = []; $("file-input").value = "";
    show($("file-preview"), false); show($("dropzone-area").querySelector(".dropzone-content"), true);
  };
  ["dragenter", "dragover", "dragleave", "drop"].forEach(name => $("dropzone-area").addEventListener(name, event => {
    event.preventDefault(); event.stopPropagation();
    $("dropzone-area").classList.toggle("dragover", name === "dragenter" || name === "dragover");
    if (name === "drop" && event.dataTransfer.files.length) chooseFile(event.dataTransfer.files);
  }));
  $("text-input").oninput = () => {
    const text = $("text-input").value.trim();
    set("word-count-badge", (text ? text.split(/\s+/).length : 0) + " words");
    set("char-count-badge", text.length + " chars");
  };
  function constrainThresholds() {
    const exact = Number($("range-exact").value);
    $("range-paraphrase").max = Math.min(85, exact - 1);
    if (Number($("range-paraphrase").value) >= exact) $("range-paraphrase").value = exact - 1;
    $("range-fallback").max = Math.min(75, exact - 1);
    if (Number($("range-fallback").value) >= exact) $("range-fallback").value = exact - 1;
    set("fallback-val", $("range-fallback").value + "%");
    set("exact-val", exact + "%");
    set("paraphrase-val", $("range-paraphrase").value + "%");
  }
  $("range-exact").oninput = $("range-paraphrase").oninput = $("range-fallback").oninput = constrainThresholds;
  constrainThresholds();
  $("btn-load-sample").onclick = () => {
    inputMode("text");
    $("text-input").value = "Artificial Intelligence (AI) is a multidisciplinary field of computer science focused on building smart machines capable of performing tasks that typically require human intelligence. Machine Learning (ML) is a subset of AI that provides systems the ability to automatically learn and improve from experience without being explicitly programmed. Deep Learning relies on artificial neural networks with multiple layers to model complex patterns in large datasets.";
    $("text-input").oninput();
  };

  $("btn-run-check").onclick = async () => {
    if (scanning) return;
    try {
      const data = new FormData();
      if (mode === "file") { checkFile(selectedFiles[0]); data.append("ocr_language", $("ocr-language").value); }
      else {
        const text = $("text-input").value.trim();
        if (!text) throw new Error("Paste text to analyze.");
        data.append("text", text);
      }
      const local = $("chk-local").checked, web = $("chk-web").checked;
      if (!local && !web) throw new Error("Select at least one source.");
      if (web && !confirm("Online search sends selected phrases from your text to Mwmbl, DuckDuckGo, Brave, Yahoo, Wikipedia and Crossref. Continue?")) return;
      data.append("check_local", String(local)); data.append("check_web", String(web));
      data.append("exact_threshold", $("range-exact").value);
      data.append("paraphrase_threshold", $("range-paraphrase").value);
      data.append("fallback_threshold", $("range-fallback").value);
      scanning = true; $("btn-run-check").disabled = true;
      $("tab-results-btn").disabled = false; switchTab("results");
      show($("loading-overlay"), true); show($("results-content"), false);
      const files = mode === "file" ? selectedFiles : [null];
      const list = $("batch-list");
      list.replaceChildren();
      show(list, files.length > 1);
      data.append("background", "true");
      result = null;
      for (const [index, file] of files.entries()) {
        set("loading-status-text", "Analyzing " + (index + 1) + " of " + files.length);
        if (file) data.set("file", file);
        try {
          let output = await api("/api/check", {method:"POST", body:data});
          const ticket = output.ticket;
          if (ticket) {
            do {
              await new Promise(resolve => setTimeout(resolve, 2200));
              output = await api("/api/jobs/" + encodeURIComponent(ticket));
            } while (output.pending);
          }
          const entry = make("button", output.filename + " · " + pct(output.overall_score), "btn btn-secondary");
          entry.onclick = () => { result = output; render(output); };
          list.append(entry);
          result = output;
        } catch (failure) {
          if (files.length === 1) throw failure;
          list.append(make("p", file.name + " · " + failure.message));
        }
      }
      if (result) render(result);
    } catch (err) {
      error(err); switchTab("checker");
      $("tab-results-btn").disabled = !result;
    } finally {
      scanning = false; $("btn-run-check").disabled = false;
      show($("loading-overlay"), false); show($("results-content"), !!result);
    }
  };

  function render(data) {
    set("res-doc-filename", data.filename);
    set("res-doc-timestamp", when(data.timestamp));
    set("res-doc-speed", data.processing_time_sec + "s · " + data.word_count + " words");
    set("res-score-overall", pct(data.overall_score));
    const fill = $("gauge-fill");
    const circumference = 408.4;
    fill.style.strokeDasharray = String(circumference);
    fill.style.strokeDashoffset = String(circumference * (1 - (data.overall_score || 0) / 100));
    fill.style.stroke = data.overall_score == null ? "var(--text-muted)" : data.overall_score >= 40 ? "var(--danger-red)" : data.overall_score >= 15 ? "var(--warning-amber)" : "var(--success-green)";
    const assessed = data.overall_score != null;
    [["exact",data.exact_match_percent,data.exact_count],["para",data.paraphrased_percent,data.paraphrase_count],["unique",data.unique_percent,data.unique_count]].forEach(([key, value, count]) => {
      set("res-" + key + "-pct", pct(value)); set("res-" + key + "-count", assessed ? count + " chunks" : "Not assessed");
    });
    const engine = data.engine === "hybrid" ? "Semantic + lexical model" : data.engine === "tfidf" ? "TF-IDF lexical fallback (paraphrase detection limited)" : "No comparison";
    let message = data.analysis_status === "insufficient_sources" ? "No usable reference sources. Originality cannot be assessed." : engine + " · " + data.reference_sentences + " reference chunks compared.";
    if (data.model) message += " Encoder: " + data.model + ".";
    if (data.documents_compared != null) message += " Documents compared: " + data.documents_compared + " of " + data.reference_count + ".";
    const hints = data.sentence_results.filter(item => item.citation_hint).length;
    if (hints) message += " " + hints + " possible citation(s) marked [cite]. Verify attribution manually. Scores include these chunks.";
    if (data.references_truncated) message += " Reference limit reached; results cover only part of the library.";
    if (data.web_coverage.status !== "disabled") message += " Web: " + data.web_coverage.pages + " sources (" + data.web_coverage.snippets + " include snippets). " + (data.web_coverage.note || "Coverage is limited.");
    message += " " + data.disclaimer + " Detected text share is the word share of flagged chunks, not a probability.";
    set("analysis-notice", message);
    set("legend-exact", "Verbatim / near-copy (lexical ≥" + data.thresholds.near_copy + "%)");
    const threshold = data.thresholds.active_similarity ?? data.thresholds.paraphrase;
    set("legend-para", (data.engine === "tfidf" ? "Possible lexical similarity" : "Possible paraphrase / similarity") + " (≥" + threshold + "%)");
    $("sentence-highlight-box").replaceChildren();
    data.sentence_results.forEach(s => {
      const flagged = s.status === "exact" || s.status === "paraphrased";
      const el = make(flagged ? "button" : "span", s.text + (s.citation_hint ? " [cite] " : " "), "sent-highlight " + s.status);
      if (flagged) { el.type = "button"; el.title = s.match_kind.replaceAll("_", " ") + " · " + pct(s.similarity); el.onclick = () => openInspector(s); }
      $("sentence-highlight-box").append(el, document.createTextNode(" "));
    });
    set("source-count-num", data.sources_summary.length);
    $("sources-list").replaceChildren();
    if (!data.sources_summary.length) $("sources-list").append(make("p", assessed ? "No matches above the thresholds in the sources checked." : "No sources were available for comparison.", "section-desc"));
    data.sources_summary.forEach(src => {
      const card = make("div", null, "source-card");
      card.append(make("strong", src.name), make("p", src.doc_type + " · " + src.coverage.replaceAll("_", " ")),
                  make("div", "Highest match: " + pct(src.highest_sim) + " · " + src.match_count + " chunks", "source-meta-row"));
      const bg = make("div", null, "sim-bar-bg"), bar = make("div", null, "sim-bar-fill");
      bar.style.width = Math.max(0, Math.min(100, Number(src.highest_sim))) + "%"; bg.append(bar); card.append(bg);
      $("sources-list").append(card);
    });
  }

  function openInspector(s) {
    lastFocus = document.activeElement;
    set("modal-query-text", s.text); set("modal-source-text", s.matched_sentence);
    set("modal-match-badge", s.match_kind.replaceAll("_", " ") + " (" + pct(s.similarity) + ")");
    set("modal-source-name", s.matched_source + " · " + s.source_coverage.replaceAll("_", " "));
    const link = $("modal-source-url");
    link.removeAttribute("href"); show(link, false);
    try { const url = new URL(s.matched_url); if (url.protocol === "https:") { link.href = url.href; show(link, true); } } catch (_) {}
    show($("inspector-modal"), true); $("btn-close-modal").focus();
  }
  function closeInspector() { show($("inspector-modal"), false); lastFocus?.focus(); }
  $("btn-close-modal").onclick = closeInspector;
  $("inspector-modal").onclick = e => { if (e.target === $("inspector-modal")) closeInspector(); };
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("inspector-modal").classList.contains("hidden")) closeInspector(); });
  $("btn-new-scan").onclick = () => switchTab("checker");

  function download(fmt) {
    if (result) window.location.assign("/api/scans/" + encodeURIComponent(result.scan_id) + "/report/" + fmt);
  }
  $("btn-export-report").onclick = () => download("html");
  $("btn-export-pdf").onclick = () => download("pdf");

  function tableRow(tbody, values) {
    const tr = document.createElement("tr");
    values.forEach(value => { const td = document.createElement("td"); value instanceof Node ? td.append(value) : td.textContent = value; tr.append(td); });
    tbody.append(tr);
  }
  function action(name, handler, danger = false) {
    const b = make("button", name, "btn btn-sm " + (danger ? "btn-outline-danger" : "btn-secondary"));
    b.onclick = handler; return b;
  }
  $("btn-upload-repo").onclick = () => $("repo-file-input").click();
  $("repo-file-input").onchange = async () => {
    try {
      const file = $("repo-file-input").files[0]; checkFile(file);
      const data = new FormData(); data.append("file", file);
      await api("/api/repository/upload", {method:"POST", body:data}); await loadLibrary();
    } catch (err) { error(err); } finally { $("repo-file-input").value = ""; }
  };
  async function loadLibrary() {
    try {
      const data = await api("/api/repository");
      set("repo-total-files", data.stats.total_files);
      set("repo-total-sentences", data.stats.total_sentences);
      set("repo-total-size", data.stats.total_size_mb + " MB");
      const body = $("repo-table-body"); body.replaceChildren();
      data.files.forEach(f => tableRow(body, [f.filename, f.word_count, f.sentence_count, readable(f.size_bytes), when(f.added_at * 1000),
        action("Delete", async () => {
          if (!confirm("Delete this reference document from your private library?")) return;
          try { await api("/api/repository/" + encodeURIComponent(f.id), {method:"DELETE"}); await loadLibrary(); } catch (err) { error(err); }
        }, true)]));
      if (!data.files.length) tableRow(body, ["No reference documents yet.", "", "", "", "", ""]);
    } catch (err) { error(err); }
  }
  async function loadHistory() {
    try {
      const data = await api("/api/history");
      const body = $("history-table-body"); body.replaceChildren();
      data.forEach(s => tableRow(body, [s.scan_id.slice(0, 8), s.filename, pct(s.overall_score), pct(s.exact_match_percent),
        pct(s.paraphrased_percent), pct(s.unique_percent), s.top_source, when(s.timestamp), action("View", async () => {
          try { result = await api("/api/scans/" + encodeURIComponent(s.scan_id)); render(result); $("tab-results-btn").disabled = false;
            show($("loading-overlay"), false); show($("results-content"), true); switchTab("results"); } catch (err) { error(err); }
        })]));
      if (!data.length) tableRow(body, ["No scans yet.", "", "", "", "", "", "", "", ""]);
    } catch (err) { error(err); }
  }
  $("btn-clear-history").onclick = async () => {
    if (!confirm("Delete all your saved scan results and reports?")) return;
    try { await api("/api/history", {method:"DELETE"}); result = null; $("tab-results-btn").disabled = true; await loadHistory(); } catch (err) { error(err); }
  };
});
