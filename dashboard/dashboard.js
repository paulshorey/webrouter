(() => {
  "use strict";

  const statusNames = {
    reported_compromise: "Reported compromise",
    reported_exploitation: "Reported exploitation",
    observed_exploitation: "Observed exploitation",
    reported_attempt: "Reported attempt",
    incident_reported: "Incident reported",
    unverified: "Unverified",
  };
  const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
  const runFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const get = (id) => document.getElementById(id);
  const control = {
    snapshot: get("snapshot"), search: get("search"), status: get("status"),
    file: get("import-file"), importButton: get("import-button"),
  };
  let reports = [];
  let active = null;

  function make(tag, classes, text) {
    const node = document.createElement(tag);
    if (classes) node.className = classes;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function list(value) {
    return Array.isArray(value) ? value : [];
  }

  function objectEntries(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? Object.entries(value) : [];
  }

  function isReport(report) {
    const start = Date.parse(report?.window?.start);
    const end = Date.parse(report?.window?.end);
    return Number.isFinite(start) && Number.isFinite(end) && start <= end
      && Array.isArray(report.incidents)
      && report.incidents.every((row) => typeof row?.headline === "string"
        && Number.isSafeInteger(row.coverage_score) && row.coverage_score >= 0);
  }

  function reportId(report) {
    return `${Date.parse(report.window.start)}–${Date.parse(report.window.end)}`;
  }

  function orderEvents(incidents) {
    return [...incidents].sort((a, b) => b.coverage_score - a.coverage_score
      || ((Date.parse(b.latest_source_date) || 0) - (Date.parse(a.latest_source_date) || 0))
      || a.headline.localeCompare(b.headline));
  }

  function statusLabel(id) {
    return Object.hasOwn(statusNames, id) ? statusNames[id] : String(id).replaceAll("_", " ");
  }

  function externalLink(text, rawUrl) {
    try {
      const url = new URL(rawUrl);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
        return make("span", "", text);
      }
      const link = make("a", "", text);
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    } catch {
      return make("span", "", text);
    }
  }

  function dateText(value) {
    const date = Date.parse(value);
    return Number.isFinite(date) ? dateFormat.format(date) : "";
  }

  function sourceDateText(article) {
    return ["notice_date", "search_date"].includes(article.date_kind) && typeof article.date === "string"
      ? article.date.slice(0, 10) : dateText(article.date);
  }

  function sourceRow(article, credited) {
    const row = make("li");
    const routes = list(article.discovered_via).length ? article.discovered_via : [article.route];
    const meta = [article.publisher, sourceDateText(article), ...routes].filter(Boolean);
    if (credited?.has(article.publisher_id)) meta.push("Credited publisher");
    row.append(externalLink(article.title || article.publisher || "Source", article.url));
    if (meta.length) row.append(make("span", "evidence-meta", meta.join(" · ")));
    if (article.target_url && article.target_url !== article.url) {
      const linked = make("span", "evidence-meta");
      linked.append(externalLink("Linked source", article.target_url));
      row.append(linked);
    }
    for (const url of list(article.other_urls)) {
      const linked = make("span", "evidence-meta");
      linked.append(externalLink("Another post", url));
      row.append(linked);
    }
    return row;
  }

  function incidentRow(incident, maxScore) {
    const item = make("details", "incident");
    const summary = make("summary");
    const title = make("span", "incident-title");
    const caret = make("span", "chevron");
    caret.setAttribute("aria-hidden", "true");
    const titleText = make("span");
    titleText.append(make("strong", "", incident.headline));
    const articles = list(incident.articles).filter(Boolean);
    const latest = articles.at(-1);
    const date = latest && latest.date === incident.latest_source_date
      ? sourceDateText(latest) : dateText(incident.latest_source_date);
    if (date) titleText.append(make("small", "", date));
    title.append(caret, titleText);

    const outcomes = make("span", "outcomes");
    for (const status of list(incident.statuses)) {
      const chip = make("span", "status", statusLabel(status));
      chip.dataset.status = status;
      outcomes.append(chip);
    }

    const score = make("span", "coverage-score");
    score.append(make("span", "coverage-number", incident.coverage_score));
    const track = make("span", "coverage-track");
    track.setAttribute("aria-hidden", "true");
    const fill = make("span", "coverage-fill");
    fill.style.setProperty("--score-width", `${maxScore ? incident.coverage_score / maxScore * 100 : 0}%`);
    track.append(fill);
    score.append(track);
    summary.append(title, outcomes, score);
    item.append(summary);

    const evidence = make("div", "incident-evidence");
    const credited = new Set(list(incident.credited_publishers));
    const count = articles.length;
    const articleCount = make("p", "evidence-heading", count ? `${count} ${count === 1 ? "article" : "articles"}` : "No article links in this snapshot");
    evidence.append(articleCount);
    if (count) {
      const articleList = make("ul", "evidence-list");
      articleList.append(...articles.map((article) => sourceRow(article, credited)));
      evidence.append(articleList);
    }
    for (const [cve, details] of objectEntries(incident.known_exploited)) {
      const line = make("p", "kev", `${cve} · `);
      line.append(externalLink("CISA Known Exploited Vulnerabilities catalog", details?.source));
      evidence.append(line);
    }
    item.append(evidence);
    return item;
  }

  function renderIncidents() {
    const target = get("incidents");
    if (!active) {
      target.replaceChildren();
      return;
    }
    const ordered = orderEvents(active.incidents);
    const query = control.search.value.trim().toLocaleLowerCase();
    const selectedStatus = control.status.value;
    const visible = ordered.filter((item) => {
      if (selectedStatus && !list(item.statuses).includes(selectedStatus)) return false;
      const lookup = [item.headline, ...list(item.cves), ...list(item.credited_publishers),
        ...list(item.articles).map((article) => article?.publisher)];
      return !query || lookup.some((value) => String(value ?? "").toLocaleLowerCase().includes(query));
    });
    const maxScore = ordered[0]?.coverage_score || 0;
    get("results-count").textContent = visible.length === ordered.length
      ? `${ordered.length} ${ordered.length === 1 ? "incident" : "incidents"}`
      : `${visible.length} of ${ordered.length} incidents`;
    const empty = get("empty-state");
    empty.hidden = visible.length > 0;
    empty.textContent = ordered.length ? "No incidents match these filters." : "This snapshot has no incidents.";
    target.replaceChildren(...visible.map((incident) => incidentRow(incident, maxScore)));
  }

  function renderIntake(report) {
    const routes = objectEntries(report.routes);
    get("source-intake").hidden = !routes.length;
    const issues = routes.filter(([, result]) => ["error", "partial"].includes(result?.status)).length;
    const attempted = routes.filter(([, result]) => result?.status !== "disabled").length;
    get("source-summary").textContent = issues ? `${issues} ${issues === 1 ? "issue" : "issues"}` : `${attempted} channels`;
    get("routes").replaceChildren(...routes.map(([name, result]) => {
      const entry = make("div");
      const count = result?.qualifying_records ?? result?.catalog_entries;
      const text = result?.status === "error" ? (result.error || "Intake failed")
        : result?.status === "disabled" ? (result.reason || "Disabled")
        : typeof count === "number" ? `${count} ${count === 1 ? "record" : "records"}` : "Completed";
      const detail = result?.warning ? `${text} · ${result.warning}` : text;
      entry.append(make("dt", "", name), make("dd", "", detail));
      return entry;
    }));

    const primary = list(report.primary_evidence).filter(Boolean);
    get("primary-evidence").hidden = !primary.length;
    get("primary-count").textContent = primary.length;
    get("primary-items").replaceChildren(...primary.map((item) => sourceRow(item)));

    const leads = list(report.unmatched_social_leads).filter(Boolean);
    get("unmatched-leads").hidden = !leads.length;
    get("lead-count").textContent = leads.length;
    get("leads").replaceChildren(...leads.map((lead) => sourceRow(lead)));
  }

  function setActive(report) {
    active = report;
    if (!report) return;
    control.snapshot.value = reportId(report);
    const start = new Date(report.window.start);
    const end = new Date(report.window.end);
    const dateRange = typeof dateFormat.formatRange === "function"
      ? dateFormat.formatRange(start, end) : `${dateFormat.format(start)} – ${dateFormat.format(end)}`;
    get("event-count").textContent = report.incidents.length;
    get("multi-source-count").textContent = report.incidents.filter((row) => row.coverage_score >= 2).length;
    get("top-score").textContent = report.incidents.reduce((max, row) => Math.max(max, row.coverage_score), 0);
    const statuses = [...new Set(report.incidents.flatMap((row) => list(row.statuses)))];
    statuses.sort((a, b) => statusLabel(a).localeCompare(statusLabel(b)));
    control.status.replaceChildren(new Option("All outcomes", ""),
      ...statuses.map((status) => new Option(statusLabel(status), status)));
    renderIncidents();
    renderIntake(report);
    get("window").textContent = `Collection window · ${dateRange}`;
    for (const id of ["metrics", "filters", "table-head", "footnotes", "snapshot-control"]) get(id).hidden = false;
    showInteractiveReport();
  }

  function showInteractiveReport() {
    get("interactive-report").hidden = false;
    get("static-report").hidden = true;
  }

  function loadReports(incoming) {
    const existing = new Map(reports.map((report) => [reportId(report), report]));
    for (const report of incoming) existing.set(reportId(report), report);
    reports = [...existing.values()].sort((a, b) => Date.parse(b.window.end) - Date.parse(a.window.end));
    if (!reports.length) return;
    control.snapshot.disabled = false;
    control.snapshot.replaceChildren(...reports.map((report) => {
      const run = runFormat.format(Date.parse(report.window.end));
      return new Option(run, reportId(report));
    }));
    setActive(incoming[0] || reports[0]);
  }

  control.snapshot.addEventListener("change", () => {
    setActive(reports.find((report) => reportId(report) === control.snapshot.value));
  });
  control.search.addEventListener("input", renderIncidents);
  control.status.addEventListener("change", renderIncidents);
  control.importButton.addEventListener("click", () => control.file.click());
  control.file.addEventListener("change", async () => {
    const file = control.file.files[0];
    if (!file) return;
    const message = get("import-message");
    message.hidden = false;
    try {
      const report = JSON.parse(await file.text());
      if (!isReport(report)) throw new Error("Invalid incident report");
      control.search.value = "";
      loadReports([report]);
      message.textContent = `Opened ${file.name}.`;
      delete message.dataset.error;
    } catch {
      message.textContent = "Could not open the file. Select an incidents.json snapshot from the collector.";
      message.dataset.error = "";
    }
    control.file.value = "";
  });

  get("import-control").hidden = false;
  const embedded = JSON.parse(get("report-data").textContent);
  const valid = embedded.filter(isReport).sort((a, b) => Date.parse(b.window.end) - Date.parse(a.window.end));
  loadReports(valid);
  if (!embedded.length) showInteractiveReport();
})();
