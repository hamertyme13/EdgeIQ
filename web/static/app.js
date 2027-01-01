const state = window.EdgeIQState;
const entryState = state.entry;
const entryReviewState = entryState.review;
const marketState = state.market;
let entryHandoffRequestId = 0;
let entryHandoffExpiresAt = 0;
window.EdgeIQLoaded = true;

const {
  $,
  api,
  streamCopilot,
  copyText,
  deferWork,
  hideRuntimeNotice,
  humanizeErrorText,
  showRuntimeNotice,
  withButtonBusy,
} = window.EdgeIQApi;
const {
  dataStrengthBadges,
  directionBadge,
  escapeHtml,
  formatDateTime,
  formatGameTime,
  friendlyStatus,
  gradeClass,
  money,
  pct,
  sortNotifications,
  sortProviderHealth,
} = window.EdgeIQUi;
const {
  loadNotifications,
  loadAlertDeliverySettings,
  saveAlertDeliverySettings,
  testAlertDelivery,
} = window.EdgeIQAlerts.create({ $, api, escapeHtml, friendlyStatus, pct, sortNotifications });
const {
  loadRuntimeStatus,
  loadProviderStatus,
  loadDataHealth,
  renderGlobalHealthStrip,
  renderTodayProviderStatus,
} = window.EdgeIQProviderHealth.create({
  $, api, state, document, escapeHtml, friendlyStatus, formatDateTime,
  humanizeText: humanizeCopilotText, sortProviderHealth,
});
function registerPwa() {
  if ("serviceWorker" in navigator && window.location.protocol !== "file:") {
    let refreshingForNewShell = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (refreshingForNewShell) return;
      refreshingForNewShell = true;
      window.location.reload();
    });
    navigator.serviceWorker.register("/static/sw.js", { updateViaCache: "none" })
      .then((registration) => registration.update())
      .catch((error) => {
        console.warn("EdgeIQ service worker registration failed", error);
      });
  }
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    state.deferredInstallPrompt = event;
    if ($("install-app")) $("install-app").hidden = false;
    if ($("install-hint") && window.matchMedia("(max-width: 700px)").matches && !window.localStorage.getItem("edgeiq-install-dismissed")) {
      $("install-hint").hidden = false;
    }
  });
  window.addEventListener("appinstalled", () => {
    state.deferredInstallPrompt = null;
    if ($("install-app")) $("install-app").hidden = true;
    if ($("install-hint")) $("install-hint").hidden = true;
  });
}

async function installPwa() {
  if (!state.deferredInstallPrompt) {
    $("install-hint").hidden = false;
    $("install-hint").querySelector("span").textContent = window.matchMedia("(max-width: 700px)").matches
      ? "On iPhone, tap Share, then Add to Home Screen."
      : "Use your browser's Install App command to open EdgeIQ directly.";
    return;
  }
  state.deferredInstallPrompt.prompt();
  await state.deferredInstallPrompt.userChoice;
  state.deferredInstallPrompt = null;
  if ($("install-app")) $("install-app").hidden = true;
}

function applyViewFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const view = params.get("view");
  if (view && document.getElementById(view)) setView(view);
}

function playCircuitSound(kind, options = {}) {
  return window.EdgeIQAudio?.play(kind, options) || false;
}

function buttonSoundKind(button) {
  if (!button || button.disabled || button.matches(".circuit-action, #preview-sound")) return "";
  if (button.dataset.sound) return button.dataset.sound;
  if (
    button.matches(".danger, [data-remove-prop]")
    || button.id === "clear-entry"
    || String(button.dataset.settle || "").endsWith(":Loss")
  ) return "delete";
  if (button.dataset.settle) return "select";
  if (
    button.matches(
      ".nav-item, .workspace-tab, .tab-button, [data-view], [data-view-shortcut], "
      + "[data-workspace-jump], [data-briefing-tab], [data-close-drawer]"
    )
  ) return "navigate";

  const signature = [
    button.id,
    button.textContent,
    ...Object.keys(button.dataset),
  ].join(" ").toLowerCase();
  if (/(why|explain|review|detail|research)/.test(signature)) return "inspect";
  if (/(refresh|scan|analy|generate|optimizer|optimize|sync|check|recheck|classify|auto|run|calculat|estimat|project|test)/.test(signature)) {
    return "scan";
  }
  if (/(add|save|load|copy|share|open|import|export|backup|upload|install|enable|prepare|settle|submit|create)/.test(signature)) {
    return "select";
  }
  return "tap";
}

function setupButtonSounds() {
  if (state.buttonSoundsBound) return;
  state.buttonSoundsBound = true;
  document.addEventListener("click", (event) => {
    const button = event.target instanceof Element ? event.target.closest("button") : null;
    const kind = buttonSoundKind(button);
    if (kind) playCircuitSound(kind);
  }, true);
}

function finishCircuitFeedback(button, outcome) {
  if (!button) return;
  button.classList.remove("circuit-shimmer", "circuit-success", "circuit-warning");
  void button.offsetWidth;
  button.classList.add(outcome === "success" ? "circuit-success" : "circuit-warning");
  window.setTimeout(() => {
    button.classList.remove("circuit-success", "circuit-warning");
  }, outcome === "success" ? 950 : 680);
}

function syncEntryActionLabels() {
  const isPaper = ($("entry-mode")?.value || "real") === "paper";
  if ($("place-entry")) $("place-entry").textContent = isPaper ? "Save Paper Entry" : "Track Paid Entry";
  if ($("mobile-place-entry")) $("mobile-place-entry").textContent = isPaper ? "Save Paper Entry" : "Track Paid Entry";
  if ($("entry-provider-balance-field")) {
    $("entry-provider-balance-field").hidden = isPaper || $("entry-platform")?.value !== "PrizePicks";
  }
}

async function placeEntryFromButton(button) {
  if (!entryReviewState.beginPlacement()) return false;
  const controls = [$("place-entry"), $("mobile-place-entry")].filter(Boolean);
  const labels = new Map(controls.map((control) => [control, control.textContent]));
  controls.forEach((control) => {
    control.disabled = true;
    control.classList.add("is-busy");
    control.textContent = "Checking...";
  });
  button?.classList.add("circuit-shimmer");
  playCircuitSound("engage");
  let placed = false;
  try {
    placed = await placeEntry(button);
    return placed;
  } finally {
    entryReviewState.endPlacement();
    controls.forEach((control) => {
      control.classList.remove("is-busy");
      control.textContent = labels.get(control);
    });
    syncEntryActionLabels();
    $("place-entry").disabled = !entryReviewState.lastEntryPayload || Boolean(entryReviewState.identityConflict);
    $("mobile-place-entry").disabled = state.entryProps.length < 2 || $("place-entry").disabled;
    if (!placed) window.setTimeout(() => button?.classList.remove("circuit-shimmer"), 160);
  }
}

function handleLoadError(error) {
  const fileHint = window.location.protocol === "file:"
    ? " The page is open from a file, so start the EdgeIQ server and use http://127.0.0.1:8007 for live data."
    : "";
  showRuntimeNotice(`${humanizeErrorText(error?.message || error)}${fileHint}`);
  $("props-status").textContent = "Waiting for app server...";
  console.error(error);
}

const comparisonLog = new Map();

function recordComparison(screen, props) {
  const output = $("recommendation-comparison-rows");
  if (!output) return;
  for (const prop of props || []) {
    const offer = prop.provider_offer_id || prop.projection_id || prop.offer_id;
    const event = prop.provider_event_id || prop.provider_game_id || prop.game_id || prop.event_id;
    const start = Date.parse(prop.game_time || prop.game_start || prop.scheduled_start);
    if (!offer || !event || !prop.platform || !prop.player || !prop.stat || !Number.isFinite(start)
        || prop.line == null || !Number.isFinite(Number(prop.line))) continue;
    const key = JSON.stringify([prop.platform.toLowerCase(), String(offer), String(event),
      prop.player.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim(),
      String(prop.sport || prop.league).toUpperCase(), uploadedStatKey(prop.stat), start,
      Number(prop.line), (prop.line_offer_type || prop.offer_type || "standard").toLowerCase()]);
    const record = comparisonLog.get(key) || {label: `${prop.player} · ${prop.stat} ${prop.line} · ${prop.platform} · ${prop.game || ""}`, views: {}};
    const confidence = screen === "Today" ? window.EdgeIQRecommendationCard?.primaryConfidence(prop) : prop.confidence;
    record.views[screen] = {
      direction: prop.direction, projection: prop.projection, confidence,
      snapshot: prop.recommendation_snapshot_id || "", time: new Date().toLocaleTimeString(),
    };
    comparisonLog.delete(key);
    comparisonLog.set(key, record);
    if (comparisonLog.size > 60) comparisonLog.delete(comparisonLog.keys().next().value);
  }
  if (!comparisonLog.size) return;
  output.replaceChildren(...[...comparisonLog.values()].reverse().map(({label, views}) => {
    const block = document.createElement("div");
    const heading = document.createElement("strong");
    const values = Object.values(views);
    const different = values.some(v => v.direction !== values[0].direction || v.projection !== values[0].projection
      || confidenceLabel(v.confidence) !== confidenceLabel(values[0].confidence));
    const changed = values.some(v => v.snapshot !== values[0].snapshot);
    const status = values.length < 2 ? "One screen" : different ? "Different readings"
      : changed ? "Different snapshots" : "Match";
    heading.textContent = `${label} · ${status}`;
    block.append(heading);
    for (const [name, value] of Object.entries(views)) {
      const detail = document.createElement("div");
      detail.textContent = `${name} · ${value.direction} · Projection ${value.projection ?? "unavailable"} · ${confidenceLabel(value.confidence)} · ${value.time} · ${value.snapshot ? "Snapshot " + value.snapshot.slice(-8) : "No snapshot"}`;
      block.append(detail);
    }
    return block;
  }));
}

function propPickText(prop) {
  const direction = prop.direction || "Over";
  const offerType = String(prop.line_offer_type || "").toLowerCase();
  const discounted = prop.platform === "PrizePicks" && (offerType === "goblin" || prop.is_discounted_line);
  const probability = prop.confidence == null || !Number.isFinite(Number(prop.confidence))
    ? "Hit estimate unavailable" : `${Number(prop.confidence).toFixed(1)}% model hit estimate`;
  return `<span class="prop-pick-text">${directionBadge(direction)} <span>${escapeHtml(prop.player)} ${escapeHtml(prop.stat)} ${escapeHtml(prop.line)}</span>${discounted ? `<small class="offer-rule-label" title="Discounted PrizePicks lines can have lower payouts; this is not expected value">PrizePicks discounted · ${escapeHtml(probability)}</small>` : ""}</span>`;
}

function propPickList(props) {
  return (props || []).map(propPickText).join(", ");
}

function confidenceLabel(value) {
  const confidence = Number(value);
  return Number.isFinite(confidence) && confidence > 0 ? `${confidence.toFixed(1)}% confidence` : "Confidence unavailable";
}

function confidenceBucketLabel(value) {
  const confidence = Number(value);
  if (!Number.isFinite(confidence) || confidence <= 0) return "Unassigned";
  const lower = Math.min(90, Math.floor(confidence / 10) * 10);
  return `${lower}-${lower + 10}%`;
}

function calibrationTarget(entry) {
  if (entry.calibration_target) return String(entry.calibration_target);
  try {
    const audit = JSON.parse(entry.audit_snapshot || "{}");
    return audit.source === "auto_paper_calibration" && audit.target?.type === "Confidence"
      ? String(audit.target.name || "") : "";
  } catch {
    return "";
  }
}

function entryModelScore(entry) {
  if (entry.model_score !== null && entry.model_score !== undefined && entry.model_score !== "") {
    const score = Number(entry.model_score);
    return Number.isFinite(score) ? score : null;
  }
  try {
    const audit = JSON.parse(entry.audit_snapshot || "{}");
    const rawScore = audit.recommendation?.score ?? audit.analysis?.recommendation?.score;
    if (rawScore === null || rawScore === undefined || rawScore === "") return null;
    const score = Number(rawScore);
    return Number.isFinite(score) ? score : null;
  } catch {
    return null;
  }
}

function highConfidenceCard(entry) {
  const score = Number(entryModelScore(entry));
  return entry.score_version === "entry-analysis-100-v1" && !entry.calibration_sample
    && score >= 90 && score <= 100 && Number(entry.card_probability) >= 60 && Number(entry.card_probability) <= 100;
}

function shortPropPickText(prop) {
  return `<span class="prop-pick-text">${directionBadge(prop.direction || "Over")} <span>${escapeHtml(prop.player)} ${escapeHtml(prop.stat)}</span></span>`;
}


function modelTrustBadge(suggestion = {}, props = []) {
  if (suggestion.trust?.score !== undefined) {
    return `<span class="model-trust-badge" title="Backend release trust">Model Trust ${Number(suggestion.trust.score || 0).toFixed(0)} · ${escapeHtml(suggestion.trust.label || "No Data")}</span>`;
  }
  const qualityScores = (props || [])
    .map((prop) => Number(prop.data_quality?.score || 0))
    .filter((score) => score > 0);
  const avgQuality = qualityScores.length ? qualityScores.reduce((sum, score) => sum + score, 0) / qualityScores.length : 50;
  const confidence = Number(suggestion.entry?.average_confidence || 0);
  const score = Math.max(0, Math.min(100, Number(suggestion.score || 0) * 0.45 + confidence * 0.35 + avgQuality * 0.2));
  const label = score >= 72 ? "High Trust" : score >= 58 ? "Medium Trust" : "Low Trust";
  return `<span class="model-trust-badge" title="Blend of score, confidence, and data quality">Model Trust ${score.toFixed(0)} · ${label}</span>`;
}

function releaseStatusBlock(release) {
  if (!release || (!release.blocks?.length && !release.warnings?.length)) return "";
  const blocks = release.blocks || [];
  const warnings = release.warnings || [];
  const tone = blocks.length ? "warning" : "subtle";
  return `<p class="${tone}">Release check: ${[...blocks, ...warnings].slice(0, 3).map(escapeHtml).join(" · ")}</p>`;
}

function platformValueBlock(platformValue) {
  if (!platformValue) return "";
  const delta = Number(platformValue.value_delta || 0);
  const recommended = platformValue.recommended_platform || platformValue.selected_platform || "Best app";
  const complete = platformValue.complete_on_recommended_platform ? "Full 3-leg match" : "Partial match";
  const tone = delta > 0 ? "data-positive" : platformValue.complete_on_recommended_platform ? "data-verified" : "data-warning";
  const bestEconomics = (platformValue.platforms || []).find((row) => row.platform === recommended)?.payout_analysis || {};
  return `
    <div class="recommendation-meta-row">
      <span class="data-strength-badge ${tone}">Best App: ${escapeHtml(recommended)}</span>
      <span class="data-strength-badge ${tone}">${complete}</span>
      <span class="data-strength-badge ${tone}">Value ${delta >= 0 ? "+" : ""}${delta.toFixed(2)}</span>
      <span class="data-strength-badge ${Number(bestEconomics.expected_value || 0) > 0 ? "data-positive" : "data-warning"}">EV ${Number(bestEconomics.expected_value || 0) >= 0 ? "+" : ""}${Number(bestEconomics.expected_value || 0).toFixed(1)}%</span>
    </div>
    <p class="${delta > 0 ? "subtle" : "warning"}">${escapeHtml(platformValue.recommendation || "Compare lines manually before placing.")}</p>
  `;
}

function optimizerSummaryBlock(data) {
  const best = data.best_value_pick;
  const obstacles = data.obstacles || [];
  const paidReady = Number(data.paid_ready_count || 0);
  const total = (data.suggestions || []).length;
  const portfolioReady = Number(data.portfolio_ready_count || 0);
  return `
    <div class="suggestion compact-suggestion ${paidReady ? "grade-b" : "grade-f"}">
      <div class="suggestion-top">
        <span class="pill">${data.batch ? "Diversified Card Batch" : "Best Entry Path"}</span>
        <strong>${paidReady ? `${paidReady}/${total} paid-ready` : "No paid-ready slip yet"}</strong>
        ${best ? `<span class="subtle">Value score ${Number(best.value_adjusted_score || best.score || 0).toFixed(1)}</span>` : ""}
      </div>
      <p class="subtle">${portfolioReady}/${total} stay within pending player, game, and market limits.</p>
      ${data.batch ? `<p class="subtle">${escapeHtml(data.batch.message || "")}</p>` : ""}
      ${best?.platform_value ? platformValueBlock(best.platform_value) : ""}
      ${obstacles.length ? `<p class="warning">${obstacles.map(escapeHtml).join(" · ")}</p>` : `<p class="subtle">At least one optimized slip cleared the paid-entry release checks.</p>`}
    </div>
  `;
}

function portfolioSuggestionBlock(suggestion) {
  const portfolio = suggestion.portfolio || {};
  const conflicts = portfolio.conflicts || [];
  const replacements = portfolio.replacements || [];
  const tone = portfolio.risk === "High" ? "danger-text" : portfolio.risk === "Medium" ? "warning" : "subtle";
  return `
    <div class="portfolio-card-review risk-${String(portfolio.risk || "Low").toLowerCase()}">
      <div class="suggestion-top">
        <strong>Portfolio ${escapeHtml(portfolio.risk || "Low")} Risk</strong>
        <span class="status-pill ${conflicts.length ? "status-warning" : "status-positive"}">Adjusted ${Number(portfolio.adjusted_score ?? suggestion.value_adjusted_score ?? suggestion.score ?? 0).toFixed(1)}</span>
      </div>
      <p class="${tone}">${escapeHtml(portfolio.summary || "No portfolio assessment available.")}</p>
      ${conflicts.slice(0, 3).map((conflict) => `<p class="subtle">${escapeHtml(conflict.message)}</p>`).join("")}
      ${replacements.map((replacement) => `<p class="portfolio-replacement">${escapeHtml(replacement.message)}</p>`).join("")}
    </div>
  `;
}

function samePortfolioProp(left, right) {
  return String(left?.player || "").toLocaleLowerCase() === String(right?.player || "").toLocaleLowerCase()
    && String(left?.stat || "").toLocaleLowerCase() === String(right?.stat || "").toLocaleLowerCase()
    && String(left?.direction || "Over").toLocaleLowerCase() === String(right?.direction || "Over").toLocaleLowerCase()
    && Number(left?.line || 0) === Number(right?.line || 0);
}

function portfolioAdjustedProps(suggestion) {
  const props = [...(suggestion.entry?.props || [])];
  (suggestion.portfolio?.replacements || []).forEach((replacement) => {
    const index = props.findIndex((prop) => samePortfolioProp(prop, replacement.remove_prop));
    if (index >= 0 && replacement.add) props[index] = replacement.add;
  });
  return props;
}

function confidenceMovementText(prop) {
  const calibration = prop?.forecast_snapshot?.calibration;
  if (!calibration || Number(calibration.sample_size || 0) === 0) return "";
  const adjustment = Number(calibration.probability || 0) - Number(calibration.raw_probability || 0);
  if (Math.abs(adjustment) < 0.1) return "";
  const direction = adjustment > 0 ? "up" : "down";
  return `After reviewing ${Number(calibration.sample_size || 0)} independent results, EdgeIQ adjusted confidence ${direction} by ${Math.abs(adjustment).toFixed(1)} percentage points.`;
}

function suggestionMetaRow(suggestion) {
  const props = suggestion?.entry?.props || [];
  const checked = props.filter(p => p.parlayapi_check === "matched").length;
  return `
    <div class="recommendation-meta-row">
      ${modelTrustBadge(suggestion, props)}
      ${dataStrengthBadges(props)}
    </div>
    ${suggestionKellyBlock(suggestion)}
    ${checked ? `<p class="subtle">ParlayAPI checked line type and sides for ${checked}/${props.length} picks. Card payout unverified.</p>` : ""}
  `;
}

function suggestionKellyBlock(suggestion) {
  const preview = suggestion?.kelly_scenario;
  if (!preview) return "";
  const stake = preview.stake;
  const label = stake != null ? `Quarter-Kelly estimate ${money(stake)}` : "Kelly estimate unavailable";
  const basis = preview.assumed_multiplier && preview.available_bankroll != null
    ? `The estimate uses ${money(preview.available_bankroll)} in available funds, a ${Number(preview.modeled_probability).toFixed(1)}% chance of every pick hitting and an assumed payout of ${Number(preview.assumed_multiplier)} times the stake.`
    : "";
  return `<p class="subtle"><strong>${escapeHtml(label)}.</strong> ${escapeHtml(basis)} ${escapeHtml(preview.message || "")}</p>`;
}

function quotedQuarterKelly(bankroll, cap, probability, multiplier) {
  if (![bankroll, cap, probability, multiplier].every(Number.isFinite) || bankroll < 0 || cap < 0
      || probability <= 0 || probability >= 1 || multiplier <= 1) return null;
  const raw = bankroll * 0.25 * (probability - (1 - probability) / (multiplier - 1));
  return Math.floor(Math.max(0, Math.min(cap, raw)) * 100) / 100;
}

function confidenceMoveNotes(props = []) {
  const feedback = (props || []).map(prop => {
    const change = prop.forecast_snapshot?.line_feedback;
    if (!change) return "";
    const label = `${prop.player}’s ${change.line_type || "posted"} line of ${prop.line} ${prop.stat.toLowerCase().replaceAll(" + ", " and ")}`;
    const delta = Number(change.adjustment);
    if (!Number.isFinite(delta)) return "";
    const before = Number(change.before).toFixed(2);
    const after = Number(change.after).toFixed(2);
    const note = change.shared ? `For ${label}, EdgeIQ kept the ${after}% estimate from Today without adjusting it again.`
      : change.line_type === "unknown" ? `EdgeIQ could not identify the line type for ${prop.player}, so it skipped the adjustment.`
      : delta === 0 ? `Past results left confidence in ${label} unchanged at ${after}%.`
      : `Past results ${delta > 0 ? "raised" : "lowered"} confidence in ${label} from ${before}% to ${after}%, a change of ${Math.abs(delta).toFixed(2)} percentage points.`;
    return `<p class="confidence-move-note">${escapeHtml(note)}</p>`;
  }).join("");
  return feedback + (props || [])
    .map(confidenceMovementText)
    .filter(Boolean)
    .slice(0, 2)
    .map((note) => `<p class="confidence-move-note">${escapeHtml(note)}</p>`)
    .join("");
}

function skeletonCards(count = 3, compact = false) {
  return Array.from({ length: count }, () => `
    <div class="skeleton-card ${compact ? "compact-skeleton" : ""}">
      <span></span>
      <strong></strong>
      <p></p>
    </div>
  `).join("");
}

function showInitialSkeletons() {
  if ($("daily-briefing-summary")) $("daily-briefing-summary").innerHTML = skeletonCards(1);
  ["daily-bet-list", "daily-paper-list", "daily-watch-list", "daily-avoid-list"].forEach((id) => {
    if ($(id)) $(id).innerHTML = skeletonCards(1, true);
  });
  ["performance-summary", "backtest-summary", "calibration-list", "backtest-works", "backtest-fails", "settlement-audit-list"].forEach((id) => {
    if ($(id)) $(id).innerHTML = skeletonCards(id === "performance-summary" ? 4 : 2, true);
  });
}

function ensureEsportsOptions() {
  const sports = [
    ["CS2", "CS2"],
    ["LOL", "League of Legends"],
    ["VALORANT", "Valorant"],
    ["DOTA2", "Dota 2"],
    ["COD", "Call of Duty"],
    ["APEX", "Apex Legends"],
  ];
  const supportedSelects = [
    "trending-props-sport", "watch-sport", "props-sport", "prop-sport",
    "prizepicks-generator-sport", "underdog-generator-sport",
    "research-context-sport", "research-sport",
  ];
  supportedSelects.forEach((id) => {
    const select = $(id);
    if (!select) return;
    sports.forEach(([value, label]) => {
      if ([...select.options].some((option) => option.value === value)) return;
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      select.append(option);
    });
  });
  const statOptions = $("stat-options");
  [
    "Kills on Map 1", "Kills on Maps 1+2", "Kills on Maps 1+2+3",
    "Headshots on Map 1", "Headshots on Maps 1+2", "Assists on Maps 1+2",
    "Fantasy Points on Maps 1+2", "Series K/D",
  ].forEach((value) => {
    if (!statOptions || [...statOptions.options].some((option) => option.value === value)) return;
    const option = document.createElement("option");
    option.value = value;
    statOptions.append(option);
  });
}

function syncDefaultInputs() {
  const defaults = JSON.parse(localStorage.getItem("edgeiq.onboarding") || "{}");
  if (defaults.platform && $("props-platform")) $("props-platform").value = defaults.platform;
  if (defaults.platform && $("entry-platform")) $("entry-platform").value = defaults.platform;
  if (defaults.platform && $("optimizer-platform")) $("optimizer-platform").value = defaults.platform;
  if (defaults.sport && $("props-sport")) $("props-sport").value = defaults.sport;
  if ($("today-sport") && $("props-sport")) $("today-sport").value = $("props-sport").value;
  if (defaults.sport && $("optimizer-sport")) $("optimizer-sport").value = defaults.sport;
  if (defaults.defaultWager && $("entry-wager")) $("entry-wager").value = defaults.defaultWager;
  if ((defaults.risk === "conservative" || defaults.risk === "paper_first") && $("entry-multiplier")) $("entry-multiplier").value = "2";
  if (defaults.risk === "aggressive" && $("entry-multiplier")) $("entry-multiplier").value = "5";
  if (defaults.risk === "paper_first" && $("entry-mode")) $("entry-mode").value = "paper";
  syncEntryActionLabels();
}

function activateWorkspace(root, paneName, options = {}) {
  if (!root || !paneName) return;
  const tabs = [...root.querySelectorAll("[data-workspace-tab]")].filter(
    (tab) => tab.closest("[data-workspace]") === root
  );
  const panes = [...root.querySelectorAll("[data-workspace-pane]")].filter(
    (pane) => pane.closest("[data-workspace]") === root
  );
  tabs.forEach((tab) => {
    const active = tab.dataset.workspaceTab === paneName;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
  });
  panes.forEach((pane) => {
    const active = pane.dataset.workspacePane === paneName;
    pane.hidden = !active;
    if (active && pane.tagName === "DETAILS" && pane.dataset.autoOpen !== "false") pane.open = true;
  });
  if (root.dataset.workspace === "research-workspace") {
    const context = root.querySelector("#research-context-form");
    if (context) context.hidden = paneName === "trending";
  }
  if (root.dataset.workspace) {
    window.sessionStorage.setItem(`edgeiq.workspace.${root.dataset.workspace}`, paneName);
  }
  if (options.focus) {
    root.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  if (options.load !== false) loadWorkspacePaneData(root, paneName);
}

const workspaceLoadedAt = new Map();
const workspaceLoading = new Set();

function loadWorkspacePaneData(root, paneName) {
  const workspaceId = root?.dataset.workspace;
  if (!workspaceId) return;
  if (workspaceId === "results-workspace" && paneName !== "performance") {
    loadWorkspacePaneData(root, "performance");
  }
  const key = `${workspaceId}:${paneName}`;
  if (workspaceLoading.has(key)) return;
  const refreshAfterMs = key.startsWith("results-workspace:") ? 60000 : Infinity;
  if (state.loadedWorkspacePanes.has(key) && Date.now() - (workspaceLoadedAt.get(key) || 0) < refreshAfterMs) return;
  const loaders = {
    "decision-desk:value": [loadSportsbookSync],
    "research-workspace:trending": [loadTrendingProps],
    "decision-desk:alerts": [loadTimingAlerts, loadNotifications],
    "decision-desk:builder": [() => loadEntryProgress({ autoCheck: false, refreshProviders: false, marketDetail: false }), loadTrendingGames],
    "decision-desk:board": [() => loadProps({ cascade: false })],
    "entry-generator:custom": [loadPending, loadDnpSetting, loadPortfolioIntelligence],
    "results-workspace:performance": [loadPerformance],
    "results-workspace:yesterday": [loadYesterdayHits],
    "results-workspace:model": [loadBacktest, loadAccuracyLab, loadPaperCalibrationStatus],
    "results-workspace:settlement": [loadSettlementAudit],
  }[key] || [];
  if (!loaders.length) return;
  state.loadedWorkspacePanes.add(key);
  workspaceLoading.add(key);
  workspaceLoadedAt.set(key, Date.now());
  Promise.allSettled(loaders.map((loader) => loader())).then((results) => {
    const failure = results.find((result) => result.status === "rejected");
    if (failure) {
      state.loadedWorkspacePanes.delete(key);
      workspaceLoadedAt.delete(key);
      console.warn(`${key} refresh failed`, failure.reason);
    }
    workspaceLoading.delete(key);
  });
}

function setupWorkspaces() {
  document.querySelectorAll("[data-workspace]").forEach((root) => {
    const tabs = [...root.querySelectorAll("[data-workspace-tab]")].filter(
      (tab) => tab.closest("[data-workspace]") === root
    );
    if (!tabs.length) return;
    tabs.forEach((tab) => {
      tab.addEventListener("click", () => activateWorkspace(root, tab.dataset.workspaceTab));
    });
    const stored = window.sessionStorage.getItem(`edgeiq.workspace.${root.dataset.workspace}`);
    const initial = tabs.some((tab) => tab.dataset.workspaceTab === stored)
      ? stored
      : tabs.find((tab) => tab.classList.contains("active"))?.dataset.workspaceTab || tabs[0].dataset.workspaceTab;
    activateWorkspace(root, initial, { load: false });
  });
}

function setupEntryModes() {
  const tabs = [...document.querySelectorAll("[data-entry-mode]")];
  const sections = [...document.querySelectorAll("[data-entry-mode-section]")];
  if (!tabs.length || !sections.length) return;
  const activate = (mode) => {
    if (document.body.dataset.displayMode !== "advanced" && mode === "generate") mode = "build";
    tabs.forEach((tab) => {
      const active = tab.dataset.entryMode === mode;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    sections.forEach((section) => {
      const sectionMode = section.dataset.entryModeSection;
      section.hidden = mode === "build" ? sectionMode !== "build" : sectionMode !== "generate";
    });
    const generator = document.querySelector('[data-workspace="entry-generator"]');
    document.querySelectorAll("[data-entry-track-only]").forEach(element => { element.hidden = mode !== "track"; });
    if (mode === "generate") activateWorkspace(generator, "best", { load: false });
    if (mode === "track") {
      activateWorkspace(generator, "custom");
      refreshTrackProgress();
    }
    window.sessionStorage.setItem("edgeiq.entries.mode", mode);
  };
  tabs.forEach((tab) => tab.addEventListener("click", () => activate(tab.dataset.entryMode)));
  const stored = window.sessionStorage.getItem("edgeiq.entries.mode");
  activate(tabs.some((tab) => tab.dataset.entryMode === stored) ? stored : "build");
}

function setupDisplayModes() {
  const buttons = [...document.querySelectorAll("[data-display-mode]")];
  if (!buttons.length) return;
  const activate = (mode) => {
    const normalized = mode === "advanced" ? "advanced" : "basic";
    document.body.dataset.displayMode = normalized;
    buttons.forEach((button) => {
      const active = button.dataset.displayMode === normalized;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
    localStorage.setItem("edgeiq.displayMode", normalized);
    if (normalized === "basic") $("performance")?.classList.remove("show-performance-details");
    if (normalized === "basic") activateWorkspace($("analysis"), "prop", { load: false });
    if (normalized === "basic") {
      const generateTab = document.querySelector('[data-entry-mode="generate"].active');
      if (generateTab) document.querySelector('[data-entry-mode="build"]')?.click();
      const advancedResultsTab = document.querySelector('#performance [data-workspace-tab][data-advanced-only].active');
      if (advancedResultsTab) activateWorkspace($("performance"), "performance", { load: false });
    }
  };
  buttons.forEach((button) => button.addEventListener("click", () => activate(button.dataset.displayMode)));
  activate(localStorage.getItem("edgeiq.displayMode") || "basic");
}

function setupEntryOptions() {
  const button = $("toggle-entry-options");
  const form = $("prop-form");
  if (!button || !form) return;
  button.addEventListener("click", () => {
    const expanded = !form.classList.contains("show-entry-options");
    form.classList.toggle("show-entry-options", expanded);
    document.querySelector(".entry-payout-details")?.classList.toggle("show-entry-options", expanded);
    button.setAttribute("aria-expanded", expanded ? "true" : "false");
    button.textContent = expanded ? "Fewer Options" : "More Options";
  });
}

function setupEntryBuilderSteps() {
  const buttons = [...document.querySelectorAll("[data-entry-step]")];
  const form = $("prop-form");
  if (!buttons.length || !form) return;
  const activate = (step) => {
    const normalized = ["settings", "props", "review"].includes(step) ? step : "settings";
    form.dataset.activeStep = normalized;
    buttons.forEach((button) => {
      const active = button.dataset.entryStep === normalized;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    renderEntryReviewOverview();
  };
  buttons.forEach((button) => button.addEventListener("click", () => activate(button.dataset.entryStep)));
  $("entry-settings-next")?.addEventListener("click", () => activate("props"));
  $("entry-props-next")?.addEventListener("click", () => activate("review"));
  activate("settings");
}

function statOptionsForSport(sport, fallback) {
  const basketball = ["Points", "Rebounds", "Assists", "Points + Rebounds + Assists", "Points + Rebounds",
    "Points + Assists", "Rebounds + Assists", "Steals + Blocks", "3-Pointers Made", "Steals", "Blocks", "Fantasy Score"];
  const footballCombos = ["Pass + Rush Yards", "Rush + Rec Yards", "Pass + Rush TDs", "Rush + Rec TDs"];
  const bySport = {
    NBA: basketball,
    WNBA: basketball,
    NFL: ["Passing Yards", "Passing TDs", "Passing Attempts", "Rushing Yards", "Rush Attempts", "Receiving Yards", "Receptions", "Targets", ...footballCombos, "Fantasy Score"],
    NCAAF: ["Passing Yards", "Passing TDs", "Rushing Yards", "Receiving Yards", "Receptions", ...footballCombos, "Fantasy Score"],
    MLB: ["Hits", "Runs", "RBIs", "Hits + Runs + RBIs", "Total Bases", "Home Runs", "Pitcher Strikeouts", "Fantasy Score"],
    NHL: ["Goals", "Assists", "Shots on Goal", "Blocked Shots", "Goalie Saves", "Fantasy Score"],
    TENNIS: ["Aces", "Double Faults", "Games Won", "Break Points Won"],
  };
  return bySport[sport] || (sport === "NCAAM" || sport === "NCAAW" ? bySport.NBA : fallback);
}

function updateEntryStatSuggestions() {
  const sport = $("prop-sport")?.value;
  const options = $("stat-options");
  if (!options) return;
  if (!options.dataset.allStats) {
    options.dataset.allStats = JSON.stringify([...options.querySelectorAll("option")].map((option) => option.value));
  }
  const suggestions = statOptionsForSport(sport, JSON.parse(options.dataset.allStats));
  options.innerHTML = suggestions.map((stat) => `<option value="${escapeHtml(stat)}"></option>`).join("");
  if (!$("prop-stat").value.trim() || $("prop-stat").value === "Points" && !suggestions.includes("Points")) {
    $("prop-stat").value = suggestions[0];
  }
}

function checkLegIdentity(leg, offers) {
  const key = value => String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  const aliases = { PHO: "PHX", GSV: "GS", GSW: "GS", JAC: "JAX", LAS: "LA", LVA: "LA", NYL: "NY" };
  const team = value => {
    const code = key(value);
    return leg.sport === "NFL" && code === "LA" ? "LAR" : aliases[code] || code;
  };
  const matchup = value => String(value || "").split(/@|\/|\s+(?:vs\.?|at|-)\s+/i).map(team).sort().join("@");
  const unknown = "Not verified. Check the player, team and game in the sportsbook.";
  const conflict = message => ({message, conflict: true});
  const names = offers.filter(o => key(o.player) === key(leg.player));
  if (!names.length) return {message: unknown};
  const id = o => String(o.provider_player_id || o.player_id || "");
  const matches = names.filter(o => !leg.provider_player_id || !id(o) || id(o) === String(leg.provider_player_id));
  if (!matches.length) return conflict("Player ID differs from the posted player. Select the player again.");
  if (new Set(matches.map(id).filter(Boolean)).size > 1) return {message: "Multiple players match this name. Select a posted offer."};
  const teams = matches.filter(o => o.team && o.game);
  const sameTeam = teams.filter(o => team(o.team) === team(leg.team));
  const games = sameTeam.filter(o => matchup(o.game) === matchup(leg.game));
  const expected = rows => [...new Set(rows.map(o => `${o.team} · ${o.game}`))].slice(0, 3).join("; ");
  if (!teams.length) return {message: unknown};
  if (!leg.team || !leg.game) return {message: `Missing team or game. Posted: ${expected(teams)}`};
  if (!sameTeam.length) return conflict(`Team mismatch: entered ${leg.team}. Posted: ${expected(teams)}`);
  if (!games.length) return conflict(`Game mismatch: entered ${leg.game}. Posted: ${expected(sameTeam)}`);
  const timed = games.filter(o => Number.isFinite(Date.parse(o.game_time)));
  if (!timed.length || !Number.isFinite(Date.parse(leg.game_time))) return {message: "Team and matchup match. Start time not verified."};
  const exact = timed.filter(o => Math.abs(Date.parse(o.game_time) - Date.parse(leg.game_time)) < 60000);
  if (!exact.length) return conflict(`Start time mismatch. Posted: ${timed.map(o => formatDateTime(o.game_time)).join("; ")}`);
  if (leg.provider_event_id && exact.every(o => o.provider_event_id && String(o.provider_event_id) !== String(leg.provider_event_id))) {
    return conflict("Game ID differs from the posted game. Select the offer again.");
  }
  return {message: `Matched · ${leg.team} · ${leg.game}`, matched: true};
}

let identityReview = null;
function reviewEntryIdentity(platform, props, refresh = false) {
  const signature = JSON.stringify([platform, props.map(p => [p.sport,p.player,p.provider_player_id,p.team,p.game,p.game_time,p.provider_event_id])]);
  if (!refresh && identityReview?.signature === signature) return identityReview.promise;
  const review = identityReview = {signature, results: null};
  const requests = new Map();
  review.promise = Promise.all(props.map(async leg => {
    const query = new URLSearchParams({sport: leg.sport, platform, player: leg.player});
    if (!requests.has(String(query))) requests.set(String(query), api(`/api/entries/builder-offers?${query}`, {timeoutMs: 10000}));
    try {
      const data = await requests.get(String(query));
      return checkLegIdentity(leg, data.offers || []);
    } catch {
      return {message: "Provider check unavailable. Confirm the player, team and game manually."};
    }
  })).then(results => {
    review.results = results;
    if (identityReview === review) renderEntryReviewOverview();
    return results;
  });
  return review.promise;
}

function renderEntryReviewOverview() {
  const overview = $("entry-review-overview");
  const step = $("prop-form")?.dataset?.activeStep;
  if (!overview) return;
  overview.hidden = step !== "review";
  const mode = $("entry-mode")?.value === "paper" ? "Paper" : "Paid";
  const platform = entrySourcePlatforms()[0] || $("entry-platform")?.value || "Sportsbook";
  const wager = mode === "Paper" ? "$0" : `$${Number($("entry-wager")?.value || 0).toFixed(2)}`;
  const analysis = entryReviewState.lastAnalysis;
  const probability = analysis?.model_payout_analysis?.all_hit_probability;
  const probabilityText = Number.isFinite(probability) ? `${probability.toFixed(1)}% estimate` : analysis ? "Unavailable" : "Not analyzed";
  const verified = state.entryProps.filter((prop) => prop.provider_backed && prop.end_to_end_confirmed).length;
  const verdict = analysis?.release_verdict?.verdict || analysis?.recommendation?.action || "";
  const score = analysis?.recommendation?.score;
  overview.innerHTML = `<div class="entry-review-heading"><strong>Review Card</strong><span>${state.entryProps.length} ${state.entryProps.length === 1 ? "leg" : "legs"}</span></div>
    <div class="entry-review-facts"><span><strong>${escapeHtml(platform)}</strong><small>Sportsbook</small></span><span><strong>${mode}</strong><small>Entry type</small></span><span><strong>${wager}</strong><small>Wager</small></span><span><strong>${escapeHtml($("entry-payout-type")?.value || "standard")}</strong><small>Payout format</small></span></div>
    ${analysis ? `<p><strong>${escapeHtml(verdict || "Reviewed")}</strong>${Number.isFinite(score) ? ` · EdgeIQ Score ${score.toFixed(0)}` : ""} · Chance all legs hit: ${escapeHtml(probabilityText)}</p>` : ""}
    <p>${verified}/${state.entryProps.length} legs have provider-backed, end-to-end evidence.</p>
    <p class="subtle">Confirm every line and the displayed payout in the sportsbook before tracking a paid entry.</p>`;
  const ready = Boolean(entryReviewState.lastEntryPayload);
  if (step === "review" && state.entryProps.some(prop => prop.player && prop.sport)) {
    reviewEntryIdentity(platform, state.entryProps);
    const checks = identityReview.results;
    const panel = document.createElement("details");
    panel.style.overflowWrap = "anywhere";
    panel.open = !checks || checks.some(c => !c.matched);
    const summary = document.createElement("summary");
    summary.textContent = checks ? `Player & game check · ${checks.filter(c => c.matched).length}/${checks.length} matched · ${checks.filter(c => c.conflict).length} conflicts` : "Checking players and games…";
    panel.append(summary);
    checks?.forEach((check, i) => {
      const row = document.createElement("p");
      row.textContent = `${state.entryProps[i].player}: ${check.message}`;
      if (check.conflict) row.style.color = "#ff9a9a";
      panel.append(row);
    });
    overview.append(panel);
  }
  $("analyze-entry").hidden = step !== "review" || ready;
  $("place-entry").hidden = step !== "review" || !ready;
}

function setupPerformanceDetails() {
  const button = $("toggle-performance-details");
  if (!button) return;
  button.addEventListener("click", () => {
    const expanded = !$("performance").classList.contains("show-performance-details");
    $("performance").classList.toggle("show-performance-details", expanded);
    button.setAttribute("aria-expanded", expanded ? "true" : "false");
    button.textContent = expanded ? "Hide Detailed Performance" : "Show Detailed Performance";
  });
}

function renderEmptyEntryAnalysis() {
  if (!$("entry-analysis")) return;
  $("entry-analysis").className = "analysis-card muted-card compact-analysis-empty";
  $("entry-analysis").innerHTML = `
    <strong>Ready when your card is</strong>
    <span>1. Add at least two legs</span><span>2. Analyze the card</span><span>3. Review corrections</span><span>4. Save paid or paper</span>`;
}

function setupProviderGeneratorTabs() {
  const tabs = [...document.querySelectorAll("[data-provider-generator-tab]")];
  const generators = [...document.querySelectorAll("[data-provider-generator]")];
  if (!tabs.length || !generators.length) return;
  const activate = (provider) => {
    tabs.forEach((tab) => {
      const active = tab.dataset.providerGeneratorTab === provider;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    generators.forEach((generator) => {
      generator.hidden = generator.dataset.providerGenerator !== provider;
    });
    window.sessionStorage.setItem("edgeiq.generator.provider", provider);
  };
  tabs.forEach((tab) => tab.addEventListener("click", () => activate(tab.dataset.providerGeneratorTab)));
  const stored = window.sessionStorage.getItem("edgeiq.generator.provider");
  activate(tabs.some((tab) => tab.dataset.providerGeneratorTab === stored) ? stored : "prizepicks");
}

function setupProviderGeneratorFilters() {
  const platforms = { prizepicks: "PrizePicks", underdog: "Underdog", draftkings: "DraftKings Pick6", sleeper: "Sleeper" };
  document.querySelectorAll("[data-load-generator-games]").forEach((button) => {
    const key = button.dataset.loadGeneratorGames;
    const sportSelect = $(`${key}-generator-sport`);
    const timeSelect = $(`${key}-generator-time`);
    const gameList = $(`${key}-generator-games`);
    const gameSummary = $(`${key}-generator-game-summary`);
    if (!sportSelect || !timeSelect || !gameList || !gameSummary) return;
    const picker = $(`${key}-generator-game-picker`);
    button.parentElement.classList.add("generator-filter-toolbar");
    const statSelect = document.createElement("select");
    statSelect.id = key + "-generator-stat";
    const updateStats = (available = []) => {
      const previous = statSelect.value;
      const common = statOptionsForSport(sportSelect.value, [
        "Points", "Rebounds", "Assists", "Points + Rebounds + Assists", "Passing Yards",
        "Rushing Yards", "Receiving Yards", "Hits", "Strikeouts", "Shots on Goal", "Fantasy Score",
      ]);
      const stats = [...new Set([...common, ...available, ...(previous ? [previous] : [])])];
      statSelect.replaceChildren(new Option("All stats", ""), ...stats.map((stat) => new Option(stat, stat)));
      statSelect.value = previous;
    };
    button.before(statSelect);
    updateStats();
    const confidence = document.createElement("select");
    confidence.id = `${key}-generator-min-confidence`;
    confidence.innerHTML = '<option value="0">Any</option><option value="50">50%+</option><option value="55">55%+</option><option value="60">60%+</option><option value="65">65%+</option>';
    button.before(confidence);
    confidence.addEventListener("change", () => {
      const results = $(`${key}-suggestions-list`);
      if (results) results.textContent = "";
    });
    [[sportSelect, "Sport"], [$(`${key}-generator-legs`), "Card size"],
      [$(`${key}-generator-direction`), "Direction"], [$(`${key}-generator-line-mode`), "Line type"],
      [statSelect, "Stat"], [confidence, "Minimum confidence per leg"]].forEach(([control, caption]) => {
      if (!control) return;
      const field = document.createElement("label");
      field.className = "generator-filter-field";
      const title = document.createElement("span");
      title.textContent = caption;
      control.before(field);
      field.append(title, control);
    });
    const refresh = document.createElement("button");
    refresh.type = "button";
    refresh.className = "secondary";
    refresh.textContent = "Refresh Providers";
    const refreshStatus = document.createElement("p");
    refreshStatus.className = "subtle";
    refreshStatus.setAttribute("role", "status");
    const meter = document.createElement("div");
    meter.hidden = true;
    const source = document.createElement("p");
    source.className = "subtle";
    gameList.before(refresh, refreshStatus, meter, source);
    const coverage = document.createElement("p");
    coverage.className = "subtle";
    coverage.setAttribute("role", "status");
    button.parentElement.after(coverage);
    coverage.textContent = "Load Games to check available offers.";
    let games = [];
    let loaded = false;
    let poolSource = "";
    let gamesRequest = 0;
    let matchupPin = "";
    const selected = new Set();
    const kickoff = (value) => {
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? "Time unavailable" : new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", hour: "numeric", minute: "2-digit",
      }).format(date) + " ET";
    };
    const updateSummary = () => {
      gameSummary.textContent = selected.size ? `${selected.size} game${selected.size === 1 ? "" : "s"} selected` :
        loaded ? `${games.length} game${games.length === 1 ? "" : "s"} today` : "All games today";
      const pool = games.filter((game) => !selected.size || selected.has(game.key));
      const players = new Set(pool.flatMap((game) => game.supported_player_keys || [])).size;
      const legs = Number($(`${key}-generator-legs`)?.value || 0);
      if (loaded && legs && players <= legs) {
        const origin = poolSource === "briefing_preview" ? " in briefing preview" : " listed";
        gameSummary.textContent += ` · ${players} players with supported offers${origin} for ${legs} legs`;
        gameSummary.textContent += poolSource === "briefing_preview"
          ? " · Refresh Providers for more coverage"
          : players < legs ? " · Add games or reduce card size" : " · No spare spots if all qualify";
      }
      gameList.dataset.selectedGames = [...selected].sort().join(",");
    };
    $(`${key}-generator-legs`)?.addEventListener("change", updateSummary);
    const renderGames = () => {
      const visible = games.filter((game) => !timeSelect.value || game.kickoff === timeSelect.value);
      gameList.innerHTML = visible.map((game) => {
        const label = sportSelect.value === "All Sports" ? `${game.sport} · ${game.game}` : game.game;
        const players = Number(game.supported_player_count || 0);
        return `<label class="generator-game-option"><input type="checkbox" value="${escapeHtml(game.key)}" ${selected.has(game.key) ? "checked" : ""}><span>${escapeHtml(label)}<small>${escapeHtml(game.kickoff)} · ${players} player${players === 1 ? "" : "s"} with supported offers</small></span></label>`;
      }).join("") || `<p class="subtle">${games.length ? "No games at this kickoff time." : "No same-day games in the current provider snapshot. Refresh Providers, then try again."}</p>`;
      gameList.querySelectorAll('input[type="checkbox"]').forEach((checkbox) => checkbox.addEventListener("change", () => {
        matchupPin = "";
        delete gameList.dataset.matchupUnavailable;
        if (checkbox.checked && selected.size >= 64) {
          checkbox.checked = false;
          return;
        }
        if (checkbox.checked) selected.add(checkbox.value);
        else selected.delete(checkbox.value);
        updateSummary();
      }));
    };
    sportSelect.addEventListener("change", () => {
      statSelect.value = "";
      updateStats();
      matchupPin = "";
      delete gameList.dataset.matchupUnavailable;
      games = [];
      loaded = false;
      poolSource = "";
      selected.clear();
      timeSelect.innerHTML = '<option value="">All kickoff times</option>';
      source.textContent = "";
      coverage.textContent = "Checking available offers…";
      gameList.textContent = "Load games to choose matchups.";
      updateSummary();
      void loadGames(false);
    });
    for (const suffix of ["direction", "line-mode", "stat"]) {
      $(`${key}-generator-${suffix}`)?.addEventListener("change", () => {
        const results = $(`${key}-suggestions-list`);
        if (suffix === "stat" && results) results.textContent = "";
        coverage.textContent = "Checking offers for this filter...";
        void loadGames(false);
      });
    }
    timeSelect.addEventListener("change", () => {
      matchupPin = "";
      delete gameList.dataset.matchupUnavailable;
      selected.clear();
      if (timeSelect.value) {
        games.filter((game) => game.kickoff === timeSelect.value).slice(0, 64).forEach((game) => selected.add(game.key));
      }
      updateSummary();
      renderGames();
    });
    document.querySelector(`[data-select-generator-games="${key}"]`)?.addEventListener("click", () => {
      matchupPin = "";
      delete gameList.dataset.matchupUnavailable;
      games.filter((game) => !timeSelect.value || game.kickoff === timeSelect.value).forEach((game) => {
        if (selected.size < 64) selected.add(game.key);
      });
      updateSummary();
      renderGames();
    });
    document.querySelector(`[data-clear-generator-games="${key}"]`)?.addEventListener("click", () => {
      matchupPin = "";
      delete gameList.dataset.matchupUnavailable;
      selected.clear();
      updateSummary();
      renderGames();
    });
    const loadGames = async (openPicker = true) => {
      const request = ++gamesRequest;
      const sport = sportSelect.value;
      const stat = statSelect.value;
      button.disabled = true;
      button.textContent = "Loading...";
      try {
        const lineMode = $(`${key}-generator-line-mode`)?.value || "";
        const direction = $(`${key}-generator-direction`)?.value || "Both";
        const query = new URLSearchParams({ platform: platforms[key], sport, line_mode: lineMode, direction, stat });
        const data = await api(`/api/entries/generator-games?${query}`, { timeoutMs: 30000 });
        if (request !== gamesRequest || sportSelect.value !== sport) return;
        updateStats(data.available_stats);
        poolSource = data.pool_source;
        const sourceLabel = {
          briefing_preview: "Briefing preview only. Player counts can be low because this list contains only shortlisted props.",
          provider_cache: "Cached provider offers. Direction and card rules may narrow these counts.",
          saved_provider_board: "Restored provider board. Refresh before using these offers for paid review.",
          unavailable: "No current provider offers or briefing preview for this selection.",
        }[data.pool_source] || "";
        const excluded = Number(data.unlisted_offer_count) || 0;
        const unsupported = Number(data.unsupported_listed_offer_count) || 0;
        const counts = data.coverage || {};
        coverage.textContent = `${Number(counts.supported_offers || 0)} supported offers · ${Number(counts.unique_players || 0)} players${data.board_saved_at ? ` · Saved ${formatDateTime(data.board_saved_at)}` : ""}${data.pool_source === "briefing_preview" ? " · Briefing preview only" : ""}`;
        source.textContent = sourceLabel + (["demon", "mixed"].includes(lineMode) ? " Posted Demon offers still need to pass projection and evidence checks." : "") + (excluded > 0
          ? ` Offers left out of this list: ${excluded} (date, matchup, or line selection rules).` : "") +
          (unsupported ? ` Listed offers not counted: ${unsupported} (missing player or line, or unsupported stat).` : "");
        games = (data.games || []).map((game) => ({ ...game, kickoff: kickoff(game.game_time) }));
        loaded = true;
        const available = new Set(games.map((game) => game.key));
        if (matchupPin) {
          selected.clear();
          if (available.has(matchupPin)) selected.add(matchupPin);
          gameList.dataset.matchupUnavailable = available.has(matchupPin) ? "" : "true";
          if (!selected.size) coverage.textContent = "No matching offers for this game and your filters. Change filters or explicitly clear the game.";
        }
        const times = [...new Set(games.map((game) => game.kickoff))];
        const previousTime = timeSelect.value;
        timeSelect.innerHTML = '<option value="">All kickoff times</option>' + times.map((time) =>
          `<option value="${escapeHtml(time)}">${escapeHtml(time)}</option>`
        ).join("");
        if (times.includes(previousTime)) timeSelect.value = previousTime;
        updateSummary();
        renderGames();
        if (picker && openPicker) picker.open = true;
        if (!games.length && openPicker) $(`${key}-suggestions-list`).textContent = stat
          ? "No games match this stat and the current filters."
          : "No same-day games are in the current provider snapshot. Refresh Providers, then load games again.";
      } catch (error) {
        if (request !== gamesRequest || sportSelect.value !== sport) return;
        source.textContent = "";
        coverage.textContent = "Offer coverage unavailable. Try Load Games again.";
        games = [];
        loaded = false;
        if (matchupPin) gameList.dataset.matchupUnavailable = "true";
        updateSummary();
        gameList.innerHTML = `<p class="subtle">Could not load today’s games: ${escapeHtml(humanizeErrorText(error.message))}</p>`;
        if (picker && openPicker) picker.open = true;
      } finally {
        if (request === gamesRequest) {
          button.disabled = false;
          button.textContent = "Load Games";
        }
      }
    };
    button.addEventListener("click", () => loadGames());
    document.addEventListener("edgeiq:game-to-generator", (event) => {
      if (event.detail.key !== key) return;
      if (![...sportSelect.options].some((option) => option.value === event.detail.sport)) return;
      sportSelect.value = event.detail.sport;
      sportSelect.dispatchEvent(new Event("change"));
      matchupPin = event.detail.gameKey || "__unmatched__";
      gameList.dataset.matchupUnavailable = "true";
      void loadGames(true);
    });
    document.querySelector(`[data-provider-generator-tab="${key}"]`)?.addEventListener("click", () => {
      if (!loaded && !button.disabled) void loadGames(false);
    });
    document.querySelectorAll('[data-entry-mode="generate"], [data-workspace="entry-generator"] [data-workspace-tab="best"]')
      .forEach((tab) => tab.addEventListener("click", () => requestAnimationFrame(() => {
        if (button.getClientRects().length && !loaded && !button.disabled) void loadGames(false);
      })));
    refresh.addEventListener("click", async () => {
      const sport = sportSelect.value;
      const platform = platforms[key];
      refresh.disabled = true;
      meter.hidden = false;
      const render = (job) => {
        meter.innerHTML = refreshProgressMarkup(job, `${platform} refresh progress`);
        const phase = job.phase || "Refreshing providers…";
        if (refreshStatus.textContent !== phase) refreshStatus.textContent = phase;
      };
      render({ status: "queued", phase: `Refreshing ${platform} · ${sport}…` });
      try {
        const job = await runProviderRefresh(platform, sport, render);
        refreshStatus.textContent = job.result?.message || "Provider refresh complete.";
        if (sportSelect.value === sport && !button.disabled) await loadGames();
      } catch (error) {
        meter.hidden = true;
        refreshStatus.textContent = humanErrorMessage(error, "Provider refresh did not finish. Try again.");
      } finally {
        refresh.disabled = false;
      }
    });
    updateSummary();
  });
}

function jumpToWorkspace(button) {
  const [workspaceId, paneName] = String(button?.dataset.workspaceJump || "").split(":");
  const root = document.querySelector(`[data-workspace="${workspaceId}"]`);
  const view = root?.closest(".view");
  const tab = root?.querySelector(`[data-workspace-tab="${paneName}"]`);
  if (root?.hasAttribute("data-advanced-only") || tab?.hasAttribute("data-advanced-only")) {
    document.querySelector('[data-display-mode="advanced"]')?.click();
  }
  if (root?.tagName === "DETAILS") root.open = true;
  activateWorkspace(root, paneName, { load: false });
  if (view) setView(view.id);
  activateWorkspace(root, paneName, { focus: true });
  button?.closest(".consumer-more")?.removeAttribute("open");
}

function setResearchToolValue(id, value) {
  const field = $(id);
  if (!field || value === "") return;
  if (field.tagName === "SELECT") {
    const available = [...field.options].some((option) => option.value === value);
    if (!available) return;
  }
  field.value = value;
}

function runFullResearch(event) {
  event.preventDefault();
  const player = $("research-context-player").value.trim();
  const stat = $("research-context-stat").value.trim();
  const sport = $("research-context-sport").value;
  const platform = $("research-context-platform").value;
  const line = $("research-context-line").value;
  if (!player || !stat) {
    $("research-context-status").textContent = "Enter both a player and stat to run research.";
    return;
  }
  ["assist-player", "hit-player", "shop-player", "consensus-player", "movement-player"].forEach((id) => setResearchToolValue(id, player));
  ["assist-stat", "hit-stat", "shop-stat", "consensus-stat", "movement-stat"].forEach((id) => setResearchToolValue(id, stat));
  ["assist-sport", "shop-sport", "consensus-sport"].forEach((id) => setResearchToolValue(id, sport));
  ["shop-platform", "consensus-platform", "movement-platform"].forEach((id) => setResearchToolValue(id, platform));
  ["assist-line", "hit-line"].forEach((id) => setResearchToolValue(id, line));
  $("research-context-status").textContent = line
    ? "Running projection, hit-rate, and player-context analysis..."
    : "Running player context. Add a line to include projection and hit-rate analysis.";
  loadPlayerResearch(event);
  saveResearchHistory({ player, stat, sport, platform, line: line ? Number(line) : null }).catch(() => {});
  trackProductEvent("research_run", "prop", `${player}|${stat}`, { sport, platform });
}

let researchMatchup = null;

function researchCandidates(ignoreMatchup = false) {
  if (researchMatchup && !ignoreMatchup) return researchMatchup.offers;
  const briefing = state.dailyBriefing || {};
  const sectionProps = Object.values(briefing.sections || {}).flatMap((cards) =>
    (cards || []).flatMap((card) => card.props || []));
  const rows = [...(briefing.top_opportunities || []), ...sectionProps];
  return [...new Map(rows.filter((row) => row?.player).map((row) => [
    `${String(row.player).toLowerCase()}|${String(row.stat || "").toLowerCase()}|${String(row.platform || "").toLowerCase()}`,
    row,
  ])).values()];
}

function refreshResearchSuggestions() {
  const playerList = $("research-player-options");
  const statList = $("research-stat-options");
  if (!playerList || !statList) return;
  const selectedSport = $("research-context-sport")?.value;
  const rows = researchCandidates().filter((row) => !selectedSport || String(row.sport || "").toUpperCase() === selectedSport.toUpperCase());
  const players = [...new Set(rows.map((row) => row.player))].sort();
  playerList.innerHTML = players.map((player) => `<option value="${escapeHtml(player)}"></option>`).join("");
  const selectedPlayer = $("research-context-player")?.value.trim().toLowerCase();
  const selectedPlatform = $("research-context-platform")?.value;
  const matching = rows.filter((row) => (!selectedPlayer || String(row.player).toLowerCase() === selectedPlayer)
    && (!selectedPlatform || selectedPlatform === "Both" || String(row.platform || "").toLowerCase() === selectedPlatform.toLowerCase()));
  const stats = [...new Set(matching.map((row) => row.stat).filter(Boolean))].sort();
  statList.innerHTML = stats.map((stat) => `<option value="${escapeHtml(stat)}"></option>`).join("");
  const preview = $("research-selection-preview");
  if (!preview) return;
  const selectedStat = $("research-context-stat")?.value.trim().toLowerCase();
  const selection = selectedPlayer && matching.find((row) => !selectedStat || String(row.stat || "").toLowerCase() === selectedStat);
  const lineList = $("research-line-options");
  if (lineList) {
    const lines = [...new Set(matching.filter((row) => !selectedStat || String(row.stat || "").toLowerCase() === selectedStat)
      .map((row) => Number(row.line)).filter(Number.isFinite))].sort((a, b) => a - b);
    lineList.innerHTML = lines.map((line) => `<option value="${line}"></option>`).join("");
  }
  preview.hidden = !selection;
  if (!selection) return;
  const sample = Number(selection.espn?.sample_size || selection.espn_sample_size || selection.hit_rate?.sample_size || 0);
  preview.innerHTML = `
    <div><strong>${escapeHtml(selection.player)}</strong><span>${escapeHtml(selection.team || "Team unavailable")} · ${escapeHtml(selection.game || selection.matchup || "Matchup unavailable")}</span></div>
    <div><strong>${escapeHtml(selection.platform || "Provider")}</strong><span>${escapeHtml(selection.stat || "Select a stat")} · ${sample ? `${sample} verified games` : "History depth pending"}</span></div>
  `;
}

function trackProductEvent(eventName, entityType = "", entityId = "", metadata = {}) {
  api("/api/experience/events", { method: "POST", body: JSON.stringify({ event_name: eventName, entity_type: entityType, entity_id: String(entityId || ""), metadata }) }).catch(() => {});
}

async function saveResearchHistory(payload) {
  await api("/api/experience/research-history", { method: "POST", body: JSON.stringify({ ...payload, summary: {} }) });
  await loadResearchHistory();
}

async function loadResearchHistory() {
  if (!$("research-history-list")) return;
  const data = await api("/api/experience/research-history?limit=8");
  $("research-history-list").innerHTML = (data.history || []).map((item) => `<button class="research-history-item secondary" type="button" data-research-id="${item.id}"><strong>${escapeHtml(item.player)}</strong><span>${escapeHtml(item.stat)} · ${escapeHtml(item.sport || "Sport")}${item.line == null ? "" : ` · ${item.line}`}</span></button>`).join("") || `<span class="subtle">Run research once and it will be saved here.</span>`;
  document.querySelectorAll("[data-research-id]").forEach((button) => {
    button.addEventListener("click", () => restoreResearchHistory((data.history || []).find((item) => Number(item.id) === Number(button.dataset.researchId)) || {}));
  });
}

async function syncSeasonHistory() {
  const sport = $("research-context-sport").value;
  const fullHistory = $("season-history-full").checked;
  const data = await api(`/api/players/season-history/sync?sport=${encodeURIComponent(sport)}&full_history=${fullHistory}`, { method: "POST" });
  $("season-history-status").textContent = ` ${humanizeCopilotText(data.message)}`;
  if (data.accepted || (data.sport === sport && ["running", "queued"].includes(data.state))) {
    window.setTimeout(() => pollSeasonHistoryStatus(sport), 2500);
  }
}

async function pollSeasonHistoryStatus(sport) {
  if ($("research-context-sport").value !== sport) return;
  try {
    const data = await api(`/api/players/season-history/status?sport=${encodeURIComponent(sport)}`);
    if ($("research-context-sport").value !== sport) return;
    $("season-history-status").textContent = ` ${humanizeCopilotText(data.message)}`;
    if (["running", "queued"].includes(data.state)) window.setTimeout(() => pollSeasonHistoryStatus(sport), 2500);
  } catch {
    $("season-history-status").textContent = " Progress could not be retrieved. Saved results are retained; retry Update Selected Sport to reconnect.";
  }
}

function restoreResearchHistory(item) {
  $("research-context-player").value = item.player || "";
  $("research-context-stat").value = item.stat || "";
  setResearchToolValue("research-context-sport", item.sport || "");
  setResearchToolValue("research-context-platform", item.platform || "");
  $("research-context-line").value = item.line ?? "";
  $("research-context-form").requestSubmit();
}

function setView(viewId, { showBuilder = false } = {}) {
  if (viewId !== "props" && !$(viewId)?.classList.contains("view")) return;
  if (viewId === "props") {
    viewId = "tools";
    const advancedSignals = $("decision-desk");
    if (advancedSignals) advancedSignals.open = true;
    activateWorkspace(advancedSignals, "board", { load: false });
  }
  document.querySelectorAll(".view").forEach((view) => view.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((button) => button.classList.remove("active"));
  document.querySelectorAll(".nav-item[aria-current]").forEach((button) => button.removeAttribute("aria-current"));
  $(viewId).classList.add("active");
  if (viewId === "entries" && typeof syncEntryActionLabels === "function") syncEntryActionLabels();
  if (viewId === "entries" && showBuilder) {
    document.querySelector('[data-entry-mode="build"]')?.click();
  }
  document.querySelectorAll(`[data-view="${viewId}"]`).forEach((button) => {
    button.classList.add("active");
    button.setAttribute("aria-current", "page");
  });
  const navButton = document.querySelector(`[data-view="${viewId}"]`);
  const titles = { dashboard: "Today", games: "Games", entries: "Entry", performance: "Results", analysis: "Research", systems: "System + Settings", tools: "Ask EdgeIQ", bets: "Results · Ledger", "best-lines": "Best Lines" };
  $("view-title").textContent = titles[viewId] || navButton?.textContent || viewId;
  if (state.providerHealth) renderGlobalHealthStrip(state.providerHealth.providers, state.providerHealth.summary, state.providerHealth.operations);
  loadViewData(viewId);
  const workspace = $(viewId).matches("[data-workspace]") ? $(viewId) : $(viewId).querySelector("[data-workspace]");
  const activeWorkspaceTab = workspace?.querySelector("[data-workspace-tab].active");
  if (workspace && activeWorkspaceTab) {
    loadWorkspacePaneData(workspace, activeWorkspaceTab.dataset.workspaceTab);
  }
}

document.addEventListener("edgeiq:game-to-props", (event) => {
  const sport = String(event.detail?.sport || "");
  const game = String(event.detail?.game || "");
  if (!sport || !game) return;
  setView("analysis");
  $("research-context-sport").value = sport;
  $("research-context-player").value = "";
  $("research-context-stat").value = "";
  $("research-context-line").value = "";
  loadResearchMatchup(sport, game, event.detail?.start);
});

document.addEventListener("edgeiq:build-for-game", (event) => {
  const { sport, offers } = event.detail;
  const key = document.querySelector("[data-provider-generator-tab].active")?.dataset.providerGeneratorTab || "prizepicks";
  const platform = { prizepicks: "PrizePicks", underdog: "Underdog", draftkings: "DraftKings Pick6", sleeper: "Sleeper" }[key];
  const keys = [...new Set(offers.filter((offer) => offer.platform === platform).map((offer) => offer.generator_key).filter(Boolean))];
  document.querySelector('[data-display-mode="advanced"]')?.click();
  setView("entries");
  document.querySelector('[data-entry-mode="generate"]')?.click();
  document.querySelector('[data-workspace="entry-generator"] [data-workspace-tab="best"]')?.click();
  document.querySelector(`[data-provider-generator-tab="${key}"]`)?.click();
  document.dispatchEvent(new CustomEvent("edgeiq:game-to-generator", {
    detail: { key, sport, gameKey: keys.length === 1 ? keys[0] : "" },
  }));
});

async function loadResearchMatchup(sport, game, start = "") {
  const active = { sport, game, start, offers: [] };
  researchMatchup = active;
  const picker = $("research-matchup-player");
  $("research-matchup-filter").hidden = false;
  $("retry-research-matchup").hidden = true;
  $("research-context-player").readOnly = true;
  picker.replaceChildren(new Option("Loading matchup players…", ""));
  picker.disabled = true;
  $("research-context-status").textContent = `Loading players for ${game}…`;
  refreshResearchSuggestions();
  function renderOffers(offers, source) {
    active.offers = offers;
    const players = [...new Set(offers.map((row) => row.player))].sort();
    picker.replaceChildren(new Option("Choose a player", ""), ...players.map((name) => new Option(name, name)));
    picker.disabled = !players.length;
    $("research-context-status").textContent = players.length
      ? `${game} · ${players.length} players from ${source}. Not a full roster.`
      : `${game} · No matching cached offers. Clear the matchup to research a player manually.`;
    refreshResearchSuggestions();
  }
  try {
    const query = new URLSearchParams({sport, game});
    if (start) query.set("start", start);
    const data = await api(`/api/research/matchup-offers?${query}`);
    if (researchMatchup !== active) return;
    renderOffers(data.offers || [], "cached offers");
  } catch {
    if (researchMatchup === active) {
      const key = (label) => String(label || "").toUpperCase().split(/@|\s+VS\.?\s+/)
        .map((part) => part.replace(/[^A-Z0-9]/g, "")).sort().join("@");
      const matchupKey = key(game);
      const offers = researchCandidates(true).filter((row) =>
        row.sport === sport && matchupKey.includes("@") && key(row.game) === matchupKey
        && (!start || Math.abs(Date.parse(row.game_time) - Date.parse(start)) <= 1800000));
      if (offers.length) {
        renderOffers(offers, "the saved briefing");
        return;
      }
      picker.replaceChildren(new Option("Players unavailable", ""));
      $("retry-research-matchup").hidden = false;
      $("research-context-status").textContent = `${game} · Matchup lookup failed. Retry or search manually. If this persists after an update, restart the desktop app.`;
    }
  }
}

function clearResearchMatchup() {
  if (!researchMatchup) return;
  researchMatchup = null;
  $("research-matchup-filter").hidden = true;
  $("research-context-player").readOnly = false;
  $("research-context-status").textContent = "Matchup filter cleared.";
  refreshResearchSuggestions();
}

function loadViewData(viewId) {
  if (viewId === "games") {
    window.EdgeIQGames?.selectSportFromBriefing(state.dailyBriefing);
    return window.EdgeIQGames?.load(false);
  }
  if (state.loadedViews.has(viewId)) return;
  state.loadedViews.add(viewId);
  const tasks = {
    // Results is a workspace. Its active Performance pane owns this fetch so
    // opening Results does not issue the same expensive report twice.
    performance: [],
    bets: [loadBets, loadGradingReport, loadLossReview, loadBankrollTransactions],
    entries: [loadLossProtection, loadPreferences],
    analysis: [],
    systems: [loadRuntimeStatus, loadDataHealth, loadNotifications, loadProductAnalytics, loadDeployReadiness, loadRefreshSchedule],
  }[viewId] || [];
  if (!tasks.length) return;
  Promise.allSettled(tasks.map((task) => task())).then((results) => {
    const failed = results.flatMap((result, index) => result.status === "rejected" ? [index] : []);
    if (failed.length) {
      state.loadedViews.delete(viewId);
      const statusTargets = {
        bets: ["bets-status", "grading-report-status", "loss-review-status"],
      };
      const listTargets = {
        bets: [null, null, null, "bankroll-transaction-list"],
        systems: ["runtime-status-list", "data-health-list", "notification-list", "product-analytics-list", "deploy-readiness-list", "refresh-schedule-list"],
      };
      failed.forEach((index) => {
        const status = $(statusTargets[viewId]?.[index]);
        if (status) status.textContent = "Could not load this section. Use Refresh to try again.";
        const list = $(listTargets[viewId]?.[index]);
        if (list) list.innerHTML = '<p class="subtle" role="status">Could not load this section. Use Refresh to try again.</p>';
        console.warn(`${viewId} view refresh failed`, results[index].reason);
      });
    }
  });
}

function renderStats(stats) {
  const monthly = stats.monthly_performance || stats;
  const accuracy = monthly.recommendation_accuracy || {};
  const allAccuracy = accuracy.recommendations || accuracy.all_evaluated || {};
  const samples = accuracy.calibration_samples || {};
  const builder = accuracy.builder_cards || {};
  const scoreVersions = Object.entries(accuracy.high_score_by_version || {});
  const outcomeAudit = accuracy.recommendation_outcomes || accuracy.outcome_audit || {};
  const legs = outcomeAudit.verified_legs || {};
  const legDecisions = Number(legs.wins || 0) + Number(legs.losses || 0);
  const standard = accuracy.recommendation_standard_lines || accuracy.standard_lines || {};
  const standardRate = (record, label) => {
    const wins = Number(record?.wins || 0);
    const decisions = wins + Number(record?.losses || 0);
    return `<div><strong>${decisions ? pct(100 * wins / decisions) : "No decisions"}</strong>
      <span>${label} · ${wins} / ${decisions}</span></div>`;
  };
  const paper = monthly.paper || {};
  if ($("today-performance-period")) {
    $("today-performance-period").textContent = `${monthly.label || "This month"} results · live bankroll and exposure`;
  }
  const items = [
    { label: "Record", value: monthly.record, icon: "▥", tone: "neutral" },
    { label: "Win %", value: monthly.wins + monthly.losses ? pct((monthly.wins / (monthly.wins + monthly.losses)) * 100) : "0.0%", icon: "◎", tone: "positive" },
    { label: "Net Profit", value: money(monthly.profit), icon: "$", tone: Number(monthly.profit || 0) >= 0 ? "positive" : "negative" },
    { label: "ROI", value: pct(monthly.roi), icon: "↗", tone: Number(monthly.roi || 0) >= 0 ? "positive" : "negative" },
    { label: "Bankroll", value: money(stats.bankroll), icon: "◈", tone: "blue" },
    { label: "Deposits (All Time)", value: money(stats.bankroll_transactions?.deposits), icon: "+", tone: "positive" },
    { label: "Withdrawals (All Time)", value: money(stats.bankroll_transactions?.withdrawals), icon: "-", tone: "warning" },
    { label: "Wagered", value: money(monthly.wagered), icon: "◆", tone: "purple" },
    { label: "Pending Entry Exposure", value: money(stats.pending_entry_exposure), icon: "⌁", tone: "warning" },
    { label: "Paper Calibration", value: `${paper.decisions || 0} decisions`, icon: "◇", tone: "purple" },
    { label: "Current Streak", value: monthly.current_streak > 0 ? `W${monthly.current_streak}` : monthly.current_streak < 0 ? `L${Math.abs(monthly.current_streak)}` : "-", icon: "↕", tone: monthly.current_streak >= 0 ? "positive" : "negative" },
    { label: "Max Drawdown", value: money(monthly.max_drawdown), icon: "↓", tone: Number(monthly.max_drawdown || 0) > 0 ? "negative" : "neutral" },
  ];
  const primaryLabels = new Set(["Bankroll", "Pending Entry Exposure", "Record", "Current Streak"]);
  const renderItem = (item) => `
    <div class="stat-card stat-${item.tone}">
      <span class="stat-icon">${item.icon}</span>
      <div>
        <div class="stat-label">${item.label}</div>
        <div class="stat-value">${item.value}</div>
      </div>
    </div>
  `;
  $("dashboard-stats").innerHTML = items.filter((item) => primaryLabels.has(item.label)).map(renderItem).join("");
  if ($("dashboard-stats-detail")) {
    $("dashboard-stats-detail").innerHTML = items.filter((item) => !primaryLabels.has(item.label)).map(renderItem).join("");
  }
  $("recommendation-accuracy").innerHTML = `
    <div class="recommendation-accuracy-header">
      <div>
        <h2>EdgeIQ Recommendation Accuracy</h2>
        <p>${escapeHtml(monthly.label || "This month")} · Cards placed this month</p>
      </div>
    </div>
    <div class="recommendation-accuracy-cohorts accuracy-sources">
      <section class="recommendation-accuracy-cohort" aria-label="EdgeIQ recommendations this month">
        <div class="recommendation-cohort-heading"><h3>${accuracy.recommendations ? "EdgeIQ recommendations" : "All evaluated cards"}</h3><strong>${Number(allAccuracy.decisions || 0) ? pct(allAccuracy.accuracy || 0) : "No results yet"}</strong></div>
        <div class="accuracy-grid">
          <div><strong>${allAccuracy.wins || 0}-${allAccuracy.losses || 0}</strong><span>Win/Loss</span></div>
          <div><strong>${allAccuracy.pending || 0}</strong><span>Pending</span></div>
          <div><strong>${allAccuracy.pushes || 0}</strong><span>Pushes</span></div>
          <div><strong>${allAccuracy.tracked || 0}</strong><span>Tracked</span></div>
        </div>
      </section>
      <section class="recommendation-accuracy-cohort" aria-label="Verified individual prop hit rate">
        <div class="recommendation-cohort-heading"><h3>Verified prop hit rate</h3><strong>${legDecisions ? pct(100 * legs.wins / legDecisions) : "No results yet"}</strong></div>
        <p>${legs.wins || 0} hits / ${legDecisions} distinct props · ${legs.conflicts || 0} conflicting results excluded</p>
      </section>
    </div>
    <div class="recommendation-accuracy-cohorts accuracy-sources">
      ${[["Automatic calibration samples", samples], ["Other evaluated cards", builder]].map(([name, record]) => `
        <section class="recommendation-accuracy-cohort">
          <h3>${name}</h3>
          <p>${record.wins || 0}–${record.losses || 0} · ${record.decisions ? pct(record.accuracy) : "No decisions"} · ${record.pending || 0} pending · ${record.pushes || 0} pushes</p>
        </section>`).join("")}
    </div>
    <h3>EdgeIQ Standard Lines <small class="subtle">${escapeHtml(monthly.label || "This month")}</small></h3>
    <p class="subtle">EdgeIQ recommendations placed this month. Props count once per mode, even on losing cards. Card wins use the settled result and require standard lines on every leg.</p>
    <div class="recommendation-accuracy-cohorts standard-line-summary">
      ${["paper", "paid"].map(mode => {
        const row = standard[mode] || {};
        return `<section class="recommendation-accuracy-cohort">
          <h3>${mode === "paper" ? "Paper" : "Paid"}</h3>
          <div class="accuracy-grid">
            ${standardRate(row.props, "Verified prop hits")}
            ${standardRate(row.cards, "Full-card wins")}
          </div>
          <p>${row.cards?.pending || 0} pending · ${row.cards?.pushes || 0} pushes · ${row.cards?.mixed_excluded || 0} nonstandard cards excluded</p>
        </section>`;
      }).join("")}
    </div>
    <details><summary>Standard lines · automatic calibration samples</summary>
      ${["paper", "paid"].map(mode => {
        const row = accuracy.sample_standard_lines?.[mode] || {};
        return `<h3>${mode === "paper" ? "Paper" : "Paid"}</h3><div class="accuracy-grid">
          ${standardRate(row.props, "Verified prop hits")}${standardRate(row.cards, "Full-card wins")}</div>`;
      }).join("")}
    </details>
    <details><summary>High EdgeIQ score 90+ · reviewed cards</summary>
      <p>Recommendations: ${accuracy.reviewed_high_recommendations?.wins || 0}–${accuracy.reviewed_high_recommendations?.losses || 0} · Calibration samples: ${accuracy.reviewed_high_samples?.wins || 0}–${accuracy.reviewed_high_samples?.losses || 0}</p>
      <p>Historical scores by version, all sources</p>
      ${scoreVersions.length ? `<ul>${scoreVersions.map(([version, record]) => `<li>${escapeHtml(version)}: ${record.wins}–${record.losses} · ${record.decisions ? pct(record.accuracy) : "No decisions"}</li>`).join("")}</ul>` : "<p>No comparable 90–100 scores yet.</p>"}
      <p>${accuracy.high_score_out_of_scale?.tracked || 0} cards scored above 100 are excluded from these comparisons.</p>
    </details>
    <details><summary>Card results and all-hit calibration</summary>
      <p>${outcomeAudit.decisions_with_unresolved_legs || 0} decided cards still have unresolved legs.</p>
      <ul>${(outcomeAudit.card_results || []).map((row) => `<li>${escapeHtml(row.mode)} · ${row.legs || "Unknown"} legs: ${row.wins}–${row.losses} (${pct(100 * row.wins / (row.wins + row.losses))})</li>`).join("")}</ul>
      <p>All-hit calibration excludes cards with voids, pushes, or unverified legs. It is not a payout win rate.</p>
      <ul>${(outcomeAudit.all_hit_calibration || []).map((row) => `<li>${escapeHtml(row.mode)} · ${row.legs} legs: ${pct(row.predicted_pct)} estimated, ${pct(row.observed_pct)} all hit · ${row.samples} cards · Brier ${row.brier}</li>`).join("")}</ul>
    </details>
    <p class="subtle">A reviewed score is not a hit probability. Historical generator ranks are not reviewed scores. All confidence buckets remain in calibration. Paper calibration: ${pct(paper.accuracy || 0)} from ${paper.decisions || 0} settled decisions.</p>
  `;
}

async function loadDashboard() {
  const stats = await api("/api/dashboard");
  renderStats(stats);
}

async function loadYesterdayHits() {
  const list = $("yesterday-hits-list");
  if (!list) return;
  list.innerHTML = '<div class="loading-skeleton"></div>';
  try {
    const data = await api("/api/results/yesterday-hits", { timeoutMs: 15000 });
    list.innerHTML = (data.sports || []).map((group) => `
      <section class="yesterday-hits-sport"><h3>${escapeHtml(group.sport)} <small>${(group.props || []).length} props</small></h3>
        ${(group.props || []).map((prop) => `<div class="yesterday-hit-row">
          <strong>${escapeHtml(prop.player || "Player unavailable")}</strong>
          <span>${escapeHtml(prop.direction || "Pick")} ${escapeHtml(prop.stat || "Stat")} ${prop.line == null ? "" : escapeHtml(prop.line)}</span>
          <span>${prop.actual == null ? "Final unavailable" : `Final ${escapeHtml(prop.actual)}`} · ${escapeHtml(prop.platform || "Provider")}</span>
          <small>${escapeHtml(prop.game || "Matchup unavailable")}${Number(prop.entries || 0) > 1 ? ` · ${Number(prop.entries)} tracked entries` : ""}</small>
        </div>`).join("")}</section>
    `).join("") || '<p class="subtle">No verified winning legs from yesterday\'s games are recorded yet. Pending finals will appear after settlement.</p>';
    if (data.truncated) list.insertAdjacentHTML("beforeend", '<p class="subtle">Showing the first 2,000 verified legs for this date.</p>');
  } catch (error) {
    list.innerHTML = `<p class="subtle">Yesterday's results could not load. ${escapeHtml(humanizeCopilotText(error?.message || "Try again shortly."))}</p>`;
  }
}

async function loadDailyBriefing(options = {}) {
  const refresh = Boolean(options.refresh);
  $("daily-briefing-status").textContent = refresh
    ? "Rebuilding confirmed props, calibration gaps, timing, and bankroll..."
    : "Loading cached morning card...";
  const platform = $("props-platform").value;
  const sport = $("today-sport")?.value || $("props-sport").value;
  const params = new URLSearchParams({ platform, sport });
  if (refresh) params.set("refresh", "true");
  if (!refresh) params.set("cached_only", "true");
  const data = await api(`/api/daily-briefing?${params.toString()}`);
  state.dailyBriefing = data;
  renderDailyBriefing(data);
  await maybeAutoStartDailyScan(data);
}

async function startDailyBriefingScan({ refreshProviders = false } = {}) {
  $("daily-briefing-status").textContent = refreshProviders
    ? "Refreshing provider offers, then rebuilding today's briefing in the background..."
    : "Refreshing today's briefing in the background...";
  const platform = $("props-platform").value;
  const sport = $("today-sport")?.value || $("props-sport").value;
  const params = new URLSearchParams({ platform, sport });
  if (refreshProviders) params.set("refresh_providers", "true");
  try {
    const scan = await api(`/api/daily-briefing/scan?${params.toString()}`, { method: "POST" });
    state.dailyScanPollStartedAt = Date.now();
    renderDailyScanStatus({ current: scan, runs: [] });
    pollDailyScanStatus(true);
  } catch (error) {
    if (String(error.message || "").includes("Another briefing scan is running")) {
      state.dailyScanAutoStartedFor = "";
      await loadDailyScanStatus();
      $("daily-briefing-status").textContent = "Another sport is refreshing. Your selected sport will refresh when it finishes.";
      return;
    }
    $("daily-briefing-status").textContent = error.message || "The briefing could not start. Try again shortly.";
    throw error;
  }
}

async function loadBriefingSchedule() {
  const status = $("briefing-schedule-status");
  status.textContent = "Loading schedule...";
  try {
    const data = await api("/api/automation/refresh-schedule");
    const rule = data.schedule?.daily_briefing || "";
    $("briefing-schedule-enabled").checked = Boolean(rule);
    $("briefing-schedule-time").value = rule || "09:00";
    const run = data.jobs?.find((job) => job.key === "daily_briefing");
    if (!rule) {
      status.textContent = "Off · Morning provider refresh still updates the briefing.";
    } else if (run?.last_status?.state === "failed") {
      status.textContent = `Daily at ${rule} ET · Last attempt failed; retry scheduled.`;
    } else {
      status.textContent = `Daily at ${rule} ET${run?.last_run ? ` · Last run ${formatDateTime(run.last_run)}` : ""}`;
    }
  } catch (error) {
    status.textContent = "Schedule unavailable. Please try again.";
  }
}

async function saveBriefingSchedule() {
  const status = $("briefing-schedule-status");
  const enabled = $("briefing-schedule-enabled").checked;
  const time = $("briefing-schedule-time").value;
  if (enabled && !time) {
    status.textContent = "Choose a time before enabling the daily refresh.";
    return;
  }
  try {
    await api("/api/automation/refresh-schedule", {
      method: "POST", body: JSON.stringify({ daily_briefing: enabled ? time : "" }),
    });
    await loadBriefingSchedule();
  } catch (error) {
    status.textContent = "Could not save the schedule. Please try again.";
  }
}

async function maybeAutoStartDailyScan(briefing) {
  const cache = briefing?.cache || {};
  const needsScan = Boolean(cache.cached_only || cache.requires_refresh || cache.stale);
  const scanKey = `${$("props-platform")?.value || "PrizePicks"}:${$("today-sport")?.value || $("props-sport")?.value || "All Sports"}`;
  if (!needsScan || state.dailyScanAutoStartedFor === scanKey) return;
  try {
    await loadDailyScanStatus();
  } catch (error) {
    console.warn("Daily briefing scan status could not be checked", error);
    return;
  }
  const status = document.querySelector("[data-daily-scan-status]")?.dataset.dailyScanStatus;
  if (["scanning_props", "analyzing_games", "building_entries"].includes(status)) return;
  const failedAt = Date.parse(state.dailyScanCurrent?.completed_at || state.dailyScanCurrent?.updated_at || "");
  if (status === "failed" && Number.isFinite(failedAt) && Date.now() - failedAt < 3600000) return;
  state.dailyScanAutoStartedFor = scanKey;
  startDailyBriefingScan().catch((error) => {
    state.dailyScanAutoStartedFor = "";
    console.warn("Daily briefing auto scan failed", error);
  });
}

async function loadDailyScanStatus({ startPolling = true } = {}) {
  const platform = $("props-platform").value;
  const sport = $("today-sport")?.value || $("props-sport").value;
  const params = new URLSearchParams({ platform, sport });
  let data = await api(`/api/daily-briefing/scan-status?${params.toString()}`);
  const activeStatuses = ["scanning_props", "analyzing_games", "building_entries"];
  if (!activeStatuses.includes(data.current?.status)) {
    const shared = await api("/api/daily-briefing/scan-status?platform=");
    if (activeStatuses.includes(shared.current?.status)) data = shared;
  }
  renderDailyScanStatus(data);
  const status = data.current?.status;
  if (startPolling && activeStatuses.includes(status)) {
    pollDailyScanStatus();
  }
}

function pollDailyScanStatus(immediate = false) {
  if (state.dailyScanPoll) window.clearTimeout(state.dailyScanPoll);
  const generation = (state.dailyScanPollGeneration || 0) + 1;
  state.dailyScanPollGeneration = generation;
  if (!state.dailyScanPollStartedAt) state.dailyScanPollStartedAt = Date.now();
  const tick = async () => {
    if (generation !== state.dailyScanPollGeneration) return;
    try {
      await loadDailyScanStatus({ startPolling: false });
    } catch (error) {
      if (generation !== state.dailyScanPollGeneration) return;
      $("daily-briefing-status").textContent = `Could not check the briefing scan: ${error.message}`;
      if (Date.now() - Number(state.dailyScanPollStartedAt || Date.now()) < 300000) {
        state.dailyScanPoll = window.setTimeout(tick, 10000);
      }
      return;
    }
    if (generation !== state.dailyScanPollGeneration) return;
    const status = document.querySelector("[data-daily-scan-status]")?.dataset.dailyScanStatus;
    if (["scanning_props", "analyzing_games", "building_entries"].includes(status)) {
      const elapsed = Date.now() - Number(state.dailyScanPollStartedAt || Date.now());
      if (elapsed >= 300000) {
        $("daily-briefing-status").textContent = "The briefing is still working in the background. You can return to Today later.";
        return;
      }
      state.dailyScanPoll = window.setTimeout(tick, elapsed >= 180000 ? 10000 : 2500);
    } else if (status === "ready") {
      try {
        await loadDailyBriefing();
      } catch (error) {
        $("daily-briefing-status").textContent = `The scan finished, but the briefing could not load: ${error.message}`;
      }
    } else if (status === "failed") {
      $("daily-briefing-status").textContent = state.dailyScanCurrent?.message
        || "The briefing could not finish. Check Provider Health, then try again.";
    }
  };
  state.dailyScanPoll = window.setTimeout(tick, immediate ? 400 : 2500);
}

function refreshProgressEstimate(job, now = Date.now()) {
  const parsed = Number(job.progress);
  const progress = job.status === "complete" || job.status === "ready" ? 100 :
    Math.max(0, Math.min(99, Number.isFinite(parsed) ? Math.round(parsed) : 0));
  const started = Date.parse(job.started_at || "");
  const updated = Date.parse(job.progress_updated_at || job.updated_at || "");
  const elapsed = Math.max(0, (now - started) / 1000);
  if (progress === 100) return { progress, timer: "Complete" };
  if (["queued", "waiting"].includes(job.status)) return { progress, timer: "Waiting to start" };
  if (["failed", "canceled"].includes(job.status)) return { progress, timer: job.status === "failed" ? "Refresh failed" : "Canceled" };
  if (!Number.isFinite(elapsed) || progress < 20 || !Number.isFinite(updated) || updated < started) {
    return { progress, timer: "Estimating time remaining…" };
  }
  const estimatedEnd = started + (updated - started) * 100 / progress;
  const remaining = Math.ceil((estimatedEnd - now) / 1000);
  if (remaining <= 0 || now - updated > 30000) return { progress, timer: "Still working · estimate unavailable" };
  const clock = `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}`;
  return { progress, timer: `About ${clock} remaining` };
}

function refreshProgressMarkup(job, label) {
  const { progress, timer } = refreshProgressEstimate(job);
  return `<div class="refresh-progress-meta"><strong>${progress}%</strong><span>${escapeHtml(timer)}</span></div>
    <progress class="refresh-progress-meter" aria-label="${escapeHtml(label)}" max="100" value="${progress}"></progress>`;
}

function renderDailyScanStatus(data) {
  const current = data.current || {};
  state.dailyScanCurrent = current;
  const runs = data.runs || [];
  const status = current.status || "not_run_today";
  const progress = $("today-briefing-progress");
  if (progress) {
    progress.hidden = !["queued", "running", "failed"].includes(status);
    progress.innerHTML = progress.hidden ? "" : refreshProgressMarkup(current, "Briefing refresh progress");
  }
  if (status === "failed") {
    $("daily-briefing-status").textContent = current.message || "The briefing could not finish. Please try again.";
  }
  const summary = current.summary || {};
  const steps = current.steps || [];
  $("daily-scan-status").classList.remove("muted-card");
  $("daily-scan-status").innerHTML = `
    <div class="scan-status-card" data-daily-scan-status="${escapeHtml(status)}">
      <div class="scan-status-head">
        <div>
          <span class="status-pill status-${status === "ready" ? "connected" : status === "failed" ? "error" : "degraded"}">${escapeHtml(current.status_label || friendlyStatus(status))}</span>
          <strong>${escapeHtml(current.message || "No Daily Briefing scan has run yet today.")}</strong>
        </div>
        <small>${current.updated_at ? `Updated ${formatDateTime(current.updated_at)}` : "Waiting for first scan"}</small>
      </div>
      ${status !== "not_run_today" ? refreshProgressMarkup(current, "Briefing refresh progress") : ""}
      <div class="scan-step-row">
        ${steps.map((step) => `<span class="scan-step scan-step-${escapeHtml(step.state || "pending")}">${escapeHtml(step.label)}</span>`).join("")}
      </div>
      <div class="scan-summary-row">
        <span>${Number(summary.analyzed_props || 0).toLocaleString()} props</span>
        <span>${Number(summary.games || 0).toLocaleString()} games</span>
        <span>${Number(summary.bet_cards || 0).toLocaleString()} bet cards</span>
        <span>${Number(summary.paper_cards || 0).toLocaleString()} paper cards</span>
      </div>
      ${runs.length ? `
        <details class="scan-run-log">
          <summary>Recent Scan Log</summary>
          <div>
            ${runs.slice(0, 5).map((run) => `
              <div class="scan-run-row">
                <span>${escapeHtml(run.status_label || friendlyStatus(run.status))}</span>
                <strong>${escapeHtml(run.summary?.headline || run.message || "Daily Briefing scan")}</strong>
                <small>${formatDateTime(run.completed_at || run.updated_at || run.started_at)}</small>
              </div>
            `).join("")}
          </div>
        </details>
      ` : ""}
    </div>
  `;
}

function friendlyModeLabel(mode) {
  const labels = {
    lockdown: "Protect",
    watch: "Protect",
    normal: "Ready",
    attack: "Ready",
    selective: "Selective",
  };
  return labels[String(mode || "").toLowerCase()] || "Ready";
}

function commandCenterSummary(data, protection) {
  if (protection?.active) {
    return "EdgeIQ is protecting your bankroll today. Paid entries stay paused unless a card clears recovery rules.";
  }
  const paid = (data.sections?.bet || []).length;
  if (paid) return `EdgeIQ found ${paid} paid card${paid === 1 ? "" : "s"} worth reviewing, with paper and watch ideas kept separate.`;
  if ((data.sections?.watch || []).length) return "No paid card cleared yet. The board has watch candidates that need one more confirmation.";
  return "No forced bets today. EdgeIQ will keep the board useful with games, paper calibration, and avoid signals.";
}

function renderNextActionCard(label, detail, view, targetId) {
  return `
    <button class="next-action-card" type="button" data-next-action-view="${escapeHtml(view)}" data-next-action-target="${escapeHtml(targetId || "")}">
      <strong>${escapeHtml(label)}</strong>
      <span>${escapeHtml(detail)}</span>
    </button>
  `;
}

function renderRecoveryProgress(protection) {
  const metrics = protection?.metrics || {};
  const trackedClv = Number(metrics.tracked_clv_legs || 0);
  const clvStep = trackedClv
    ? { label: "CLV Improving", value: Math.max(0, Math.min(100, 50 + Number(metrics.average_clv || 0) * 20)), detail: `${Number(metrics.average_clv || 0).toFixed(2)} avg · ${trackedClv} verified` }
    : { label: "CLV Building", value: 8, detail: `${Number(metrics.quarantined_clv_legs || 0)} legacy legs excluded` };
  const steps = [
    { label: "Final Stats Verified", value: Math.min(100, Number(metrics.verified_legs || 0) * 12), detail: `${Number(metrics.verified_legs || 0)} verified` },
    clvStep,
    { label: "Monthly ROI", value: Math.max(0, Math.min(100, 50 + Number(metrics.roi || 0) * 2)), detail: pct(metrics.roi || 0) },
  ];
  return `
    <div class="recovery-progress ${protection?.active ? "recovery-active" : "recovery-clear"}">
      <div class="suggestion-top">
        <div>
          <span class="pill">${protection?.active ? "Bankroll protection" : "Model ready"}</span>
          <strong>${escapeHtml(protection?.label || "Paid Entries Enabled")}</strong>
        </div>
        <span class="subtle">${Number(protection?.score || 100).toFixed(0)}/100</span>
      </div>
      <div class="recovery-step-grid">
        ${steps.map((step) => `
          <div class="recovery-step">
            <div><strong>${escapeHtml(step.label)}</strong><span>${escapeHtml(step.detail)}</span></div>
            <div class="progress-track"><span style="width:${Math.max(8, step.value)}%"></span></div>
          </div>
        `).join("")}
      </div>
    </div>
  `;
}

function renderDailyBriefing(data) {
  recordComparison("Today", (data.top_opportunities || []).map(prop => ({
    ...prop, recommendation_snapshot_id: prop.recommendation_snapshot_id || data.recommendation_snapshot_id,
  })));
  marketState.opportunitySelections.clear();
  const changeOutput = $("slate-change-output");
  if (changeOutput) changeOutput.innerHTML = window.EdgeIQSlateChanges?.render(data.slate_changes) || "Change details are unavailable. Refresh Today to try again.";
  const changeSummary = $("slate-change-panel")?.querySelector("summary");
  if (changeSummary) changeSummary.textContent = data.slate_changes?.available
    ? `Since your last refresh · ${Number(data.slate_changes.event_count || 0)} changes`
    : "Since your last refresh · waiting for comparison";
  const trackedSnapshot = data.snapshot_id || data.generated_at || "daily";
  if (state.lastTrackedBriefingSnapshot !== trackedSnapshot) {
    state.lastTrackedBriefingSnapshot = trackedSnapshot;
    trackProductEvent("recommendation_viewed", "briefing", trackedSnapshot);
  }
  const cacheLabel = data.cache?.stale
    ? `${data.cache.reason || "Saved briefing expired"} · refresh in progress or recommended`
    : data.cache?.hit
      ? `cached ${formatDateTime(data.cache.created_at)}`
      : "fresh scan";
  const requestedPlatform = data.requested_platform || data.platform;
  const providerFallback = data.provider_fallback || null;
  $("daily-briefing-status").textContent = `${data.sport} · ${requestedPlatform !== data.platform ? `${requestedPlatform} to ${data.platform} · ` : ""}Recommendations: ${cacheLabel}`;
  const health = data.summary?.model_health || {};
  const slate = data.summary?.slate || [];
  const riskOrder = { conservative: 0, balanced: 1, aggressive: 2 };
  const opportunities = window.EdgeIQReadyNow.prepare((data.top_opportunities || []).map((opportunity, sourceIndex) => ({
    ...opportunity,
    _sourceIndex: sourceIndex,
  }))).sort((a, b) =>
    (riskOrder[a.risk_profile?.key] ?? 2) - (riskOrder[b.risk_profile?.key] ?? 2)
    || Number(b.score || 0) - Number(a.score || 0));
  const readinessCounts = opportunities.reduce((counts, opportunity) => {
    counts[opportunity._readyLane] += 1;
    return counts;
  }, {ready: 0, paper: 0, review: 0});
  const defaultReadyLane = readinessCounts.ready || !readinessCounts.paper ? "ready" : "paper";
  const opportunityLaneCounts = opportunities.reduce((counts, opportunity) => {
    const lane = opportunity.risk_profile?.key || "aggressive";
    counts[lane] = (counts[lane] || 0) + 1;
    return counts;
  }, { conservative: 0, balanced: 0, aggressive: 0 });
  const suggestedEntries = data.suggested_entries || [];
  const gamesToday = data.games_today || [];
  const providerBadges = data.provider_badges || [];
  const providerAvailability = data.provider_availability || [];
  const sportAvailability = data.sport_availability || [];
  const selectedSportHealth = data.selected_sport_health || null;
  const currentOfferCount = providerAvailability.reduce((total, provider) => total + Number(provider.today_count || 0), 0);
  const verifiedOfferCount = Number(data.summary?.confirmed_props || 0);
  const unavailableProviders = providerAvailability.filter((provider) =>
    provider.last_attempt_at && Number(provider.verified_count || 0) === 0);
  const protection = data.loss_protection || {};
  const ev = Number(data.summary?.expected_value || 0);
  const mode = protection.active ? protection.mode || "watch" : (data.sections?.bet || []).length ? "attack" : "selective";
  const betCount = (data.sections?.bet || []).length;
  const watchCount = (data.sections?.watch || []).length;
  const paperCount = (data.sections?.paper || []).length;
  const avoidCount = (data.sections?.avoid || []).length;
  if ($("daily-greeting")) $("daily-greeting").textContent = data.user?.greeting || "Good Morning Joshua.";
  $("daily-briefing-summary").classList.remove("muted-card");
  $("daily-briefing-summary").innerHTML = `
    <div class="command-welcome">
      <div>
        <p class="eyebrow">Today Command Center</p>
        <h2>Today's Decision Plan</h2>
        <p>${escapeHtml(betCount
          ? `${betCount} paid candidate${betCount === 1 ? "" : "s"} cleared the current evidence and bankroll rules.`
          : (data.sections?.candidate || []).length
            ? "Today's strongest card is ready to review, but it has not cleared paid-entry checks."
            : "No paid entry meets today's requirements. EdgeIQ is keeping weaker ideas in paper and watch modes.")}</p>
      </div>
      <div class="command-mode ${protection.active ? "mode-protect" : "mode-ready"}">
        <span>${escapeHtml(friendlyModeLabel(mode))}</span>
        <strong>${protection.active ? Number(protection.score || 0).toFixed(0) : Number(health.trust_score || 0).toFixed(0)}/100</strong>
      </div>
    </div>
    <div class="command-next-grid advanced-briefing-detail">
      ${renderNextActionCard("Review Today's Best Card", betCount ? `${betCount} paid candidate${betCount === 1 ? "" : "s"} cleared` : (data.sections?.candidate || []).length ? "Strongest available card · not cleared for paid release" : "No current card available.", "dashboard", "daily-bet-list")}
      ${renderNextActionCard("Recheck Final Stats", "Clear unknowns before trusting calibration.", "performance", "entry-history-list")}
      ${renderNextActionCard("Create Paper Calibration", `${paperCount} paper idea${paperCount === 1 ? "" : "s"} available`, "dashboard", "daily-paper-list")}
      ${renderNextActionCard("View Loss Review", "See what EdgeIQ will avoid next.", "performance", "loss-review-list")}
    </div>
    <div class="briefing-terminal advanced-briefing-detail">
      <div class="briefing-terminal-main">
        <div class="briefing-terminal-kicker">Offer coverage</div>
        <div class="briefing-terminal-number">${readinessCounts.ready.toLocaleString()}</div>
        <div class="briefing-terminal-label">Ranked picks ready to add</div>
        <p>${currentOfferCount.toLocaleString()} provider offers · ${verifiedOfferCount.toLocaleString()} trackable offers in this scan</p>
        <p>${verifiedOfferCount
          ? `${Number(data.summary?.excluded_props || 0).toLocaleString()} offers excluded by freshness, identity, market, or evidence checks.`
          : currentOfferCount
            ? "No trackable offers in this scan. Provider inventory is still available for research."
            : "No current provider offers were returned for this filter. Refresh providers or change the sport."
        }</p>
      </div>
      <div class="briefing-terminal-side">
        <span class="health-orb">${Math.round(health.trust_score || 0)}</span>
        <small>${escapeHtml(health.status || "Model")}</small>
      </div>
    </div>
    <div class="provider-badge-row advanced-briefing-detail">
      ${providerBadges.map((badge) => `
        <span class="provider-badge provider-${escapeHtml(badge.status || "available")}">
          <strong>${escapeHtml(badge.name)}</strong>
          <small>${escapeHtml(badge.role)} · ${escapeHtml(badge.freshness)}</small>
        </span>
      `).join("")}
    </div>
    ${protection.active ? `
      <div class="loss-protection-banner">
        <div>
          <strong>${escapeHtml(protection.label || "Loss Protection Active")}</strong>
          <span>${escapeHtml((protection.reasons || [])[0] || "Paid entries are paused until recovery rules clear.")}</span>
        </div>
        <span>${escapeHtml(protection.mode || "watch")} · ${Number(protection.score || 0).toFixed(0)}/100</span>
      </div>
    ` : ""}
    ${providerFallback ? `
      <div class="research-only-board-notice provider-fallback-notice">
        <strong>Showing ${escapeHtml(providerFallback.active_platform)} instead</strong>
        <span>${escapeHtml(providerFallback.reason)}</span>
      </div>
    ` : ""}
    ${selectedSportHealth ? `
      <div class="today-sport-health status-${escapeHtml(selectedSportHealth.status || "unavailable")}">
        <div>
          <strong>${escapeHtml(selectedSportHealth.sport || data.sport || "All Sports")} · ${escapeHtml(selectedSportHealth.status_label || "Unavailable")}</strong>
          <span>${escapeHtml(selectedSportHealth.message || "Provider status is unavailable.")}</span>
        </div>
        <div class="button-row compact-button-row">
          ${selectedSportHealth.status !== "live" ? `<button class="secondary compact" type="button" data-today-status-action="refresh">Refresh providers</button>` : ""}
          ${selectedSportHealth.best_platform && data.requested_platform !== "Both" ? `<button class="secondary compact" type="button" data-today-status-action="best">Use Best Available</button>` : ""}
          ${selectedSportHealth.sport !== "All Sports" ? `<button class="secondary compact" type="button" data-today-status-action="all">All sports</button>` : ""}
        </div>
      </div>
    ` : ""}
    ${sportAvailability.length ? `
      <div class="today-coverage-panel advanced-briefing-detail">
        <div class="today-coverage-heading">
          <div>
            <strong>Available today</strong>
            <span>Provider inventory by sport. A tracking path does not mean a pick is ready to add.</span>
          </div>
        </div>
        <div class="today-coverage-grid">
          ${sportAvailability.map((row, index) => `
            <div class="today-coverage-row">
              <div>
                <strong>${escapeHtml(row.sport)}</strong>
                <span>${Number(row.today_count || 0).toLocaleString()} provider offers · ${Number(row.verified_count || 0).toLocaleString()} with a tracking path</span>
                <small>${escapeHtml((row.providers || []).map((provider) => provider.name).join(" · "))}</small>
              </div>
                <button class="secondary compact" data-today-coverage="${index}">View ${escapeHtml(row.sport)} board</button>
            </div>
          `).join("")}
        </div>
      </div>
    ` : ""}
    <div class="briefing-market-grid advanced-briefing-detail">
      <div class="briefing-market-section">
        <div class="briefing-section-title">Today's Slate</div>
        <div class="slate-ticker">
          ${slate.length ? slate.slice(0, 4).map((row) => `
            <div class="slate-tile">
              <strong>${Number(row.games || 0).toLocaleString()}</strong>
              <span>${escapeHtml(row.sport || "Sport")} Games</span>
              <small>${Number(row.props || 0).toLocaleString()} props</small>
            </div>
          `).join("") : `
            <div class="slate-tile">
              <strong>${Number(data.summary?.confirmed_props || 0).toLocaleString()}</strong>
              <span>Trackable offers in scan</span>
              <small>${Number(data.summary?.excluded_props || 0).toLocaleString()} filtered</small>
            </div>
          `}
        </div>
      </div>
      <div class="briefing-market-section">
        <div class="briefing-section-title">Risk Level</div>
        <div class="risk-ev-grid">
          <div>
            <strong>${escapeHtml(data.summary?.risk_level || "No Card")}</strong>
            <span>Risk Level</span>
          </div>
          <div>
            <strong>${ev > 0 ? "+" : ""}${pct(ev)}</strong>
            <span>Estimated EV</span>
          </div>
        </div>
        <div class="briefing-section-title compact-title">Suggested Entries</div>
        <div class="suggested-entry-row">
          ${suggestedEntries.map((entry) => `
            <button class="secondary suggested-entry-button" data-ai-prompt="${escapeHtml(entry.prompt)}">${escapeHtml(entry.label)}</button>
          `).join("")}
        </div>
      </div>
    </div>
    <details class="briefing-explore-drawer" open>
      <summary><span>Explore Today's Board</span><small>${opportunities.length} ranked props · ${gamesToday.length} games</small></summary>
      <div class="briefing-explore-body">
    ${unavailableProviders.length ? `
      <div class="research-only-board-notice">
        <strong>${escapeHtml(unavailableProviders.map((provider) => provider.name).join(" and "))} has no verified offers for this board</strong>
        <span>${escapeHtml(unavailableProviders.map((provider) => {
          const current = Number(provider.today_count || 0);
          const stale = Number(provider.stale_count || 0);
          return current
            ? `${provider.name} returned ${current.toLocaleString()} current offers${stale ? "; its provider cache is stale" : ""}, but EdgeIQ cannot settle them end to end yet.`
            : `${provider.name} did not return a current offer for this filter.`;
        }).join(" "))} You can review the research slate below, but no entry can be generated until verified offers are available.</span>
      </div>` : ""}
    <section id="opportunity-board" class="opportunity-board" aria-labelledby="opportunity-board-title">
      ${data.daily_agent?.coverage ? `<details class="daily-agent-summary"><summary>Daily Agent coverage</summary><dl class="edgeiq-score-components">${Object.entries(data.daily_agent.coverage).map(([key, count]) => `<div><dt>${escapeHtml(key.replaceAll("_", " "))}</dt><dd>${Number(count).toLocaleString()}</dd></div>`).join("")}</dl><p>${escapeHtml(data.daily_agent.scope)}</p><p>${Number(data.daily_agent.shortlist?.paper_ready || 0)} paper-ready and ${Number(data.daily_agent.shortlist?.paid_ready || 0)} paid-ready among ${Number(data.daily_agent.shortlist?.displayed || 0)} displayed opportunities.</p></details>` : `<p class="subtle">Scan coverage is unavailable for this saved briefing. Refresh the briefing to collect it.</p>`}
      <div class="opportunity-board-header">
        <div>
          <p class="eyebrow">Single Recommendation Source</p>
          <h3 id="opportunity-board-title">Opportunity Board</h3>
          <p>Fresh, trackable offers for games still ahead today. One best stat per player.</p>
        </div>
        <div class="button-row compact-button-row">
          <span class="status-pill status-connected">${opportunities.length} ranked</span>
          <button id="send-selected-opportunities" class="secondary" type="button" disabled title="Send selected props to Entry Builder">Send (0)</button>
          <button id="compare-selected-opportunities" class="secondary" type="button" disabled>Compare (0)</button>
        </div>
      </div>
      <div class="opportunity-ready-tabs" role="tablist" aria-label="Opportunity evidence status">
        <button class="risk-tab${defaultReadyLane === "ready" ? " active" : ""}" type="button" data-opportunity-ready="ready">Ready Now <span>${readinessCounts.ready}</span></button>
        <button class="risk-tab${defaultReadyLane === "paper" ? " active" : ""}" type="button" data-opportunity-ready="paper">Paper <span>${readinessCounts.paper}</span></button>
        <button class="risk-tab" type="button" data-opportunity-ready="review">Needs Review <span>${readinessCounts.review}</span></button>
      </div>
      <div class="opportunity-risk-tabs" role="tablist" aria-label="Opportunity risk level">
        <button class="risk-tab active" type="button" data-opportunity-risk="all">All <span>${opportunities.length}</span></button>
        <button class="risk-tab risk-conservative" type="button" data-opportunity-risk="conservative" ${opportunityLaneCounts.conservative ? "" : "hidden"}>Conservative <span>${opportunityLaneCounts.conservative}</span></button>
        <button class="risk-tab risk-balanced" type="button" data-opportunity-risk="balanced" ${opportunityLaneCounts.balanced ? "" : "hidden"}>Balanced <span>${opportunityLaneCounts.balanced}</span></button>
        <button class="risk-tab risk-aggressive" type="button" data-opportunity-risk="aggressive" ${opportunityLaneCounts.aggressive ? "" : "hidden"}>Aggressive <span>${opportunityLaneCounts.aggressive}</span></button>
      </div>
      <div class="opportunity-confidence-filter">
        <label for="opportunity-min-confidence">Minimum confidence</label>
        <select id="opportunity-min-confidence">
          <option value="">Any confidence</option>
          ${[55, 60, 65, 70].map((minimum) => `<option value="${minimum}">${minimum}%+</option>`).join("")}
        </select>
        <span data-confidence-results role="status" hidden></span>
      </div>
      <div class="research-only-board-notice"><strong data-eligible-count>${readinessCounts.ready} ready to add · ${readinessCounts.paper} paper only</strong><span data-review-count>${readinessCounts.review} research only.</span><span>Provider offer counts above include lines that may not pass freshness or tracking checks.</span></div>
      <div class="opportunity-list opportunity-board-list">
        ${opportunities.map((prop) => `
          <div data-ready-lane="${prop._readyLane}" data-risk-lane="${escapeHtml(prop.risk_profile?.key || "aggressive")}"
               data-confidence="${window.EdgeIQRecommendationCard?.primaryConfidence?.(prop) ?? ""}" data-game-time="${escapeHtml(prop.game_time || "")}" hidden>
            ${window.EdgeIQRecommendationCard?.render(
              prop._readyLane === "review"
                ? {...prop, actionable: false}
                : prop,
              {platform: data.platform, sport: data.sport}
            ) || `<p role="alert">Recommendation cards could not display. Reload Today to try again.</p>`}
          </div>
        `).join("") || `<div class="suggestion compact-suggestion">No props cleared the current recommendation and data-quality filters.</div>`}
        <div class="empty-state" data-ready-empty hidden><strong>No matching offers ready now.</strong><p>Check Paper or Needs Review for other ideas. EdgeIQ will not label a stale or unmatched line as ready.</p></div>
      </div>
      <details id="recommendation-compare-panel" class="recommendation-compare-panel" hidden>
        <summary>Compare recommendations</summary>
        <div class="toolbar compact-controls">
          <label>Sort by
            <select id="recommendation-compare-metric">
              <option value="supported">Best supported evidence</option>
              <option value="calibrated">Highest calibrated probability</option>
              <option value="fragility">Lowest fragility</option>
              <option value="overlap">Lowest pending-entry overlap</option>
              <option value="market">Largest model-market gap</option>
              <option value="score">Highest EdgeIQ Score</option>
            </select>
          </label>
          <button id="clear-recommendation-compare" class="secondary" type="button">Clear</button>
        </div>
        <div id="recommendation-compare-output" aria-live="polite"></div>
      </details>
      <details id="market-disagreement-panel" class="market-disagreement-panel">
        <summary>Market Disagreement <small>Exact-line sportsbook odds only</small></summary>
        <button id="refresh-market-disagreement" class="secondary compact-action" type="button">Refresh view</button>
        <div id="market-disagreement-output" aria-live="polite">Open to compare saved model and no-vig market probabilities.</div>
      </details>
    </section>
    <div class="briefing-metric-row">
      <span>Bankroll ${money(data.summary?.bankroll)}</span>
      <span>Month ${money(data.summary?.monthly_profit)} · ${pct(data.summary?.monthly_roi)}</span>
      <span>${betCount} paid · ${watchCount} watch · ${avoidCount} no-bet</span>
      <span>${Number(data.summary?.confirmed_props || 0).toLocaleString()} trackable in scan</span>
      <span>${Number(data.summary?.excluded_props || 0).toLocaleString()} filtered</span>
    </div>
    <div class="games-today-panel">
      <div class="briefing-section-title">Games Today</div>
      <p class="slate-generation-notice">${gamesToday.filter((game) => game.generated_entry?.available && (game.generated_entry?.props || []).length >= 2).length} of ${gamesToday.length} games currently have enough verified props to generate an entry.</p>
      <div class="games-today-list">
        ${gamesToday.map((game, index) => renderDailyGame(game, index)).join("") || `<div class="suggestion compact-suggestion">No game-level slate is available for this filter yet.</div>`}
      </div>
    </div>
      </div>
    </details>
  `;
  const hasClearedCard = Boolean(data.sections?.bet?.length);
  $("daily-card-heading").textContent = hasClearedCard ? "Today's Cleared Card" : "Today's Card Review";
  $("daily-card-release").textContent = hasClearedCard ? "Cleared for review" : "No card cleared for paid release";
  renderBriefingSection("daily-bet-list", hasClearedCard ? data.sections.bet : data.sections?.candidate || [], data.empty_states?.bet || "No current card is available for this filter yet.");
  renderBriefingSection("daily-paper-list", data.sections?.paper || [], data.empty_states?.paper || "No paper calibration card is needed right now.");
  renderBriefingSection("daily-watch-list", data.sections?.watch || [], data.empty_states?.watch || "No watchlist alerts right now.");
  renderBriefingSection("daily-avoid-list", data.sections?.avoid || [], data.empty_states?.avoid || "No avoid flags on the visible board.");
  bindDailyBriefingActions();
  bindDailyBriefingSummaryActions();
  bindBriefingTabs();
  refreshResearchSuggestions();
}

function renderDailyGame(game, index) {
  const best = game.best_prop || {};
  const matchup = game.matchup_label || game.game || "Matchup TBD";
  const generatorAvailable = Boolean(game.generated_entry?.available && (game.generated_entry?.props || []).length >= 2);
  const predictionAvailable = Boolean(game.prediction_leg?.stat === "Game Winner");
  return `
    <details class="daily-game-card">
      <summary>
        <div>
          <span class="pill">${escapeHtml(game.sport || "Game")}</span>
          ${game.research_only ? `<span class="status-pill status-warning">Research only</span>` : ""}
          <strong>${escapeHtml(matchup)}</strong>
          <small>${Number(game.prop_count || 0)} props · AI ${Number(game.ai_score || 0).toFixed(0)} · ${predictionAvailable ? `${pct(game.winner_probability || 0)} winner probability` : pct(game.probability || 0)}</small>
        </div>
        <div class="daily-game-actions">
          ${predictionAvailable ? `<button class="secondary" type="button" data-add-game-prediction="${index}">Add Winner Prediction</button>` : ""}
          ${generatorAvailable ? `<button class="secondary" type="button" data-generate-game-entry="${index}">${escapeHtml(game.generated_entry?.label || "Generate Entry")}</button>` : ""}
        </div>
      </summary>
      <div class="daily-game-grid">
        ${renderGameMetric("Projected Winner", game.projected_winner)}
        ${renderGameMetric("Winner Probability", game.winner_probability ? pct(game.winner_probability) : "Unavailable")}
        ${renderGameMetric("Blowout Risk", game.blowout_risk)}
        ${renderGameMetric("Outcome Evidence", game.outcome_source)}
        ${renderGameMetric("Team Pace", game.team_pace)}
        ${renderGameMetric("Injuries", game.injuries)}
        ${renderGameMetric("Best Prop", propLabel(game.best_prop))}
        ${renderGameMetric("Best Value Prop", propLabel(game.best_value_prop))}
        ${renderGameMetric("Highest Confidence", propLabel(game.highest_confidence))}
        ${renderGameMetric("Fade Candidate", propLabel(game.fade_candidate))}
        ${renderGameMetric(game.vegas_line_source ? `Vegas Line · ${game.sportsbook_count || 0} books` : "Vegas Line", game.vegas_line)}
        ${renderGameMetric("AI Score", Number(game.ai_score || 0).toFixed(1))}
        ${renderGameMetric("Probability", pct(game.probability || 0))}
        ${renderGameMetric("Line Movement", game.line_movement)}
        ${renderGameMetric("Public Betting", game.public_betting)}
        ${renderGameMetric("Weather", game.weather)}
      </div>
      ${best.player ? `<p class="subtle">Best visible angle: ${escapeHtml(propLabel(best))}</p>` : ""}
    </details>
  `;
}

function renderGameMetric(label, value) {
  return `
    <div class="game-metric">
      <span>${escapeHtml(label)}</span>
      <strong>${escapeHtml(value || "Unavailable")}</strong>
    </div>
  `;
}

function propLabel(prop) {
  if (!prop || !prop.player) return "Unavailable";
  return `${prop.player} ${prop.direction || "Over"} ${prop.line ?? ""} ${prop.stat || ""}`.trim();
}

function briefingStakeLabel(card, paidSection) {
  if (paidSection && card.type !== "candidate" && card.release_status?.ok === true) {
    return Number(card.stake?.amount) > 0 ? `Suggested stake ${money(card.stake.amount)}` : "No stake suggested";
  }
  if (!paidSection && card.release_status?.ok === true) return "No stake shown outside paid review";
  return "Stake withheld";
}

function renderBriefingSection(elementId, cards, emptyMessage) {
  $(elementId).innerHTML = cards.map((card, index) => {
    const props = card.props || [];
    const trust = card.trust || {};
    const timing = card.timing || {};
    const isHero = elementId === "daily-bet-list";
    return `
      <div class="briefing-card ${isHero ? "daily-best-card" : ""} ${card.grade ? gradeClass(card.grade) : ""}" data-briefing-card="${elementId}:${index}">
        <div class="suggestion-top">
          <span class="pill">${escapeHtml(card.type === "candidate" ? "Top Candidate · Not Cleared" : isHero ? "Daily Best Card" : card.title || "Card")}</span>
          <strong>${escapeHtml(card.grade || friendlyCardType(card.type))}${card.score ? ` · ${Number(card.score || 0).toFixed(1)}` : ""}</strong>
        </div>
        <div class="recommendation-meta-row">
          ${trust.label ? `<span class="model-trust-badge">Model Trust ${Number(trust.score || 0).toFixed(0)} · ${escapeHtml(trust.label)}</span>` : ""}
          ${dataStrengthBadges(props)}
        </div>
        <h3>${escapeHtml(friendlyCardAction(card))}</h3>
        <p>${escapeHtml(card.reason || card.summary || "")}</p>
        ${releaseStatusBlock(card.release_status)}
        ${props.length ? `
          <div class="command-leg-list">
            ${props.slice(0, 4).map((prop) => `<span>${shortPropPickText(prop)} <b>${escapeHtml(prop.line ?? "")}</b></span>`).join("")}
          </div>
        ` : ""}
        ${confidenceMoveNotes(props)}
        ${suggestionKellyBlock(card.suggestion)}
        <div class="briefing-card-meta">
          ${trust.label ? `<span>Trust ${Number(trust.score || 0).toFixed(0)} · ${escapeHtml(trust.label)}</span>` : ""}
          ${timing.label ? `<span>${escapeHtml(timing.label)}</span>` : ""}
          ${card.suggestion?.kelly_scenario ? "" : `<span>${briefingStakeLabel(card, isHero)}</span>`}
          ${card.explanation?.freshness ? `<span>${escapeHtml(card.explanation.freshness.label)}</span>` : ""}
        </div>
        ${card.warnings && card.warnings.length ? `<p class="warning">${card.warnings.map(escapeHtml).join(" · ")}</p>` : ""}
        <div class="button-row">
          <button class="secondary" data-daily-action="${elementId}:${index}">${escapeHtml(card.button_label || "Review")}</button>
          ${card.explanation ? `<button class="secondary" data-daily-explain="${elementId}:${index}">Why?</button>` : ""}
          ${props.length ? `<button class="secondary" data-daily-compare="${elementId}:${index}">Compare Apps</button>` : ""}
        </div>
      </div>
    `;
  }).join("") || friendlyEmptyState(elementId, emptyMessage);
}

function friendlyCardAction(card) {
  const text = String(card.action || card.summary || "Review");
  if (/pass/i.test(text)) return text.replace(/pass/ig, "No Bet");
  if (/avoid/i.test(text)) return text.replace(/avoid/ig, "No Bet");
  return text;
}

function friendlyCardType(type) {
  const labels = {
    paper_status: "Calibration status",
    avoid_status: "Board status",
    paper: "Paper calibration",
    watch: "Watch",
    avoid: "No bet",
    bet: "Paid candidate",
  };
  return labels[String(type || "").toLowerCase()] || "Recommendation";
}

function friendlyEmptyState(elementId, emptyMessage) {
  const map = {
    "daily-bet-list": {
      title: "No paid entry meets today's requirements",
      body: "The current board did not clear freshness, evidence, payout, and bankroll rules. Use a paper card or refresh the live lines.",
    },
    "daily-paper-list": {
      title: "No paper calibration needed",
      body: "When a weak sport, stat, or confidence segment appears, EdgeIQ will create paper-only reps here.",
    },
    "daily-watch-list": {
      title: "No watch items right now",
      body: "Line movement, injury, and timing checks are quiet for this filter.",
    },
    "daily-avoid-list": {
      title: "No no-bet flags visible",
      body: "If a prop fails validation or calibration, EdgeIQ will explain the no-bet here.",
    },
  };
  const item = map[elementId] || { title: "Nothing to show yet", body: emptyMessage };
  const actions = elementId === "daily-bet-list" ? `
    <div class="button-row empty-state-actions">
      <button type="button" data-empty-action="paper">Generate Paper Card</button>
      <button class="secondary" type="button" data-empty-action="watch">Review Watchlist</button>
      <button class="secondary" type="button" data-empty-action="refresh">Refresh Lines</button>
    </div>` : "";
  return `
    <div class="empty-state-card">
      <strong>${escapeHtml(item.title)}</strong>
      <p>${escapeHtml(item.body || emptyMessage)}</p>
      ${actions}
    </div>
  `;
}

function dailyCardFromKey(key) {
  const [elementId, indexText] = String(key || "").split(":");
  const sectionMap = {
    "daily-bet-list": "bet",
    "daily-paper-list": "paper",
    "daily-watch-list": "watch",
    "daily-avoid-list": "avoid",
  };
  const section = sectionMap[elementId];
  if (!section || !state.dailyBriefing) return null;
  if (section === "bet" && !(state.dailyBriefing.sections?.bet || []).length) {
    return (state.dailyBriefing.sections?.candidate || [])[Number(indexText)];
  }
  return (state.dailyBriefing.sections?.[section] || [])[Number(indexText)];
}

function bindDailyBriefingActions() {
  document.querySelectorAll("[data-today-status-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.todayStatusAction;
      if (action === "refresh") {
        withButtonBusy(button, "Refreshing...", () => refreshTodayProviders({ refreshBriefing: true }));
        return;
      }
      if (action === "best") {
        $("props-platform").value = "Both";
      }
      if (action === "all") {
        if ($("today-sport")) $("today-sport").value = "All Sports";
        if ($("props-sport")) $("props-sport").value = "All Sports";
      }
      state.dailyScanAutoStartedFor = "";
      loadDailyBriefing();
      loadDailyScanStatus();
    });
  });
  document.querySelectorAll("[data-today-coverage]").forEach((button) => {
    button.addEventListener("click", () => {
      const row = state.dailyBriefing?.sport_availability?.[Number(button.dataset.todayCoverage)];
      if (!row) return;
      $("props-platform").value = row.best_platform || "PrizePicks";
      $("props-sport").value = row.sport || "All Sports";
      if ($("today-sport")) $("today-sport").value = $("props-sport").value;
      state.dailyScanAutoStartedFor = "";
      loadDailyBriefing();
    });
  });
  document.querySelectorAll("[data-daily-action]").forEach((button) => {
    button.addEventListener("click", () => handleDailyBriefingAction(dailyCardFromKey(button.dataset.dailyAction)));
  });
  document.querySelectorAll("[data-daily-explain]").forEach((button) => {
    button.addEventListener("click", () => {
      const card = dailyCardFromKey(button.dataset.dailyExplain);
      if (card?.explanation) openExplanationDrawer(card.explanation);
    });
  });
  document.querySelectorAll("[data-daily-compare]").forEach((button) => {
    button.addEventListener("click", () => {
      const card = dailyCardFromKey(button.dataset.dailyCompare);
      if (!card) return;
      handleDailyBriefingAction(card);
      $("entry-status").textContent = "Loaded card for app comparison. Analyze first, then use the handoff panel to compare apps.";
    });
  });
  document.querySelectorAll("[data-empty-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.emptyAction;
      if (action === "refresh") {
        withButtonBusy(button, "Refreshing...", () => refreshTodayProviders({ refreshBriefing: true }));
        return;
      }
      if (action === "paper") {
        const paperCard = state.dailyBriefing?.sections?.paper?.[0];
        if (paperCard) handleDailyBriefingAction(paperCard);
        else withButtonBusy(button, "Creating...", createAutoPaperCalibrationEntries);
        return;
      }
      const tab = document.querySelector(`[data-briefing-tab="${action}"]`);
      tab?.click();
      const target = action === "paper" ? $("daily-paper-list") : $("daily-watch-list");
      target?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  });
}

function bindDailyBriefingSummaryActions() {
  marketState.resetBriefingSelections();
  const selectionButton = $("send-selected-opportunities");
  const compareButton = $("compare-selected-opportunities");
  const comparePanel = $("recommendation-compare-panel");
  const compareOutput = $("recommendation-compare-output");
  const compareMetric = $("recommendation-compare-metric");
  const marketPanel = $("market-disagreement-panel");
  const marketOutput = $("market-disagreement-output");
  const marketRefresh = $("refresh-market-disagreement");
  let marketCache = null;
  const loadMarketDisagreement = async (force = false) => {
    if (!marketPanel?.open || !marketOutput) return;
    if (!force && marketCache && Date.now() - marketCache.at < 60000) {
      marketOutput.innerHTML = window.EdgeIQMarketDisagreement.render(marketCache.data);
      return;
    }
    marketOutput.textContent = "Checking exact-line sportsbook evidence...";
    marketOutput.setAttribute("aria-busy", "true");
    if (marketRefresh) marketRefresh.disabled = true;
    const params = new URLSearchParams({
      platform: state.dailyBriefing?.requested_platform || state.dailyBriefing?.platform || "Both",
      sport: state.dailyBriefing?.sport || "All Sports",
    });
    try {
      const result = await api(`/api/analytics/market-disagreement?${params}`, { timeoutMs: 20000 });
      marketCache = { data: result, at: Date.now() };
      if (marketOutput.isConnected) marketOutput.innerHTML = window.EdgeIQMarketDisagreement.render(result);
    } catch {
      if (marketOutput.isConnected) marketOutput.textContent = "Market comparison could not load. Refresh the briefing and try again.";
    } finally {
      if (marketOutput.isConnected) marketOutput.setAttribute("aria-busy", "false");
      if (marketRefresh?.isConnected) marketRefresh.disabled = false;
    }
  };
  marketPanel?.addEventListener("toggle", () => { if (marketPanel.open) loadMarketDisagreement(); });
  marketRefresh?.addEventListener("click", () => loadMarketDisagreement(true));
  const selectedForComparison = () => [...marketState.compareSelections].sort((a, b) => a - b)
    .map(index => state.dailyBriefing?.top_opportunities?.[index]).filter(Boolean);
  const updateCompareButton = () => {
    if (!compareButton) return;
    compareButton.disabled = marketState.compareSelections.size < 2;
    compareButton.textContent = `Compare (${marketState.compareSelections.size})`;
  };
  const renderComparison = () => {
    if (!compareOutput || !comparePanel?.open) return;
    compareOutput.innerHTML = window.EdgeIQRecommendationCompare.render(
      selectedForComparison(), compareMetric.value,
      Object.fromEntries(marketState.compareTrackRecords),
    );
  };
  const loadComparisonRecords = async () => {
    const props = selectedForComparison();
    renderComparison();
    await Promise.all(props.map(async (prop) => {
      if (!prop.model_version) return;
      const key = window.EdgeIQRecommendationCompare.trackKey(prop);
      if (marketState.compareTrackRecords.has(key)) return;
      const params = new URLSearchParams({
        sport: prop.sport || "", stat: prop.stat || "", provider: prop.platform || "",
        direction: prop.direction || "", model_version: prop.model_version,
      });
      try {
        const record = await api(`/api/analytics/model-track-record?${params}`, { timeoutMs: 15000 });
        marketState.compareTrackRecords.set(key, record);
      } catch {
        marketState.compareTrackRecords.set(key, { error: true });
      }
      if (compareOutput.isConnected) renderComparison();
    }));
  };
  document.querySelectorAll("[data-compare-opportunity]").forEach((button) => {
    button.addEventListener("click", () => {
      const index = Number(button.dataset.compareOpportunity);
      if (marketState.compareSelections.has(index)) marketState.compareSelections.delete(index);
      else if (marketState.compareSelections.size < 5) marketState.compareSelections.add(index);
      else {
        $("daily-briefing-status").textContent = "Compare up to five props. Remove one before adding another.";
        return;
      }
      button.setAttribute("aria-pressed", String(marketState.compareSelections.has(index)));
      updateCompareButton();
      if (comparePanel?.open) loadComparisonRecords();
    });
  });
  compareButton?.addEventListener("click", () => {
    if (marketState.compareSelections.size < 2) return;
    comparePanel.hidden = false;
    comparePanel.open = true;
    loadComparisonRecords();
    comparePanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });
  compareMetric?.addEventListener("change", renderComparison);
  $("clear-recommendation-compare")?.addEventListener("click", () => {
    marketState.compareSelections.clear();
    document.querySelectorAll("[data-compare-opportunity]").forEach((button) => button.setAttribute("aria-pressed", "false"));
    comparePanel.open = false;
    comparePanel.hidden = true;
    updateCompareButton();
  });
  const updateOpportunitySelection = () => {
    if (!selectionButton) return;
    selectionButton.disabled = marketState.opportunitySelections.size === 0;
    selectionButton.textContent = `Send (${marketState.opportunitySelections.size})`;
  };
  const clearOpportunitySelection = () => {
    marketState.opportunitySelections.clear();
    document.querySelectorAll("[data-select-opportunity]").forEach((checkbox) => { checkbox.checked = false; });
    updateOpportunitySelection();
  };
  const confidenceSelect = $("opportunity-min-confidence");
  if (confidenceSelect) confidenceSelect.value = marketState.opportunityMinimumConfidence || "";
  const filterOpportunityBoard = () => {
    const ready = document.querySelector("[data-opportunity-ready].active")?.dataset.opportunityReady || "ready";
    const risk = document.querySelector("[data-opportunity-risk].active")?.dataset.opportunityRisk || "all";
    const minimum = Number(confidenceSelect?.value || 0);
    const floors = [...(confidenceSelect?.options || [])].filter((option) => option.value);
    const counts = new Map(floors.map((option) => [Number(option.value), 0]));
    const now = new Date();
    let visible = 0;
    document.querySelectorAll("#opportunity-board [data-ready-lane]").forEach((row) => {
      const inLane = row.dataset.readyLane === ready && (risk === "all" || row.dataset.riskLane === risk);
      const confidence = inLane && row.dataset.confidence !== ""
        && window.EdgeIQReadyNow.isUpcomingToday(row.dataset.gameTime, now) ? Number(row.dataset.confidence) : 0;
      counts.forEach((count, floor) => {
        if (confidence >= floor) counts.set(floor, count + 1);
      });
      row.hidden = !inLane || (minimum > 0 && confidence < minimum);
      if (!row.hidden) visible += 1;
    });
    for (const option of floors) option.textContent = `${option.value}%+ · ${counts.get(Number(option.value))}`;
    const status = document.querySelector("#opportunity-board [data-confidence-results]");
    if (status) {
      status.hidden = !minimum;
      const text = `${visible} ${visible === 1 ? "prop" : "props"} at ${minimum}%+ in this view`;
      if (minimum && status.textContent !== text) status.textContent = text;
    }
    const empty = document.querySelector("#opportunity-board [data-ready-empty]");
    if (empty) {
      empty.hidden = visible !== 0;
      empty.querySelector("strong").textContent = minimum ? `No props at ${minimum}%+ in this view.` : "No matching offers in this view.";
      empty.querySelector("p").textContent = minimum
        ? "Choose a lower minimum or check another tab."
        : "Check another tab for other offers. Stale and unverified lines stay in Needs Review.";
    }
  };
  confidenceSelect?.addEventListener("change", () => {
    marketState.opportunityMinimumConfidence = confidenceSelect.value;
    clearOpportunitySelection();
    filterOpportunityBoard();
  });
  const updateOpportunityAvailability = () => {
    const board = document.querySelector("#opportunity-board");
    if (!board?.isConnected) return;
    const counts = {ready: 0, paper: 0, review: 0};
    board.querySelectorAll("[data-ready-lane]").forEach((row) => {
      const index = Number(row.querySelector("[data-select-opportunity]")?.dataset.selectOpportunity);
      const prop = state.dailyBriefing?.top_opportunities?.[index];
      if (!prop) return;
      const {lane: nextLane, reason} = window.EdgeIQReadyNow.assessment(prop);
      counts[nextLane] += 1;
      const card = row.querySelector(".recommendation-card");
      const status = card?.querySelector(".recommendation-card-status");
      if (status) {
        if (status.textContent !== reason) status.textContent = reason;
        status.className = `recommendation-card-status ${{ready: "success-text", paper: "warning-text", review: "danger-text"}[nextLane]}`;
      }
      if (nextLane === row.dataset.readyLane) return;
      row.dataset.readyLane = nextLane;
      card?.classList.toggle("opportunity-expired", nextLane === "review");
      card?.classList.toggle("high-confidence-card", nextLane !== "review" && Number(prop.edgeiq_score?.score || 0) >= 90);
      const banner = card?.querySelector(".high-confidence-banner");
      if (banner) banner.hidden = nextLane === "review";
      row.querySelectorAll("[data-select-opportunity], [data-add-opportunity], [data-add-discounted-opportunity]")
        .forEach((control) => { control.disabled = nextLane === "review"; });
      if (nextLane === "review" && marketState.opportunitySelections.delete(index)) {
        const checkbox = row.querySelector("[data-select-opportunity]");
        if (checkbox) checkbox.checked = false;
        updateOpportunitySelection();
      }
    });
    board.querySelectorAll("[data-opportunity-ready]").forEach((tab) => {
      const count = tab.querySelector("span");
      if (count) count.textContent = String(counts[tab.dataset.opportunityReady]);
    });
    board.querySelector("[data-eligible-count]").textContent = `${counts.ready} ready to add · ${counts.paper} paper only`;
    board.querySelector("[data-review-count]").textContent = `${counts.review} research only.`;
    filterOpportunityBoard();
  };
  document.querySelectorAll("[data-opportunity-ready]").forEach((button) => {
    button.addEventListener("click", () => {
      clearOpportunitySelection();
      document.querySelectorAll("[data-opportunity-ready]").forEach((tab) => tab.classList.toggle("active", tab === button));
      filterOpportunityBoard();
    });
  });
  document.querySelectorAll("[data-opportunity-risk]").forEach((button) => {
    button.addEventListener("click", () => {
      clearOpportunitySelection();
      document.querySelectorAll("[data-opportunity-risk]").forEach((tab) => {
        tab.classList.toggle("active", tab === button);
      });
      filterOpportunityBoard();
    });
  });
  updateOpportunityAvailability();
  const availabilityBoard = document.querySelector("#opportunity-board");
  const revisitOpportunityAvailability = () => {
    if (!availabilityBoard?.isConnected) return;
    updateOpportunityAvailability();
    setTimeout(revisitOpportunityAvailability, 30000);
  };
  setTimeout(revisitOpportunityAvailability, 30000);
  document.querySelectorAll("[data-select-opportunity]").forEach((checkbox) => {
    checkbox.addEventListener("change", () => {
      const index = Number(checkbox.dataset.selectOpportunity);
      const opportunity = state.dailyBriefing?.top_opportunities?.[index];
      if (!opportunity) return;
      const selectedPlatforms = [...marketState.opportunitySelections].map(
        (selectedIndex) => state.dailyBriefing?.top_opportunities?.[selectedIndex]?.platform
      ).filter(Boolean);
      if (checkbox.checked && selectedPlatforms.length && !selectedPlatforms.includes(opportunity.platform)) {
        checkbox.checked = false;
        $("daily-briefing-status").textContent = "A single entry must use one app. Send the current selection, then build a separate card for the other app.";
        return;
      }
      if (checkbox.checked) marketState.opportunitySelections.add(index);
      else marketState.opportunitySelections.delete(index);
      updateOpportunitySelection();
    });
  });
  selectionButton?.addEventListener("click", () => {
    updateOpportunityAvailability();
    const selected = [...marketState.opportunitySelections]
      .sort((left, right) => left - right)
      .map((index) => state.dailyBriefing?.top_opportunities?.[index])
      .filter(Boolean);
    if (!selected.length) return;
    const transfer = window.EdgeIQReadyNow.planTransfer(
      state.entryProps, selected.map(entryPropFromFeed), providerMaximumLegs(selected[0].platform),
    );
    if (transfer.error) {
      $("daily-briefing-status").textContent = transfer.error;
      return;
    }
    const hadProps = state.entryProps.length > 0;
    renderEntryPropsFromAnalyzed(transfer.props);
    if ($("entry-platform") && selected[0]?.platform) $("entry-platform").value = selected[0].platform;
    const paperOnly = selected.some((prop) => window.EdgeIQReadyNow.lane(prop) !== "ready");
    if (paperOnly && $("entry-mode")) $("entry-mode").value = "paper";
    state.recommendationOrigin = true;
    setView("entries", { showBuilder: true });
    $("entry-status").textContent = paperOnly
      ? `${selected.length} ${selected.length === 1 ? "prop" : "props"} ${hadProps ? "added to the existing slip" : "loaded"} as paper-first. Review the legs, then analyze.`
      : `${selected.length} ${selected.length === 1 ? "prop" : "props"} ${hadProps ? "added to the existing slip" : "loaded"}. Review the legs, then analyze.`;
  });
  document.querySelectorAll("[data-add-opportunity]").forEach((button) => {
    button.addEventListener("click", () => {
      updateOpportunityAvailability();
      if (button.disabled) return;
      const opportunity = state.dailyBriefing?.top_opportunities?.[Number(button.dataset.addOpportunity)];
      if (!opportunity) return;
      const transfer = window.EdgeIQReadyNow.planTransfer(
        state.entryProps, [entryPropFromFeed(opportunity)], providerMaximumLegs(opportunity.platform),
      );
      if (transfer.error) {
        $("daily-briefing-status").textContent = transfer.error;
        return;
      }
      invalidateEntryReview();
      state.entryProps = transfer.props;
      syncEntryPlatformFromProps();
      const paidReady = window.EdgeIQReadyNow.lane(opportunity) === "ready";
      if (!paidReady && $("entry-mode")) $("entry-mode").value = "paper";
      state.recommendationOrigin = true;
      renderEntryProps();
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = paidReady
        ? `${opportunity.player} added. Review all legs and analyze before saving.`
        : `${opportunity.player} added as paper-first. Review all legs and analyze before saving.`;
    });
  });
  document.querySelectorAll("[data-add-discounted-opportunity]").forEach((button) => {
    button.addEventListener("click", () => {
      updateOpportunityAvailability();
      if (button.disabled) return;
      const opportunity = state.dailyBriefing?.top_opportunities?.[Number(button.dataset.addDiscountedOpportunity)];
      const option = opportunity?.discounted_option;
      if (!option || opportunity.platform !== "PrizePicks") return;
      const discounted = {
        ...opportunity,
        line: option.line,
        direction: option.direction,
        confidence: option.probability,
        line_offer_type: "goblin",
        adjusted_line: true,
        is_discounted_line: true,
        is_premium_line: false,
        standard_line: opportunity.line,
        baseline_line: opportunity.line,
        provider_player_id: option.provider_player_id,
        provider_event_id: option.provider_event_id,
        provider_offer_id: option.provider_offer_id,
        allowed_directions: option.allowed_directions,
        offer_snapshot_id: "",
        leg_recommendation_snapshot_id: "",
        decision_receipt: null,
        forecast_paid_eligible: false,
      };
      if (!addFeedProp(discounted)) return;
      $("entry-mode").value = "paper";
      state.recommendationOrigin = true;
      syncEntryActionLabels();
      $("entry-status").textContent = `PrizePicks discounted ${option.direction} ${option.line} loaded as paper. The payout may be lower; analyze the exact offer before saving.`;
    });
  });
  document.querySelectorAll("[data-next-action-view]").forEach((button) => {
    button.addEventListener("click", () => {
      setView(button.dataset.nextActionView || "dashboard");
      const target = $(button.dataset.nextActionTarget || "");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  });
  document.querySelectorAll("[data-inspect-opportunity]").forEach((button) => {
    button.addEventListener("click", () => {
      const opportunity = state.dailyBriefing?.top_opportunities?.[Number(button.dataset.inspectOpportunity)];
      if (opportunity) openPropEvidence(opportunity, { explain: true });
    });
  });
  document.querySelectorAll("[data-challenge-opportunity]").forEach((button) => {
    button.addEventListener("click", async () => {
      const index = Number(button.dataset.challengeOpportunity);
      const snapshotId = state.dailyBriefing?.recommendation_snapshot_id;
      const selected = state.dailyBriefing?.top_opportunities?.[index];
      if (!snapshotId || !selected) {
        $("daily-briefing-status").textContent = "Refresh Today before challenging this recommendation.";
        return;
      }
      button.disabled = true;
      button.textContent = "Checking...";
      try {
        const result = await api("/api/ai/copilot", {
          method: "POST",
          body: JSON.stringify({
            question: "Challenge this recommendation",
            selected_snapshot_id: snapshotId,
            selected_recommendation_index: index,
            selected_recommendation_identity: Object.fromEntries(
              ["player", "sport", "stat", "direction", "line", "platform", "game"].map((key) => [key, String(selected[key] ?? "")])
            ),
            platform: state.dailyBriefing.requested_platform || $("props-platform")?.value || "PrizePicks",
            sport: state.dailyBriefing.sport || $("today-sport")?.value || "All Sports",
          }),
        });
        openSkepticDrawer(result);
      } catch (error) {
        $("daily-briefing-status").textContent = `Challenge unavailable: ${humanizeErrorText(error.message)}`;
      } finally {
        button.disabled = false;
        button.textContent = "Challenge";
      }
    });
  });
  document.querySelectorAll("[data-timeline-opportunity]").forEach((button) => {
    button.addEventListener("click", async () => {
      const opportunity = state.dailyBriefing?.top_opportunities?.[Number(button.dataset.timelineOpportunity)];
      if (!opportunity) return;
      button.disabled = true;
      try {
        const params = new URLSearchParams({
          player: opportunity.player || "",
          sport: opportunity.sport || "",
          stat: opportunity.stat || "",
          game: opportunity.game || "",
          platform: opportunity.platform || "",
        });
        const timeline = await api(`/api/recommendations/timeline?${params}`);
        trackProductEvent("timeline_viewed", "recommendation", "", {
          sport: opportunity.sport || "", platform: opportunity.platform || "",
        });
        openExplanationDrawer(opportunityExplanation(opportunity));
        const section = document.createElement("section");
        section.className = "analysis-card";
        section.innerHTML = renderMarketModelTimeline(timeline);
        $("drawer-content").prepend(section);
      } catch (error) {
        $("entry-status").textContent = `Timeline unavailable: ${humanizeErrorText(error.message)}`;
      } finally {
        button.disabled = false;
      }
    });
  });
  document.querySelectorAll(".suggested-entry-button[data-ai-prompt]").forEach((button) => {
    button.addEventListener("click", () => {
      $("ai-parlay-input").value = button.dataset.aiPrompt;
      askAiParlay();
    });
  });
  document.querySelectorAll("[data-generate-game-entry]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.preventDefault();
      const game = state.dailyBriefing?.games_today?.[Number(button.dataset.generateGameEntry)];
      const props = game?.generated_entry?.props || [];
      if (!props.length) return;
      renderEntryPropsFromAnalyzed(props);
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = `Generated entry from ${game.matchup_label || game.game}. Analyze before placing.`;
    });
  });
  document.querySelectorAll("[data-add-game-prediction]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.preventDefault();
      const game = state.dailyBriefing?.games_today?.[Number(button.dataset.addGamePrediction)];
      const prediction = game?.prediction_leg;
      if (!prediction) return;
      invalidateEntryReview();
      state.entryProps = uniqueUploadedProps([...state.entryProps, prediction]).map(entryPropFromFeed);
      syncEntryPlatformFromProps();
      if ($("entry-mode")) $("entry-mode").value = "paper";
      state.recommendationOrigin = true;
      renderEntryProps();
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = `${prediction.team} to win was added as a paper-first prediction. Verify that the exact selection is still offered in ${prediction.platform} before tracking it as paid.`;
    });
  });
}

let propEvidenceRequest = 0;

async function openPropEvidence(prop, { explain = false, sport = "", platform = "" } = {}) {
  const drawer = $("prop-evidence");
  if (!prop?.player || !prop.stat || !drawer) return;
  const request = ++propEvidenceRequest;
  const book = prop.platform || platform || "PrizePicks";
  const league = prop.league || prop.sport || sport;
  const line = prop.line == null || prop.line === "" ? null : Number(prop.line);
  const direction = prop.direction || "Over";
  const receipt = prop.decision_receipt || {};
  $("prop-evidence-title").textContent = `${prop.player} · ${prop.stat}`;
  $("prop-evidence-offer").textContent = `${direction} ${line ?? "—"} · ${book}${league ? ` · ${league}` : ""}`;
  $("prop-evidence-freshness").textContent = receipt.freshness?.label || (prop.provider_board_saved_at
    ? `Saved offer · ${formatDateTime(prop.provider_board_saved_at)}`
    : "Live availability not verified here.");
  const score = prop.edgeiq_score?.score;
  $("prop-evidence-model").textContent = `EdgeIQ Score: ${score ?? "Unavailable"} · Estimated hit probability: ${prop.confidence == null ? "Unavailable" : confidenceLabel(prop.confidence).replace(" confidence", "")}`;
  const reasons = [
    ["Supporting evidence", prop.counterargument?.supporting_factors?.[0]],
    ["Risk to consider", prop.counterargument?.risk_factors?.[0]],
  ];
  $("prop-evidence-reasons").innerHTML = reasons.filter(([, value]) => typeof value === "string" && value).map(([label, value]) =>
    `<p><strong>${label}:</strong> ${escapeHtml(value)}</p>`).join("");
  const details = $("prop-evidence-details");
  details.hidden = !explain;
  details.onclick = () => {
    drawer.close();
    openExplanationDrawer(opportunityExplanation(prop));
  };
  const paperActions = $("prop-evidence-paper-actions");
  const paperStatus = $("prop-evidence-paper-status");
  paperActions.hidden = !explain;
  paperStatus.textContent = "";
  $("prop-evidence-open-entry").hidden = !state.entryProps.length || $("entry-mode").value !== "paper";
  $("prop-evidence-add-paper").disabled = window.EdgeIQReadyNow.lane(prop) === "review";
  if (explain && $("prop-evidence-add-paper").disabled) paperStatus.textContent = "This offer is available for research only.";
  $("prop-evidence-add-paper").onclick = () => {
    const mode = $("entry-mode");
    if (window.EdgeIQReadyNow.lane(prop) === "review") {
      paperStatus.textContent = "This offer needs a refresh before it can be added.";
      return;
    }
    if (state.entryProps.length && mode.value !== "paper") {
      paperStatus.textContent = "You have a paid draft. Finish it or switch it to paper in Entry Builder first.";
      $("prop-evidence-open-entry").hidden = false;
      return;
    }
    const transfer = window.EdgeIQReadyNow.planTransfer(
      state.entryProps, [entryPropFromFeed(prop)], providerMaximumLegs(prop.platform),
    );
    if (transfer.error) {
      paperStatus.textContent = transfer.error;
      return;
    }
    invalidateEntryReview();
    state.entryProps = transfer.props;
    state.recommendationOrigin = true;
    syncEntryPlatformFromProps();
    mode.value = "paper";
    mode.dispatchEvent(new Event("change", { bubbles: true }));
    renderEntryProps();
    paperStatus.textContent = `Added to paper card · ${state.entryProps.length} legs`;
    $("prop-evidence-add-paper").disabled = true;
    $("prop-evidence-open-entry").hidden = false;
  };
  $("prop-evidence-open-entry").onclick = () => {
    drawer.close();
    setView("entries", { showBuilder: true });
  };
  const history = $("prop-evidence-history");
  history.textContent = "Loading game logs...";
  if (!drawer.open) drawer.showModal();
  const params = new URLSearchParams({ stat: prop.stat, sport: league || "", platform: book });
  if (Number.isFinite(line)) params.set("line", line);
  try {
    const data = await api(`/api/players/${encodeURIComponent(prop.player)}/research?${params}`);
    if (request !== propEvidenceRequest || !drawer.open) return;
    const rows = (data.chart || []).filter((row) => row.actual != null && Number.isFinite(Number(row.actual)));
    if (!rows.length) {
      history.textContent = "No game logs are available for this stat.";
      return;
    }
    const shown = rows.slice(0, 10);
    const low = Math.min(0, line ?? 0, ...shown.map((row) => Number(row.actual)));
    const high = Math.max(low + 1, line ?? 0, ...shown.map((row) => Number(row.actual)));
    const position = (value) => (value - low) / (high - low) * 100;
    const classified = Number.isFinite(line) && /^(over|under)$/i.test(direction);
    const hits = shown.filter((row) => direction.toLowerCase() === "under" ? Number(row.actual) < line : Number(row.actual) > line).length;
    const pushes = shown.filter((row) => Number(row.actual) === line).length;
    history.innerHTML = `<p>${classified ? `Historical hits at this line: ${hits}/${shown.length} shown${pushes ? ` (${pushes} on the line)` : ""}` : `${shown.length} game results shown`}</p>
      <div class="player-research-bars">${shown.map((row) => `<div class="research-bar-row">
        <span>${escapeHtml(row.game || row.game_date || "Tracked game")}</span>
        <div class="research-bar research-game-log-bar" aria-hidden="true"><i style="width:${position(Number(row.actual))}%"></i>${Number.isFinite(line) ? `<b class="research-line-marker" style="left:${position(line)}%"></b>` : ""}</div>
        <strong>${escapeHtml(row.actual)}</strong>
      </div>`).join("")}</div>`;
  } catch {
    if (request === propEvidenceRequest && drawer.open) history.textContent = "Game logs are temporarily unavailable. Close and reopen to retry.";
  }
}

function opportunityExplanation(opportunity) {
  const receipt = opportunity.decision_receipt || {};
  const counterargument = opportunity.counterargument || {};
  const movement = receipt.movement || {};
  const exposure = receipt.portfolio_exposure || {};
  const market = receipt.market_consensus || {};
  const marketAvailable = receipt.market_probability != null;
  const eligibility = opportunity.recommendation_eligibility || {};
  const dfsOfferSummary = (market.dfs_offers || []).map((offer) => {
    const selection = String(opportunity.direction || "Over").toLowerCase() === "under"
      ? offer.under
      : offer.over;
    const multiplier = selection?.multiplier;
    return `${offer.platform || offer.bookmaker}${multiplier == null ? "" : ` x${Number(multiplier).toFixed(2)}`}`;
  }).join(" · ");
  return {
    title: `${opportunity.player} · ${opportunity.stat}`,
    grade: eligibility.label || receipt.status || "Research",
    summary: `${opportunity.direction || "Over"} ${opportunity.line} on ${opportunity.platform}. ${
      eligibility.paid_ready
        ? "This leg cleared the current paid-recommendation evidence policy; verify the complete card and live payout."
        : eligibility.paper_ready
          ? "This leg is suitable for paper calibration but has not cleared paid-use evidence policy."
          : "This leg is research-only and cannot be added until its blocking evidence is resolved."
    }`,
    score: opportunity.score || 0,
    average_confidence: receipt.probability || opportunity.confidence || 0,
    average_edge: receipt.edge || opportunity.edge || 0,
    source_count: (opportunity.data_strength || []).length,
    trust: opportunity.trust || { score: 0, label: "Not scored" },
    why: `Displayed confidence is ${Number(opportunity.confidence || 0).toFixed(1)}%. ${opportunity.calibration_presentation?.model_probability == null ? "The original model estimate is unavailable for this snapshot." : `The model estimate before calibration is ${Number(opportunity.calibration_presentation.model_probability).toFixed(1)}%.`} ${opportunity.calibration_presentation?.label || "Calibration unavailable"}.`,
    evidence: [
      ...(counterargument.supporting_factors || []),
      ...(opportunity.edgeiq_score ? [`EdgeIQ Score ${opportunity.edgeiq_score.score}/100 (${opportunity.edgeiq_score.label}). ${opportunity.edgeiq_score.summary} ${opportunity.edgeiq_score.meaning}`] : []),
      `Projection ${receipt.projection ?? "unavailable"} versus line ${opportunity.line}.`,
      marketAvailable
        ? `Multi-book no-vig probability ${Number(receipt.market_probability).toFixed(1)}% from ${Number(receipt.market_book_count || 0)} exact-line sportsbook${Number(receipt.market_book_count || 0) === 1 ? "" : "s"}; model-market edge ${Number(receipt.model_market_edge || 0) >= 0 ? "+" : ""}${Number(receipt.model_market_edge || 0).toFixed(1)} pts.`
        : receipt.market_probability_note || "Exact-line sportsbook consensus is unavailable.",
      `Line movement ${Number(movement.change || 0) > 0 ? "+" : ""}${Number(movement.change || 0).toFixed(1)} across ${Number(movement.snapshots || 0)} stored snapshots.`,
      receipt.freshness?.label || "Refresh before paid use.",
      exposure.label || "No matching pending exposure.",
      `Current matching real-money exposure ${money(exposure.real_money_exposure || 0)}.`,
      market.dfs_offers?.length
        ? `Live DFS evidence: ${dfsOfferSummary}. Multipliers are selection-level and indicative.`
        : receipt.provider_payout_note || "No live DFS payout evidence matched this exact line.",
    ],
    freshness: receipt.freshness,
    breakers: [...new Set([
      ...(counterargument.risk_factors || []),
      ...(eligibility.paid_blocks || []),
      ...(!marketAvailable ? [receipt.market_probability_note || "Market-derived probability is unavailable."] : []),
      ...(marketAvailable && Number(receipt.market_book_count || 0) < 2
        ? ["Only one paired sportsbook supports this exact line; market confirmation is too thin for app-generated paid use."]
        : []),
      ...(market.stale ? ["The market snapshot is stale; refresh it before paid use."] : []),
      receipt.provider_payout_note || "Confirm the complete card payout in the provider app.",
      ...(receipt.invalidation_rules || []),
      ...(counterargument.invalidating_conditions || []),
    ])],
    fragility: counterargument,
    calibration: opportunity.calibration_presentation || { status: "UNAVAILABLE", label: "Calibration unavailable" },
    track_record_context: {
      model_version: opportunity.model_version || "",
      sport: opportunity.sport || "",
      stat: opportunity.stat || "",
      platform: opportunity.platform || "",
      direction: opportunity.direction || "",
    },
    sensitivity: opportunity.sensitivity || { status: "unavailable" },
    no_bet_rule: "A ranked prop is research, not a cleared paid card. Paid use requires a complete entry with positive provider-specific EV.",
    legs: [{
      player: opportunity.player,
      platform: opportunity.platform,
      sport: opportunity.sport,
      pick: `${opportunity.direction || "Over"} ${opportunity.stat} ${opportunity.line}`,
      projection: opportunity.projection,
      confidence: opportunity.confidence,
      edge: opportunity.edge,
    }],
    warnings: [
      ...(eligibility.warnings || []),
      ...(exposure.same_market_entries
        ? ["A matching market is already pending. EdgeIQ will block duplicate paid exposure."]
        : []),
    ],
  };
}

function focusOpportunityBoard() {
  setView("dashboard");
  requestAnimationFrame(() => {
    const target = $("opportunity-board") || $("daily-briefing-summary");
    if (!target) return;
    target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "start" });
  });
}

function bindBriefingTabs() {
  document.querySelectorAll("[data-briefing-tab]").forEach((button) => {
    button.onclick = () => {
      const target = button.dataset.briefingTab;
      document.querySelectorAll("[data-briefing-tab]").forEach((tab) => tab.classList.toggle("active", tab === button));
      document.querySelectorAll("[data-briefing-panel]").forEach((panel) => panel.classList.toggle("active", panel.dataset.briefingPanel === target));
    };
  });
}

function handleDailyBriefingAction(card) {
  if (!card) return;
  state.recommendationSnapshotId = card.recommendation_snapshot_id || state.dailyBriefing?.recommendation_snapshot_id || "";
  if (card.suggestion?.entry?.props?.length) {
    renderEntryPropsFromAnalyzed(card.suggestion.entry.props);
    state.recommendationOrigin = true;
    if ($("entry-mode")) $("entry-mode").value = card.entry_mode === "paper" || card.type === "paper" || card.type === "candidate" ? "paper" : "real";
    setView("entries", { showBuilder: true });
    $("entry-status").textContent = card.type === "candidate"
      ? "This is the strongest available card, not a cleared paid recommendation. Review the blockers; it is loaded as paper by default."
      : card.type === "paper"
      ? "Loaded paper calibration slip. Analyze, then save as paper."
      : "Loaded Today's Card slip. Analyze/place when ready.";
    return;
  }
  if ((card.props || []).length) {
    renderEntryPropsFromAnalyzed(card.props);
    state.recommendationOrigin = true;
    if ($("entry-mode")) $("entry-mode").value = card.type === "paper" || card.type === "candidate" ? "paper" : "real";
    setView("entries", { showBuilder: true });
    $("entry-status").textContent = card.type === "paper"
      ? "Loaded paper calibration prop. Add another prop before saving as paper."
      : "Loaded Today's Card prop. Add another prop before analyzing.";
    return;
  }
  if (card.type === "paper_status") {
    setView("performance");
    return;
  }
  setView("dashboard");
}

async function loadCommandCenter() {
  $("command-center-status").textContent = "Scanning props, slips, calibration, and bankroll...";
  const platform = $("props-platform").value;
  const sport = $("props-sport").value;
  const data = await api(`/api/dashboard/command-center?platform=${encodeURIComponent(platform)}&sport=${encodeURIComponent(sport)}`);
  state.commandCards = data.cards || [];
  renderCommandCenter(data);
  renderModelHealth(data.model_health);
}

function renderCommandCenter(data) {
  const readyCount = (data.cards || []).filter((card) => card.release_status?.ok).length;
  $("command-center-status").textContent = `${readyCount} release-ready · ${data.cards.length} reviewed · ${data.sport}`;
  $("command-center-list").innerHTML = data.cards.map((card, index) => `
    <div class="command-card ${gradeClass(card.grade)}">
      <div class="suggestion-top">
        <span class="pill">${card.title}</span>
        <strong>${card.grade} · ${card.score}</strong>
      </div>
      <div class="recommendation-meta-row">
        <span class="model-trust-badge">Model Trust ${Number(card.trust?.score || 0).toFixed(0)} · ${escapeHtml(card.trust?.label || "No Data")}</span>
        ${dataStrengthBadges(card.props || [])}
      </div>
      <h3>${card.action}</h3>
      <p>${card.summary}</p>
      ${suggestionKellyBlock(card.suggestion)}
      <div class="timing-metrics">
        <span>Trust ${Number(card.trust?.score || 0).toFixed(0)} · ${card.trust?.label || "No Data"}</span>
        <span>${card.timing?.label || "Monitor"} ${Number(card.timing?.score || 0).toFixed(0)}</span>
        ${card.suggestion?.kelly_scenario ? "" : `<span>${briefingStakeLabel(card, true)}</span>`}
      </div>
      <div class="command-leg-list">
        ${card.props.slice(0, 5).map((prop) => `<span>${shortPropPickText(prop)} <b>${prop.line}</b></span>`).join("")}
      </div>
      ${confidenceMoveNotes(card.props || [])}
      ${releaseStatusBlock(card.release_status)}
      ${card.warnings && card.warnings.length ? `<p class="warning">${card.warnings.join(" · ")}</p>` : ""}
      <div class="button-row">
        ${card.suggestion ? `<button class="secondary" data-load-command="${index}">Load Slip</button>` : `<button class="secondary" data-load-command-single="${index}">Load Single</button>`}
        <button class="secondary" data-explain-command="${index}">Why?</button>
      </div>
    </div>
  `).join("") || `<div class="suggestion">No command-center recommendations are available for this filter.</div>`;
  $("command-center-avoid").innerHTML = data.avoid && data.avoid.length
    ? `<strong>Watchlist:</strong> ${data.avoid.map(propPickText).join(" · ")}`
    : `<strong>Watchlist:</strong> No obvious avoid flags on the visible board.`;
  document.querySelectorAll("[data-load-command]").forEach((button) => {
    button.addEventListener("click", () => {
      const card = state.commandCards[Number(button.dataset.loadCommand)];
      renderEntryPropsFromAnalyzed(card.suggestion.entry.props);
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = `Loaded ${card.title}. Analyze/place when ready.`;
    });
  });
  document.querySelectorAll("[data-load-command-single]").forEach((button) => {
    button.addEventListener("click", () => {
      const card = state.commandCards[Number(button.dataset.loadCommandSingle)];
      renderEntryPropsFromAnalyzed(card.props);
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = `Loaded ${card.title}. Add another prop to place an entry.`;
    });
  });
  document.querySelectorAll("[data-explain-command]").forEach((button) => {
    button.addEventListener("click", () => openExplanationDrawer(state.commandCards[Number(button.dataset.explainCommand)].explanation));
  });
}

function renderModelHealth(health) {
  if (!health) return;
  $("model-health-score").textContent = Math.round(health.trust_score || 0);
  $("model-health-detail").classList.remove("muted-card");
  $("model-health-detail").innerHTML = `
    <div class="suggestion-top">
      <strong>${health.status}</strong>
      <span class="subtle">${health.settled_entries} settled entries · ${health.calibrated_picks} calibrated picks · ${health.paid_entry_mode === "enabled" ? "Paid enabled" : "Paper first"}</span>
    </div>
    <div class="health-bars">
      ${Object.entries(health.components || {}).map(([name, value]) => `
        <div>
          <span>${name.replaceAll("_", " ")}</span>
          <div class="health-bar"><i style="width:${Math.max(0, Math.min(100, Number(value || 0)))}%"></i></div>
        </div>
      `).join("")}
    </div>
    <p>${health.next_steps && health.next_steps.length ? health.next_steps[0] : "Model inputs look healthy."}</p>
  `;
}

async function loadModelHealth() {
  const data = await api("/api/analytics/model-health");
  renderModelHealth(data);
}

async function loadProductAnalytics() {
  if (!$("product-analytics-list")) return;
  const data = await api("/api/experience/analytics");
  const labels = { recommendation_viewed: "Viewed", entry_analyzed: "Analyzed", recommendation_added: "Added", entry_saved: "Saved", entry_settled: "Settled" };
  $("product-analytics-list").innerHTML = `<div class="metric-strip">${(data.funnel || []).map((item) => `<span><strong>${Number(item.count || 0)}</strong><small>${labels[item.event] || friendlyStatus(item.event)}</small></span>`).join("")}</div><p class="subtle">View to analysis ${Number(data.conversion?.view_to_analyze || 0).toFixed(1)}% · view to save ${Number(data.conversion?.view_to_save || 0).toFixed(1)}% · saved to settled ${Number(data.conversion?.save_to_settle || 0).toFixed(1)}%</p>`;
}

async function loadDeployReadiness() {
  if (!$("deploy-readiness-list")) return;
  const data = await api("/api/deploy/readiness");
  $("deploy-readiness-list").innerHTML = `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${escapeHtml(friendlyStatus(data.status))}</strong>
        <span class="subtle">${Number(data.score || 0).toFixed(1)}/100</span>
      </div>
      <div class="checklist-grid">
        ${(data.checks || []).map((check) => `
          <div class="checklist-item status-${check.ok ? "checked" : check.required ? "warning" : "optional"}">
            <strong>${escapeHtml(check.label)}</strong>
            <span>${escapeHtml(check.status)}</span>
            <p>${escapeHtml(check.action)}</p>
          </div>
        `).join("")}
      </div>
    </div>
  `;
}

async function loadRefreshSchedule() {
  const data = await api("/api/automation/refresh-schedule");
  $("refresh-schedule-list").innerHTML = data.jobs.map((job) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${escapeHtml(job.name)}</strong>
        <span class="pill">${escapeHtml(job.time)} Eastern</span>
      </div>
      <p>${escapeHtml(job.action)}</p>
      <p class="subtle">Last completed: ${escapeHtml(job.last_run || "Not recorded")}${job.overdue ? " · Update overdue" : ""}</p>
    </div>
  `).join("");
  const historyPanel = document.createElement("section");
  historyPanel.setAttribute("aria-label", "Season update progress");
  $("refresh-schedule-list").append(historyPanel);
  historyPanel.textContent = "Checking league update records...";
  try {
    const history = await api("/api/players/season-history/overview");
    historyPanel.innerHTML = `<h3>Season update progress</h3>${history.leagues.map((league) => `
      <div class="suggestion compact-suggestion">
        <strong>${escapeHtml(league.sport)} · ${league.completed_today ? "Daily update completed" : "Daily update not completed today"}</strong>
        <p>History checked through ${escapeHtml(league.checkpoint || "Not recorded")} · Last daily success: ${escapeHtml(league.last_daily_success || "Not recorded")}</p>
        <p class="subtle">${escapeHtml(league.message)}</p>
      </div>`).join("")}`;
  } catch {
    historyPanel.textContent = "League update records could not be loaded. Please refresh to try again.";
  }
}

async function waitForBackgroundJob(job, onProgress, { maxAttempts = 145 } = {}) {
  let current = job;
  const deadline = Date.now() + 145000;
  for (let attempt = 0; attempt < maxAttempts && Date.now() < deadline && ["queued", "running", "canceling"].includes(current.status); attempt += 1) {
    if (onProgress) onProgress(current);
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    current = await api(`/api/jobs/${encodeURIComponent(current.job_id)}`, { timeoutMs: 5000 });
  }
  if (onProgress) onProgress(current);
  if (current.status === "failed") throw new Error(current.error || `${current.label || "Background job"} could not finish.`);
  if (current.status === "canceled") throw new Error(`${current.label || "Background job"} was canceled.`);
  if (current.status !== "complete") {
    throw new Error(`${current.label || "Background job"} is still running in the background. Check its status before starting it again.`);
  }
  return current;
}

async function runDailyRefresh() {
  if ($("refresh-schedule-list")) $("refresh-schedule-list").innerHTML = `<div class="suggestion">Running refresh jobs...</div>`;
  const started = await api("/api/automation/start-daily-refresh", { method: "POST" });
  await waitForBackgroundJob(started, (job) => {
    if ($("refresh-schedule-list")) $("refresh-schedule-list").innerHTML = `<div class="suggestion"><p role="status">${escapeHtml(job.phase || "Refreshing data...")}</p>${refreshProgressMarkup(job, "Data refresh progress")}</div>`;
  });
  return Promise.all([loadRefreshSchedule(), loadDataHealth(), loadNotifications(), loadDashboard(), loadDailyBriefing(), loadDailyScanStatus(), loadEntryProgress({ autoCheck: true, refreshProviders: true })]);
}

async function runProviderRefresh(platform, sport, onProgress) {
  const params = new URLSearchParams({ platform, sport });
  const job = await api(`/api/automation/start-provider-refresh?${params.toString()}`, { method: "POST" });
  return waitForBackgroundJob(job, onProgress);
}

async function refreshTodayProviders() {
  if (state.providerRefreshInProgress) return;
  const status = $("today-provider-status");
  const refreshId = ++state.providerRefreshGeneration;
  state.providerRefreshInProgress = true;
  const meter = $("today-provider-progress");
  const renderProviderProgress = (job) => {
    if (!meter || refreshId !== state.providerRefreshGeneration) return;
    meter.hidden = false;
    meter.innerHTML = refreshProgressMarkup(job, "Provider refresh progress");
  };
  renderProviderProgress({ status: "queued", progress: 0 });
  if (status) {
    status.textContent = "Refreshing current provider offers...";
    status.classList.remove("is-fresh", "needs-refresh");
  }
  try {
    const platform = $("props-platform")?.value || "PrizePicks";
    const sport = $("today-sport")?.value || $("props-sport")?.value || "All Sports";
    let latestJob = { status: "queued" };
    return runProviderRefresh(platform, sport, (job) => {
      latestJob = job;
      renderProviderProgress(job);
      if (status && refreshId === state.providerRefreshGeneration) {
        status.textContent = job.phase || "Refreshing providers...";
      }
    }).then(async (job) => {
      if (refreshId !== state.providerRefreshGeneration) return;
      state.providerRefreshInProgress = false;
      if (status) status.textContent = job.result?.message || "Provider refresh complete. Checking feed freshness...";
      await Promise.allSettled([loadDataHealth(), loadDashboard(), loadDailyScanStatus()]);
      try {
        await loadProviderStatus();
      } catch {
        if (status) {
          status.textContent = "Refresh finished, but feed freshness could not be checked.";
          status.classList.add("needs-refresh");
        }
      }
    }).catch((error) => {
      if (refreshId !== state.providerRefreshGeneration) return;
      state.providerRefreshInProgress = false;
      if (meter && !["failed", "canceled"].includes(latestJob.status)) meter.hidden = true;
      trackProductEvent("provider_refresh_failed", "provider", "", { platform, sport });
      if (status) {
        status.textContent = humanErrorMessage(error, "Provider refresh did not finish. Try again.");
        status.classList.add("needs-refresh");
      }
    });
  } catch (error) {
    if (refreshId !== state.providerRefreshGeneration) throw error;
    state.providerRefreshInProgress = false;
    renderProviderProgress({ status: "failed", progress: 0 });
    trackProductEvent("provider_refresh_failed", "provider", "", {
      platform: $("props-platform")?.value || "", sport: $("today-sport")?.value || "",
    });
    if (status) {
      status.textContent = "Provider refresh did not finish. Try again.";
      status.classList.add("needs-refresh");
    }
    throw error;
  }
}

async function loadAdvantageCenter() {
  $("advantage-center-status").textContent = "Checking competitive edge signals...";
  const platform = $("props-platform").value;
  const sport = $("props-sport").value;
  const data = await api(`/api/dashboard/advantage-center?platform=${encodeURIComponent(platform)}&sport=${encodeURIComponent(sport)}`);
  const top = data.top_recommendation;
  const freshness = data.data_freshness || {};
  const providerRows = freshness.providers || [];
  const providerReady = providerRows.length > 0 && providerRows.every((row) => ["fresh", "available", "connected"].includes(row.status));
  $("advantage-center-status").textContent = data.shared_feed?.message || (top
    ? `${data.competitive_features.length} competitive features active · ${data.sport} · Updated ${formatDateTime(freshness.as_of || data.as_of)}`
    : "Advantage Center is active, but no top recommendation is available for this board.");
  $("advantage-journey").innerHTML = [
    ["Live Props", providerReady, providerRows.map((row) => `${row.name}: ${friendlyStatus(row.status)}`).join(" · ") || "Provider check"],
    ["Freshness", providerReady, providerReady ? "Ready" : "Review"],
    ["Ranked", Boolean((data.opportunity_feed || []).length), `${(data.opportunity_feed || []).length} opportunities`],
    ["Evidence", Boolean(top), top ? `Trust ${Number(data.trust_score?.score || 0).toFixed(0)}` : "Waiting"],
    ["Paper", Boolean(top), top ? "Ready to add" : "Waiting"],
    ["Settle", false, "Automatic"],
    ["Calibrate", false, "Results"],
  ].map(([label, ready, detail]) => `
    <div class="journey-step ${ready ? "journey-ready" : ""}">
      <strong>${escapeHtml(label)}</strong>
      <span>${escapeHtml(String(detail))}</span>
    </div>
  `).join("");
  $("advantage-center-list").innerHTML = `
    ${top ? `
      <div class="suggestion advantage-hero">
        <div class="suggestion-top">
          <span class="pill">Top Ranked</span>
          <strong>${escapeHtml(top.title || "Best Opportunity")}</strong>
          <span class="score-pill">${escapeHtml(top.grade || "-")} · ${Number(top.score || 0).toFixed(1)}</span>
        </div>
        <div class="advantage-hero-props">
          ${(top.props || []).map((prop) => `
            <div>
              <strong>${escapeHtml(prop.player || "")}</strong>
              <span>${directionBadge(prop.direction || "Over")} ${escapeHtml(prop.stat || "")} ${prop.line ?? ""}</span>
              <small>${pct(prop.confidence || 0)} confidence · Edge ${Number(prop.edge || 0).toFixed(2)}</small>
            </div>
          `).join("")}
        </div>
        <p>${escapeHtml(top.explanation?.summary || top.summary || "")}</p>
        ${dataStrengthBadges(top.props || [])}
        <div class="button-row">
          <button id="advantage-add-paper" type="button">Add as Paper Entry</button>
          <button class="secondary" data-view-shortcut="performance" type="button">View Calibration</button>
        </div>
      </div>
    ` : ""}
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>Recommendation Trust</strong>
        <span class="pill">${data.trust_score?.label || "No Data"}</span>
      </div>
      <h2>${Number(data.trust_score?.score || 0).toFixed(1)}</h2>
      <p>${(data.trust_score?.flags || ["No flags."]).join(" · ")}</p>
    </div>
    <div class="suggestion compact-suggestion">
      <strong>Best Line Finder</strong>
      <p>${data.best_line_finder?.message || "No line-shop data yet."}</p>
      <p class="subtle">${data.best_line_finder?.positive_edges || 0}/${data.best_line_finder?.checked || 0} legs with better numbers.</p>
    </div>
    <div class="suggestion compact-suggestion">
      <strong>Closing Line Value</strong>
      <p>${data.closing_line_value?.tracked_legs
        ? `${Number(data.closing_line_value?.positive_clv_rate || 0).toFixed(1)}% positive CLV · Avg ${Number(data.closing_line_value?.average_clv || 0).toFixed(2)}`
        : "Collecting verified closing lines"}</p>
      <p class="subtle">${data.closing_line_value?.tracked_legs || 0} verified · ${data.closing_line_value?.quarantined_legs || 0} legacy legs excluded</p>
    </div>
    <div class="suggestion compact-suggestion">
      <strong>Personal Profile</strong>
      <p>${(data.personal_profile?.strengths || []).slice(0, 2).join(" ")}</p>
      <p class="subtle">${(data.personal_profile?.weaknesses || []).slice(0, 1).join(" ")}</p>
    </div>
    <div class="suggestion compact-suggestion">
      <strong>Market Timing</strong>
      <p>${(data.timing_alerts || []).slice(0, 2).map((alert) => `${alert.type}: ${alert.player}`).join(" · ") || "No urgent timing alerts."}</p>
    </div>
    <div class="suggestion compact-suggestion">
      <strong>Bankroll Mode</strong>
      <p>${data.bankroll_strategy?.mode || "balanced"} · Unit ${money(data.bankroll_strategy?.unit_size || 0)} · Max ${Number(data.bankroll_strategy?.max_wager_pct || 0).toFixed(1)}%</p>
    </div>
  `;
  if ($("advantage-add-paper")) {
    $("advantage-add-paper").addEventListener("click", () => loadPaperProps(top.props || []));
  }
  document.querySelectorAll("#advantage-center-list [data-view-shortcut]").forEach((button) => {
    button.addEventListener("click", () => setView(button.dataset.viewShortcut));
  });
  $("watchlist-list").innerHTML = (data.watchlist_alerts || []).map((alert) => `
    <div class="suggestion compact-suggestion">
      <strong>${alert.player} · ${alert.direction} ${alert.stat}</strong>
      <p>${alert.platform} ${alert.line} · ${alert.reason}</p>
    </div>
  `).join("") || `<div class="suggestion compact-suggestion">No watchlist alerts yet.</div>`;
  renderSportsbookSync(data.sportsbook_integrations);
  loadBankrollStrategyFields(data.bankroll_strategy || {});
}

async function loadSportsbookSync() {
  const data = await api("/api/integrations/sportsbooks");
  renderSportsbookSync(data);
}

function renderTrendingGradeDetails(prop) {
  if (prop.research_only) {
    return `<details class="trending-grade-details"><summary>Why Watch?</summary><p>A verified final-results source is not available for this market, so EdgeIQ has not assigned a model grade.</p></details>`;
  }
  const parts = prop.grade_components;
  if (!parts) {
    return `<details class="trending-grade-details"><summary>Why this grade?</summary><p>The grade breakdown is not in this saved result. Reload Trending for current evidence.</p></details>`;
  }
  const contribution = (key, maximum) => `${Number(parts[key] || 0).toFixed(1)}/${maximum}`;
  return `<details class="trending-grade-details">
    <summary>Why this grade?</summary>
    <p>Model confidence ${contribution("model_confidence", 45)} · Data quality ${contribution("data_quality", 30)} · History ${contribution("history", 12)} · Forecast evidence ${contribution("forecast_evidence", 8)} · Market activity ${contribution("market_activity", 5)}</p>
    ${prop.grade_capped ? `<p>Limited forecast evidence caps this research grade below B.</p>` : ""}
  </details>`;
}

async function loadTrendingProps() {
  if (!$("trending-props-list")) return;
  const select = $("trending-props-sport");
  if ($("trending-props-count").textContent === "Not loaded" && select.dataset.userSelected !== "true") {
    const todaySport = $("today-sport")?.value;
    const slateSport = [...(state.dailyBriefing?.summary?.slate || [])]
      .filter((row) => Number(row.props || 0) > 0)
      .sort((a, b) => Number(b.props || 0) - Number(a.props || 0))[0]?.sport;
    const suggested = todaySport && todaySport !== "All Sports" ? todaySport : slateSport;
    if (suggested && [...select.options].some((option) => option.value === suggested)) select.value = suggested;
  }
  const platform = $("trending-props-platform").value;
  const sport = $("trending-props-sport").value;
  const requestId = marketState.beginTrendingLoad();
  updateTrendingSelectionActions();
  $("trending-props-status").textContent = `Loading ${sport} market activity...`;
  $("trending-props-list").innerHTML = Array.from({ length: 5 }, () => `<div class="skeleton-row"></div>`).join("");
  let data;
  try {
    data = await api(`/api/props/trending?platform=${encodeURIComponent(platform)}&sport=${encodeURIComponent(sport)}&limit=15`);
  } catch (error) {
    if (requestId !== marketState.trendingLoadId) return;
    $("trending-props-count").textContent = "Unavailable";
    $("trending-props-status").textContent = humanizeErrorText(error.message);
    $("trending-props-list").innerHTML = `<div class="suggestion compact-suggestion"><strong>Trending props could not load.</strong><p>${escapeHtml(humanizeErrorText(error.message))}</p><button class="secondary" type="button" data-retry-trending>Try again</button></div>`;
    $("trending-props-list").querySelector("[data-retry-trending]")?.addEventListener("click", loadTrendingProps);
    return;
  }
  if (!marketState.acceptTrendingLoad(requestId, data.props)) return;
  $("trending-props-count").textContent = `Top ${data.count || 0}`;
  $("trending-props-status").textContent = data.note || `${data.count || 0} end-to-end trackable props ranked by model and data strength.`;
  $("trending-props-list").innerHTML = marketState.trendingProps.map((prop, index) => `
    <div class="trending-prop-row ${prop.research_only ? "research-only-market" : `trending-grade-${["A", "B", "C", "D"].includes(prop.grade) ? prop.grade.toLowerCase() : "d"}`}">
      <input class="opportunity-select" type="checkbox" data-select-trending-prop="${index}" aria-label="Select ${escapeHtml(prop.player || "prop")}" ${prop.research_only ? "disabled" : ""} />
      <span class="trending-rank">#${Number(prop.rank || index + 1)}</span>
      <span class="grade-chip" title="${prop.research_only ? "Live provider market; verified results unavailable" : "Research grade combines model confidence, data quality, history, and market activity"}">${escapeHtml(prop.research_only ? "Watch" : (prop.grade || "-"))}</span>
      <strong>${escapeHtml(prop.player || "Player")}<small>${escapeHtml(prop.platform || platform)} · ${escapeHtml(prop.sport || sport)} · ${escapeHtml(prop.game || "Matchup unavailable")}</small></strong>
      <span class="trending-stat">${escapeHtml(prop.stat || "Stat")} ${escapeHtml(prop.line ?? "-")}</span>
      <span class="trending-direction">${directionBadge(prop.direction || "Over")}</span>
      <span class="trending-count">${prop.research_only
        ? "Watch only · verified results unavailable"
        : `Research grade ${escapeHtml(prop.grade || "-")} · ${Number(prop.grade_score || 0).toFixed(0)}/100 · ${confidenceLabel(prop.confidence)}`}${Number(prop.trending_count || 0) > 0 ? ` · ${Number(prop.trending_count).toLocaleString()} trending` : ""}</span>
      <button class="secondary" type="button" data-add-trending-prop="${index}" ${prop.research_only ? 'disabled title="Automatic result verification is not connected yet"' : ""}>${prop.research_only ? "View only" : "Add"}</button>
      <button class="secondary compact-button" type="button" data-evidence-trending="${index}">Evidence</button>
      ${renderTrendingGradeDetails(prop)}
    </div>
  `).join("") || `<div class="suggestion compact-suggestion"><strong>No graded ${escapeHtml(sport)} props right now.</strong><p>Try another sport or refresh provider data, then load Trending again.</p></div>`;
  document.querySelectorAll("[data-select-trending-prop]").forEach((checkbox) => {
    checkbox.addEventListener("change", () => toggleTrendingPropSelection(checkbox));
  });
  document.querySelectorAll("[data-add-trending-prop]").forEach((button) => {
    button.addEventListener("click", () => addFeedProp(marketState.trendingProps[Number(button.dataset.addTrendingProp)]));
  });
  document.querySelectorAll("[data-evidence-trending]").forEach((button) => {
    button.addEventListener("click", () => openPropEvidence(marketState.trendingProps[Number(button.dataset.evidenceTrending)], { platform, sport }));
  });
}

function updateTrendingSelectionActions() {
  const count = marketState.trendingSelections.size;
  const sendButton = $("send-selected-trending");
  const clearButton = $("clear-selected-trending");
  const replaceButton = $("replace-with-trending");
  if (sendButton) {
    sendButton.disabled = count === 0;
    sendButton.textContent = `Send selected (${count})`;
  }
  if (clearButton) clearButton.disabled = count === 0;
  if (replaceButton) replaceButton.hidden = count === 0 || state.entryProps.length === 0;
}

function toggleTrendingPropSelection(checkbox) {
  const index = Number(checkbox.dataset.selectTrendingProp);
  const prop = marketState.trendingProps[index];
  if (!prop) return;
  if (!checkbox.checked) {
    marketState.trendingSelections.delete(index);
    updateTrendingSelectionActions();
    return;
  }
  const selected = [...marketState.trendingSelections]
    .map((selectedIndex) => marketState.trendingProps[selectedIndex])
    .filter(Boolean);
  const selectedPlatform = selected[0]?.platform;
  if (selectedPlatform && prop.platform !== selectedPlatform) {
    checkbox.checked = false;
    $("trending-props-status").textContent = `A single entry cannot mix ${selectedPlatform} and ${prop.platform}. Send one sportsbook at a time.`;
    return;
  }
  const maximumLegs = providerMaximumLegs(prop.platform);
  if (marketState.trendingSelections.size >= maximumLegs) {
    checkbox.checked = false;
    $("trending-props-status").textContent = `${prop.platform} supports up to ${maximumLegs} legs in one entry.`;
    return;
  }
  marketState.trendingSelections.add(index);
  updateTrendingSelectionActions();
}

function clearTrendingPropSelection() {
  marketState.trendingSelections.clear();
  document.querySelectorAll("[data-select-trending-prop]").forEach((checkbox) => { checkbox.checked = false; });
  updateTrendingSelectionActions();
}

function sendSelectedTrendingProps(replace = false) {
  const selected = [...marketState.trendingSelections]
    .sort((left, right) => left - right)
    .map((index) => marketState.trendingProps[index])
    .filter(Boolean);
  if (!selected.length) return;
  const transfer = window.EdgeIQReadyNow.planTransfer(
    replace ? [] : state.entryProps, selected.map(entryPropFromFeed), providerMaximumLegs(selected[0].platform),
  );
  if (transfer.error) {
    $("trending-props-status").textContent = `${transfer.error} To start over with this selection, choose Replace draft.`;
    return;
  }
  if (replace && !window.confirm("Replace the current unsaved draft with these props as a paper entry?")) return;
  const hadProps = !replace && state.entryProps.length > 0;
  renderEntryPropsFromAnalyzed(transfer.props);
  if (replace) {
    $("entry-payout-type").value = "standard";
    clearEntryPayoutQuote();
    $("entry-multiplier").value = String(providerBaseMultiplier(selected[0].platform, transfer.props.length) || 1);
  }
  if ((replace || selected.some((prop) => !prop.forecast_paid_eligible)) && $("entry-mode")) {
    $("entry-mode").value = "paper";
    syncEntryActionLabels();
  }
  state.recommendationOrigin = true;
  setView("entries", { showBuilder: true });
  $("entry-status").textContent = `${selected.length} graded ${selected[0].platform} ${selected.length === 1 ? "prop" : "props"} ${hadProps ? "added to the existing slip" : "loaded"}. ${transfer.props.length < 2 ? "Add another prop, then analyze." : "Review and analyze before saving."}`;
}

function renderSportsbookSync(data) {
  if (!$("sportsbook-sync-list") || !data) return;
  const liveMarketData = Boolean(data.market_data_connected);
  $("sportsbook-sync-list").innerHTML = `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${escapeHtml(data.headline || "Sportsbook sync")}</strong>
        <span class="status-pill ${liveMarketData ? "status-connected" : "status-degraded"}">${liveMarketData ? "Market connected" : data.import_ready ? "Import ready" : "Manual"}</span>
      </div>
      <p>${escapeHtml(data.next_step || "")}</p>
      <p class="subtle">${escapeHtml(data.privacy_note || "")}</p>
    </div>
    ${(data.connectors || []).map((connector) => `
      <div class="suggestion compact-suggestion">
        <div class="suggestion-top">
          <strong>${escapeHtml(connector.name)}</strong>
          <span class="status-pill status-${connector.status === "configured" ? "connected" : "degraded"}">${friendlyStatus(connector.status)}</span>
        </div>
        <p>${(connector.capabilities || []).map(escapeHtml).join(" · ") || "No capabilities configured."}</p>
        ${(connector.missing || []).length ? `<p class="subtle">Missing: ${(connector.missing || []).map(escapeHtml).join(" · ")}</p>` : ""}
      </div>
    `).join("")}
  `;
}

function loadBankrollStrategyFields(strategy) {
  if (!strategy || !$("strategy-mode")) return;
  $("strategy-mode").value = strategy.mode || "balanced";
  $("strategy-unit").value = strategy.unit_size ?? 10;
  $("strategy-max-pct").value = strategy.max_wager_pct ?? 5;
  $("strategy-open-exposure-pct").value = strategy.max_open_exposure_pct ?? 15;
  $("strategy-stop-loss-pct").value = strategy.stop_loss_pct ?? 12;
  $("strategy-max-player-entries").value = strategy.max_player_entries ?? 2;
  $("strategy-max-game-entries").value = strategy.max_game_entries ?? 3;
  $("strategy-max-market-entries").value = strategy.max_market_entries ?? 1;
  $("strategy-max-player-exposure").value = strategy.max_player_exposure_pct ?? 7.5;
  $("strategy-paper-first").checked = Boolean(strategy.paper_first);
  $("bankroll-strategy-status").textContent = `${strategy.mode || "balanced"} sizing · single ${Number(strategy.max_wager_pct || 0).toFixed(1)}% · exposure ${Number(strategy.max_open_exposure_pct || 0).toFixed(1)}% · player/game/market limits ${Number(strategy.max_player_entries || 2)}/${Number(strategy.max_game_entries || 3)}/${Number(strategy.max_market_entries || 1)}.`;
}

async function saveBankrollStrategy(event) {
  event.preventDefault();
  const payload = {
    mode: $("strategy-mode").value,
    unit_size: Number($("strategy-unit").value || 10),
    max_wager_pct: Number($("strategy-max-pct").value || 5),
    max_open_exposure_pct: Number($("strategy-open-exposure-pct").value || 15),
    stop_loss_pct: Number($("strategy-stop-loss-pct").value || 12),
    max_player_entries: Number($("strategy-max-player-entries").value || 2),
    max_game_entries: Number($("strategy-max-game-entries").value || 3),
    max_market_entries: Number($("strategy-max-market-entries").value || 1),
    max_player_exposure_pct: Number($("strategy-max-player-exposure").value || 7.5),
    paper_first: $("strategy-paper-first").checked,
  };
  const data = await api("/api/settings/bankroll-strategy", { method: "POST", body: JSON.stringify(payload) });
  loadBankrollStrategyFields(data.strategy);
  await loadPortfolioIntelligence();
  await loadAdvantageCenter();
}

async function loadPortfolioIntelligence(payload = null) {
  const target = $("portfolio-intelligence-summary");
  if (!target) return;
  const data = payload || await api("/api/portfolio/intelligence");
  const concentrations = data.concentrations || [];
  const sharedRisk = data.shared_leg_failure_risk || {};
  const exposureRows = (data.top_players || []).slice(0, 4).map((row) => `
    <span><strong>${escapeHtml(row.label)}</strong><small>${Number(row.entries)} entries · ${money(row.wager)}</small></span>
  `).join("");
  target.classList.remove("muted-card");
  target.innerHTML = `
    <div class="suggestion-top">
      <div><p class="eyebrow">Pending Portfolio</p><h3>${escapeHtml(data.status || "Balanced")} · ${escapeHtml(data.concentration_risk || "LOW")} Risk</h3></div>
      <span class="status-pill ${concentrations.length ? "status-warning" : "status-positive"}">${Number(data.score || 0)}/100</span>
    </div>
    <div class="metric-strip portfolio-metrics">
      <span><strong>${Number(data.pending_real_entries || 0)}</strong><small>Paid Entries</small></span>
      <span><strong>${money(data.open_wager || 0)}</strong><small>Open Wager</small></span>
      <span><strong>${Number(data.bankroll_exposure_pct || 0).toFixed(1)}%</strong><small>Bankroll Exposure</small></span>
      <span><strong>${Number(concentrations.length)}</strong><small>Limit Breaches</small></span>
      <span><strong>${Number(data.overlap_index || 0)}</strong><small>Overlap Index</small></span>
    </div>
    ${exposureRows ? `<div class="metric-strip portfolio-exposure-strip">${exposureRows}</div>` : `<p class="subtle">No paid entries are currently pending.</p>`}
    <p class="subtle">${escapeHtml(sharedRisk.message || "No shared-leg risk detected.")}</p>
    ${(data.top_teams || []).slice(0, 3).length ? `<p class="subtle">Team exposure: ${(data.top_teams || []).slice(0, 3).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)}`).join(" · ")}</p>` : ""}
    ${(data.top_stats || []).length ? `<p class="subtle">Stat exposure: ${(data.top_stats || []).slice(0, 3).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)}`).join(" · ")} · Direction ${(data.directions || []).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)}`).join(" / ")}</p>` : ""}
    ${(data.risk_reasons || []).map((reason) => `<p class="${data.concentration_risk === "HIGH" ? "danger-text" : "warning"}">${escapeHtml(reason)}</p>`).join("")}
    <details class="inline-disclosure"><summary>Exposure by sport, game, and market</summary>
      <p class="subtle">Sport: ${(data.sports || []).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)} cards · ${money(row.allocated_stake)} allocated stake`).join(" · ") || "No paid exposure"}</p>
      <p class="subtle">Game: ${(data.top_games || []).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)} cards · ${money(row.wager)}`).join(" · ") || "No identified games"}</p>
      <p class="subtle">Shared markets: ${(data.shared_markets || []).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)} cards · ${money(row.wager)}`).join(" · ") || "None"}</p>
      <p class="subtle">Provider: ${(data.providers || []).map((row) => `${escapeHtml(row.label)} ${Number(row.entries)} cards · ${money(row.wager)}`).join(" · ") || "No paid exposure"}</p>
      <p class="subtle">${escapeHtml(data.risk_method || "Exposure is descriptive; it does not predict losses.")}</p>
      <button class="secondary" type="button" data-view-shortcut="performance">Review Personal Edge</button>
    </details>
    ${concentrations.slice(0, 4).map((row) => `<p class="${row.severity === "danger" ? "danger-text" : "warning"}">${escapeHtml(row.message)}</p>`).join("")}
  `;
  target.querySelector("[data-view-shortcut='performance']")?.addEventListener("click", () => {
    document.querySelector(".nav-item[data-view='performance']")?.click();
    document.getElementById("personal-edge")?.setAttribute("open", "");
  });
  renderActivePortfolioMonitor(data.monitor || {});
}

async function refreshPortfolioLines() {
  const status = $("portfolio-monitor-refresh-status");
  if (status) status.textContent = "Refreshing current lines for pending paid entries...";
  const data = await api("/api/portfolio/refresh-market-data", { method: "POST" });
  await loadPortfolioIntelligence(data.intelligence);
  if (status) {
    const providers = (data.providers || []).map((row) => `${row.platform}: ${friendlyStatus(row.status)}`).join(" · ");
    status.textContent = `${data.message}${providers ? ` ${providers}` : ""}`;
  }
}

function renderActivePortfolioMonitor(monitor) {
  const target = $("portfolio-monitor-list");
  const count = $("portfolio-monitor-count");
  if (!target || !count) return;
  const entries = monitor.entries || [];
  count.textContent = `${entries.length} pending`;
  count.className = `status-pill ${Number(monitor.action_count || 0) ? "status-warning" : "status-positive"}`;
  if (!entries.length) {
    target.innerHTML = `<div class="empty-state compact-empty"><strong>Nothing needs monitoring</strong><p>${escapeHtml(monitor.headline || "No paid entries are currently pending.")}</p></div>`;
    return;
  }
  target.innerHTML = `
    <p class="portfolio-monitor-headline">${escapeHtml(monitor.headline || "Pending entry monitoring is current.")}</p>
    ${entries.map((entry) => activePortfolioEntryCard(entry)).join("")}
  `;
}

function activePortfolioEntryCard(entry) {
  const status = String(entry.status || "Needs Refresh");
  const alerting = ["Review", "Watch", "Needs Refresh"].includes(status);
  const legs = entry.legs || [];
  return `
    <article class="suggestion compact-suggestion portfolio-monitor-card monitor-${status.toLowerCase().replaceAll(" ", "-")}">
      <div class="suggestion-top">
        <div>
          <strong>${escapeHtml(entry.platform || "Paid entry")} #${Number(entry.id || 0)}</strong>
          <span class="subtle">${money(entry.wager || 0)} · ${formatDateTime(entry.placed_at)}</span>
        </div>
        <span class="status-pill ${alerting ? "status-warning" : "status-positive"}">${escapeHtml(status)}</span>
      </div>
      <div class="portfolio-monitor-legs">
        ${legs.map((leg) => activePortfolioLegRow(leg)).join("")}
      </div>
      <p class="${status === "Review" ? "danger-text" : alerting ? "warning" : "subtle"}">${escapeHtml(entry.action || "Continue normal monitoring.")}</p>
    </article>
  `;
}

function activePortfolioLegRow(leg) {
  const value = leg.line_value;
  const locked = ["Live", "Final", "Awaiting Result"].includes(String(leg.game_state || ""));
  const valueLabel = value === null || value === undefined
    ? locked ? "Offer closed" : "Refresh needed"
    : `${Number(value) > 0 ? "+" : ""}${Number(value).toFixed(1)} line value`;
  const current = leg.current_line === null || leg.current_line === undefined
    ? locked ? "Placement line retained" : "Latest line unavailable"
    : `Latest ${Number(leg.current_line).toFixed(1)}`;
  const tone = leg.movement_status === "Adverse"
    ? "movement-adverse"
    : leg.movement_status === "Favorable"
      ? "movement-favorable"
      : "movement-neutral";
  return `
    <div class="portfolio-monitor-leg ${tone}">
      <div>
        <strong>${escapeHtml(leg.player || "Player")}</strong>
        <span>${escapeHtml(leg.direction || "Over")} ${escapeHtml(leg.stat || "Prop")} ${Number(leg.placed_line || 0).toFixed(1)}</span>
      </div>
      <div class="portfolio-leg-state">
        <strong>${escapeHtml(valueLabel)}</strong>
        <span>${escapeHtml(current)} · ${escapeHtml(leg.game_state || "Pregame")}</span>
      </div>
    </div>
  `;
}

async function saveWatchlistItem(event) {
  event.preventDefault();
  const payload = {
    player: $("watch-player").value.trim(),
    stat: $("watch-stat").value.trim(),
    sport: $("watch-sport").value,
    platform: $("watch-platform").value,
    direction: $("watch-direction").value,
    alert_when: $("watch-alert-when").value,
    target_line: $("watch-target-line").value === "" ? null : Number($("watch-target-line").value),
  };
  if (!payload.player) return;
  await api("/api/watchlist", { method: "POST", body: JSON.stringify(payload) });
  $("watchlist-form").reset();
  await loadAdvantageCenter();
}

async function analyzeBoost(event) {
  event.preventDefault();
  const payload = {
    player: $("boost-player").value.trim(),
    stat: $("boost-stat").value.trim(),
    sport: $("boost-sport").value,
    platform: $("boost-platform").value,
    direction: $("boost-direction").value,
    original_line: Number($("boost-original-line").value),
    boosted_line: Number($("boost-boosted-line").value),
  };
  if (!payload.player || !payload.stat) return;
  const data = await api("/api/market/boost-analysis", { method: "POST", body: JSON.stringify(payload) });
  $("boost-result").classList.remove("muted-card");
  $("boost-result").innerHTML = `
    <div class="suggestion-top">
      <strong>${data.recommendation}</strong>
      <span class="pill">${data.ev_delta > 0 ? "+" : ""}${pct(data.ev_delta)}</span>
    </div>
    <p>${data.player} ${data.direction} ${data.stat} · Projection ${data.projection}</p>
    <p>Original EV ${pct(data.original.ev)} · Boosted EV ${pct(data.boosted.ev)}</p>
    <p class="subtle">${data.reason}</p>
  `;
}

async function loadTimingAlerts() {
  $("timing-alert-status").textContent = "Checking EV, line movement, and confidence...";
  const platform = $("props-platform").value;
  const sport = $("props-sport").value;
  const params = new URLSearchParams({
    platform,
    sport,
    min_confidence: $("timing-min-confidence")?.value || "60",
    min_ev: $("timing-min-ev")?.value || "0",
    alert_type: $("timing-alert-type")?.value || "All",
    hide_outliers: $("timing-hide-outliers")?.checked ? "true" : "false",
  });
  const data = await api(`/api/market/timing-alerts?${params.toString()}`);
  $("timing-alert-status").textContent = data.count
    ? `${data.count} timing alerts · ${data.sport}`
    : "No market timing alerts for this filter.";
  $("timing-alert-list").innerHTML = data.alerts.map((alert, index) => `
    <div class="timing-alert timing-${alert.severity}">
      <div class="suggestion-top">
        <span class="pill">${alert.type}</span>
        <strong>${alert.action}</strong>
        <span class="subtle">Score ${alert.priority_score}</span>
      </div>
      <p><strong>${alert.player}</strong> · ${alert.direction} ${alert.stat} ${alert.line} · ${alert.platform} ${alert.sport}</p>
      <p>${alert.reason}</p>
      <div class="timing-metrics">
        <span>EV ${alert.expected_value > 0 ? "+" : ""}${pct(alert.expected_value)}</span>
        <span>Conf ${pct(alert.confidence)}</span>
        <span>Edge ${Number(alert.edge || 0).toFixed(2)}</span>
        <span>Move ${formatMovement(alert.movement)}</span>
      </div>
      <button class="secondary" data-load-timing-alert="${index}">Load Prop</button>
    </div>
  `).join("") || `<div class="suggestion">No timing alerts yet. Refresh props over time to build line history.</div>`;
  document.querySelectorAll("[data-load-timing-alert]").forEach((button) => {
    button.addEventListener("click", () => {
      const alert = data.alerts[Number(button.dataset.loadTimingAlert)];
      addFeedProp({
        player: alert.player,
        team: alert.player,
        league: alert.sport,
        stat: alert.stat,
        line: alert.line,
        projection: alert.projection,
        direction: alert.direction,
        platform: alert.platform,
        game: alert.game,
        game_time: alert.game_time || "",
        trending_count: 0,
      });
      $("entry-status").textContent = `Loaded market timing alert: ${alert.player} ${alert.direction} ${alert.stat}.`;
    });
  });
}

function openSkepticDrawer(result) {
  const response = result?.response || {};
  const evidence = result?.evidence || {};
  const list = (items) => (items || []).map((item) => `<li>${escapeHtml(item)}</li>`).join("");
  $("drawer-title").textContent = "Challenge this recommendation";
  $("drawer-content").innerHTML = `
    <div class="analysis-card">
      <h3>${result?.grounded ? "Why this could lose" : "Current evidence unavailable"}</h3>
      <p>${escapeHtml(response.answer || "No recorded challenge is available.")}</p>
      ${result?.grounded ? `<p class="subtle">Fragility: ${escapeHtml(evidence.fragility || "Unavailable")} · Calibration: ${escapeHtml(evidence.calibration_status || "Unavailable")} · Offer: ${escapeHtml(evidence.freshness || "Unknown")}</p>` : ""}
    </div>
    ${result?.grounded && response.supporting_evidence?.length ? `<div class="analysis-card"><h3>Other recorded risks</h3><ul>${list(response.supporting_evidence)}</ul></div>` : ""}
    ${result?.grounded && result.invalidating_conditions?.length ? `<div class="analysis-card"><h3>What would invalidate it</h3><ul>${list(result.invalidating_conditions)}</ul></div>` : ""}
    ${response.missing_information?.length ? `<div class="analysis-card"><h3>What remains unknown</h3><ul>${list(response.missing_information)}</ul></div>` : ""}
    ${result?.grounded ? `<p class="subtle">Recorded briefing: ${escapeHtml(evidence.as_of || "Unknown")}. This review does not recheck the live provider line.</p>` : ""}
  `;
  $("recommendation-drawer").hidden = false;
}

function openExplanationDrawer(explanation) {
  if (!explanation) return;
  trackProductEvent("evidence_expanded", "recommendation", "", {
    grade: String(explanation.grade || "").slice(0, 4),
  });
  $("drawer-title").textContent = explanation.title || "Why this pick?";
  $("drawer-content").innerHTML = `
    <div class="grade">${explanation.grade || "-"}</div>
    <p>${explanation.summary || ""}</p>
    <div class="stats-grid" style="margin-top:14px">
      <div class="stat-card"><div class="stat-value">${Number(explanation.score || 0).toFixed(1)}</div><div class="stat-label">Score</div></div>
      <div class="stat-card"><div class="stat-value">${pct(explanation.average_confidence)}</div><div class="stat-label">Avg Confidence</div></div>
      <div class="stat-card"><div class="stat-value">${Number(explanation.average_edge || 0).toFixed(2)}</div><div class="stat-label">Avg Edge</div></div>
      <div class="stat-card"><div class="stat-value">${explanation.source_count || 0}</div><div class="stat-label">Data Sources</div></div>
    </div>
    <div class="analysis-card" style="margin-top:14px">
      <h3>Why EdgeIQ Likes It</h3>
      <p>${explanation.why || "The card blends confidence, edge, source agreement, and timing."}</p>
      <p><strong>Trust:</strong> ${Number(explanation.trust?.score || 0).toFixed(1)} · ${explanation.trust?.label || "No Data"} · <strong>Timing:</strong> ${explanation.timing?.label || "Monitor"}</p>
      ${(explanation.evidence || []).length ? `
        <div class="evidence-list">
          ${explanation.evidence.map((item) => `<span>${escapeHtml(item)}</span>`).join("")}
        </div>
      ` : ""}
      ${explanation.freshness ? `<p><strong>Freshness:</strong> ${escapeHtml(explanation.freshness.label || "Unknown")}</p>` : ""}
    </div>
    <div class="analysis-card" style="margin-top:14px">
      <h3>Probability Evidence</h3>
      <p>Model estimate: ${explanation.calibration?.model_probability == null ? "unavailable" : `${Number(explanation.calibration.model_probability).toFixed(1)}%`} · Displayed confidence: ${explanation.calibration?.display_probability == null ? "unavailable" : `${Number(explanation.calibration.display_probability).toFixed(1)}%`}</p>
      <p>${escapeHtml(explanation.calibration?.label || "Calibration unavailable")} · ${Number(explanation.calibration?.sample_size || 0)} comparable settled predictions · ${Number(explanation.calibration?.segment_sample_size || 0)} in this sport/stat/provider segment</p>
      <p class="subtle">Basis: ${escapeHtml(explanation.calibration?.basis || "No versioned calibration snapshot")}. Calibration error and Brier score are shown in Results when measured, not estimated from this one recommendation.</p>
    </div>
    ${explanation.track_record_context ? `<div class="analysis-card" style="margin-top:14px"><h3>Model Track Record</h3><div data-model-track-record class="subtle">Checking verified settled forecasts...</div></div>` : ""}
    <div class="analysis-card" style="margin-top:14px">
      <h3>Why This Can Lose</h3>
      ${explanation.fragility?.fragility_label ? `<p><strong>Fragility:</strong> ${escapeHtml(explanation.fragility.fragility_label)} · ${Number(explanation.fragility.fragility_score || 0).toFixed(0)}/100 <span class="subtle">(evidence sensitivity, not loss probability)</span></p>` : ""}
      ${(explanation.breakers || []).map((item) => `<p>${escapeHtml(item)}</p>`).join("")}
      <p class="warning">${explanation.no_bet_rule || ""}</p>
    </div>
    <div class="analysis-card" style="margin-top:14px">
      <h3>Line Sensitivity</h3>
      ${explanation.sensitivity?.status === "model_only"
        ? `<p>A ${Number(explanation.sensitivity.line_step).toFixed(1)} move against this pick changes the model estimate from ${Number(explanation.sensitivity.current_model_probability).toFixed(1)}% to ${Number(explanation.sensitivity.adverse_half_point_probability).toFixed(1)}%. ${explanation.sensitivity.survives_adverse_half_point ? "It remains above" : "It falls below"} the ${Number(explanation.sensitivity.research_threshold).toFixed(0)}% research threshold.</p>
           <p>${explanation.sensitivity.first_tested_failing_line != null
             ? `First tested line below threshold: ${Number(explanation.sensitivity.first_tested_failing_line).toFixed(1)}.`
             : explanation.sensitivity.tested_adverse_range_end != null
               ? `Still above threshold through the tested ${Number(explanation.sensitivity.tested_adverse_range_end).toFixed(1)} line.`
               : "Refresh to see the tested line boundary."}</p>
           <p class="subtle">${escapeHtml(explanation.sensitivity.note)}</p>`
        : `<p class="subtle">${escapeHtml(explanation.sensitivity?.reason || "Verified forecast history is insufficient for line sensitivity.")}</p>`}
    </div>
    <h3>Leg Breakdown</h3>
    <div class="suggestion-list">
      ${(explanation.legs || []).map((leg) => `
        <div class="suggestion compact-suggestion">
          <div class="suggestion-top">
            <strong>${leg.player}</strong>
            <span class="subtle">${leg.platform} · ${leg.sport}</span>
          </div>
          <p>${leg.pick} · Projection ${leg.projection ?? "-"} · Confidence ${pct(leg.confidence)} · Edge ${Number(leg.edge || 0).toFixed(2)}</p>
        </div>
      `).join("")}
    </div>
    ${(explanation.signals || []).length ? `
      <h3>Source Signals</h3>
      <div class="suggestion-list">
        ${explanation.signals.map((signal) => `
          <div class="suggestion compact-suggestion">
            <strong>${signal.source} · ${signal.player}</strong>
            <p>${signal.message}</p>
          </div>
        `).join("")}
      </div>
    ` : ""}
    ${(explanation.warnings || []).length ? `<p class="warning">${explanation.warnings.join(" · ")}</p>` : ""}
  `;
  $("recommendation-drawer").hidden = false;
  if (explanation.track_record_context) {
    window.EdgeIQModelTrackRecord?.loadRecommendation(
      explanation.track_record_context,
      $("drawer-content").querySelector("[data-model-track-record]")
    );
  }
}

function closeExplanationDrawer() {
  $("recommendation-drawer").hidden = true;
}

function suggestionExplanation(suggestion, title = "Suggested Entry") {
  const props = suggestion.entry?.props || [];
  const avgConfidence = props.length ? props.reduce((sum, prop) => sum + Number(prop.confidence || 0), 0) / props.length : 0;
  const avgEdge = props.length ? props.reduce((sum, prop) => sum + Number(prop.edge || 0), 0) / props.length : 0;
  return {
    title,
    summary: `${suggestion.leg_count || props.length}-leg ${suggestion.risk_tier || "Standard"} recommendation from EdgeIQ's optimizer.`,
    grade: suggestion.grade,
    score: suggestion.score,
    average_confidence: avgConfidence,
    average_edge: avgEdge,
    source_count: new Set(props.flatMap((prop) => (prop.source_signals || []).map((signal) => signal.source))).size,
    sources: [],
    signals: props.flatMap((prop) => (prop.source_signals || []).map((signal) => ({ ...signal, player: prop.player }))).slice(0, 5),
    warnings: suggestion.warnings || [],
    legs: props.map((prop) => ({
      player: prop.player,
      pick: `${prop.direction || "Over"} ${prop.stat} ${prop.line}`,
      projection: prop.projection,
      confidence: prop.confidence,
      edge: prop.edge,
      platform: prop.platform,
      sport: prop.sport,
    })),
  };
}

function syncMobileSlip() {
  const count = state.entryProps.length;
  $("mobile-slip-count").textContent = count;
  $("mobile-slip-summary").textContent = count ? `${count} leg${count === 1 ? "" : "s"} loaded` : "No props loaded";
  $("mobile-slip-legs").innerHTML = state.entryProps.map((prop, index) => `
    <div class="mobile-slip-leg">
      <span>${index + 1}</span>
      <strong>${shortPropPickText(prop)}</strong>
      <small>${prop.line} · ${prop.projection == null ? "Auto" : prop.projection}</small>
    </div>
  `).join("") || `<p class="subtle">Load a recommendation or add props from the board.</p>`;
  $("mobile-place-entry").disabled = count < 2 || entryReviewState.placementInFlight || !entryReviewState.lastEntryPayload || Boolean(entryReviewState.identityConflict);
  syncEntryActionLabels();
  if ($("entry-wager").value && !$("mobile-slip-wager").value) $("mobile-slip-wager").value = $("entry-wager").value;
  if ($("entry-multiplier").value && !$("mobile-slip-multiplier").value) $("mobile-slip-multiplier").value = $("entry-multiplier").value;
}

function clampProgress(value, min = 0, max = 100) {
  const number = Number(value || 0);
  if (Number.isNaN(number)) return min;
  return Math.max(min, Math.min(max, number));
}

function renderProgressLeg(leg) {
  const progress = clampProgress(leg.progress_percent);
  const bubblePosition = clampProgress(leg.stat_bubble_position || progress, 6, 94);
  const hasLiveStat = leg.actual !== null && leg.actual !== undefined;
  const bubbleEdgeClass = bubblePosition <= 10 ? " bubble-left" : bubblePosition >= 90 ? " bubble-right" : "";
  return `
    <div class="progress-leg progress-leg-${leg.timeline_status || "pending"}">
      <div class="progress-leg-player">
        <strong>${escapeHtml(leg.player)}</strong>
        <span>${escapeHtml(leg.team || leg.game || "Team TBD")}</span>
      </div>
      <span class="leg-matchup">
        <span>${escapeHtml(leg.game || leg.team || "Matchup TBD")}</span>
        <span class="leg-time-chip">${formatGameTime(leg.game_time_label)}</span>
      </span>
      <span class="leg-pick">
        <span class="timeline-chip timeline-${leg.timeline_status || "pending"}">${leg.timeline_label || leg.status}</span>
        <span>${directionBadge(leg.direction || "Over")} ${escapeHtml(leg.stat)}</span>
        <strong>${leg.line}</strong>
      </span>
      <span class="leg-progress-cell">
        <span class="leg-progress-copy">${escapeHtml(leg.progress_text)}</span>
        <span class="leg-meter ${hasLiveStat ? "has-live-stat" : ""}" aria-label="${leg.progress_label}">
          <span class="leg-meter-fill ${leg.status === "Win" ? "is-win" : leg.status === "Loss" ? "is-loss" : ""}" style="width:${progress}%"></span>
          <span class="leg-target-marker" aria-hidden="true"></span>
          <span class="leg-stat-bubble${bubbleEdgeClass}" style="left:${bubblePosition}%">${leg.stat_bubble || leg.progress_label}</span>
        </span>
      </span>
      <span class="leg-meta">
        <span class="leg-clv ${leg.clv && leg.clv.clv < 0 ? "danger-text" : ""}" title="${escapeHtml(leg.clv?.note || "No verified closing line is available.")}">CLV ${leg.clv && leg.clv.clv != null ? Number(leg.clv.clv).toFixed(1) : "Unavailable"}</span>
        <span class="leg-result ${leg.status === "Loss" ? "danger-text" : ""}">${leg.status}</span>
      </span>
      ${leg.settlement_note ? `<span class="leg-settlement-note">${escapeHtml(leg.settlement_note)}</span>` : ""}
      <div class="leg-update">
        <span>Stat update: ${leg.stat_updated_at ? escapeHtml(formatDateTime(leg.stat_updated_at)) : "Not recorded"}</span>
        <span>Last check: ${leg.last_checked_at ? escapeHtml(formatDateTime(leg.last_checked_at)) : "Not recorded"}</span>
        ${leg.timeline_status === "final" ? "" : `<span>Next check: ${leg.retry_state?.stopped ? "Automatic retries stopped" : leg.retry_state?.due ? "Due now" : leg.next_retry_at ? escapeHtml(formatDateTime(leg.next_retry_at)) : "Not scheduled"}</span>`}
      </div>
    </div>
  `;
}

function renderProgressTimeGroups(entry) {
  const groups = entry.time_groups && entry.time_groups.length
    ? entry.time_groups
    : [{ game_time_label: entry.next_game_time_label, legs: entry.legs || [] }];
  return groups.map((group) => `
    <div class="progress-time-group">
      <div class="progress-time-heading">
        <span>${formatGameTime(group.game_time_label)}</span>
        <small>${group.legs.length} leg${group.legs.length === 1 ? "" : "s"}</small>
      </div>
      <div class="progress-legs">
        ${group.legs.map(renderProgressLeg).join("")}
      </div>
    </div>
  `).join("");
}

async function refreshTrackProgress() {
  const status = $("track-progress-status");
  if (!status) return;
  status.textContent = "Checking stored stats and settlement attempts…";
  try {
    await loadEntryProgress({marketDetail: false});
  } catch {
    status.textContent = "Progress unavailable. Refresh to retry.";
  }
}

function attachRevisedPayout(card, entry) {
  const form = document.createElement("form");
  form.className = "track-revised-payout";
  form.innerHTML = `
    <label>Revised payout ($), including stake
      <input type="number" inputmode="decimal" min="0" max="1000000" step="0.01" required placeholder="0.00">
    </label>
    <output aria-live="polite">Stake ${money(entry.wager)} · Enter the total returned</output>
    <button type="submit" class="secondary" disabled>Confirm payout</button>`;
  const input = form.querySelector("input");
  const output = form.querySelector("output");
  const button = form.querySelector("button");
  const stake = Math.round(entry.wager * 100);
  const preview = () => {
    const cents = Math.round(Number(input.value) * 100);
    button.disabled = !input.value || !input.validity.valid;
    const net = cents - stake;
    const result = net > 0 ? "Profit" : net < 0 ? "Loss" : "Break even";
    output.textContent = button.disabled ? `Stake ${money(entry.wager)} · Enter the total returned`
      : `Stake ${money(entry.wager)} · ${result} ${money(Math.abs(net) / 100)}`;
    return cents;
  };
  input.addEventListener("input", preview);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const cents = preview();
    if (button.disabled || !window.confirm(`Settle entry #${entry.id} with a total return of ${money(cents / 100)}? ${output.textContent}`)) return;
    button.disabled = input.disabled = true;
    try {
      await api(`/api/entries/${entry.id}/revised-payout`, {
        method: "POST", body: JSON.stringify({ return_cents: cents, revision: entry.payout_revision, confirm: true }),
      });
      output.textContent = "Payout saved. Refreshing Track…";
      await Promise.allSettled([loadEntryProgress({ marketDetail: false }), loadPending(), loadDashboard(), loadPerformance()]);
    } catch (error) {
      output.textContent = humanErrorMessage(error, "Could not confirm the payout. Refresh Track and check the card.");
      button.disabled = input.disabled = false;
    }
  });
  card.querySelector(".suggestion-top").after(form);
}

async function loadEntryProgress(options = {}) {
  const params = new URLSearchParams();
  if (options.autoCheck === true) params.set("auto_check", "true");
  if (options.refreshProviders === true) params.set("refresh_providers", "true");
  if (options.marketDetail === false) params.set("market_detail", "false");
  const query = params.toString();
  const data = await api(`/api/entries/progress${query ? `?${query}` : ""}`);
  const settled = data.auto_check && data.auto_check.settled ? ` · settled ${data.auto_check.settled}` : "";
  const liveSync = data.live_stats_sync || {};
  const settlementSync = data.settlement_refresh || {};
  const liveDetail = liveSync.skipped
    ? ""
    : ` · ESPN fetched ${liveSync.fetched_rows || 0}, saved ${liveSync.imported || 0}`;
  const automaticDetail = settlementSync.ran_at
    ? ` · automatic check ${formatDateTime(settlementSync.ran_at)}`
    : "";
  $("entry-progress-status").textContent = data.active
    ? `${data.active} active entries · ${data.with_live_stats} with live stat data${settled}${liveDetail}${automaticDetail}`
    : data.auto_check && data.auto_check.settled
      ? `No active placed entries · settled ${data.auto_check.settled}${liveDetail}`
      : "No active placed entries.";
  if (data.settlement_sla?.overdue_legs) {
    $("entry-progress-status").textContent += ` · ${data.settlement_sla.overdue_legs} final-stat SLA overdue`;
  }
  $("entry-progress-list").innerHTML = data.entries.map((entry) => `
    <div class="suggestion">
      <div class="suggestion-top">
        <span class="pill">#${entry.id}</span>
        <strong>${escapeHtml(entry.platform)} · ${entry.entry_mode === "paper" ? "Paper" : "Paid"}</strong>
        <strong class="${entry.live_result === "Loss" ? "danger-text" : ""}">${entry.tracker_status || entry.live_result}</strong>
        <span class="pill">${formatGameTime(entry.next_game_time_label)}</span>
        <span class="subtle">${entry.completed_legs}/${entry.total_legs} final</span>
      </div>
      <p>Confidence ${pct(entry.average_confidence)} · Edge ${Number(entry.average_edge).toFixed(2)} · Projected ${entry.projected_result} · ${formatDateTime(entry.placed_at)}</p>
      ${entry.settlement_sla?.overdue_legs ? `<p class="danger-text">${entry.settlement_sla.overdue_legs} leg${entry.settlement_sla.overdue_legs === 1 ? "" : "s"} overdue for final stats.</p>` : ""}
      ${renderProgressTimeGroups(entry)}
    </div>
  `).join("") || `<div class="suggestion">No active placed entries.</div>`;
  if ($("track-progress-list")) {
    $("track-progress-list").innerHTML = $("entry-progress-list").innerHTML;
    const cards = $("track-progress-list").children;
    data.entries.forEach((entry, index) => {
      if (entry.payout_revision && entry.entry_mode === "real" && entry.wager > 0) {
        attachRevisedPayout(cards[index], entry);
      }
    });
    $("track-progress-status").textContent = `${data.active} active entries · Checked ${formatDateTime(new Date().toISOString())}. Live stats are provisional.`;
  }
  await loadSettlementHealth();
  if (data.auto_check && data.auto_check.settled) {
    Promise.allSettled([
      loadDashboard(),
      loadPending(),
      loadBets(),
      loadPerformance(),
      loadAccuracyLab(),
    ]).then((results) => {
      const failure = results.find((result) => result.status === "rejected");
      if (failure) console.warn("Post-settlement panel refresh failed", failure.reason);
    });
  }
}

async function loadSettlementHealth() {
  const target = $("settlement-health");
  if (!target) return;
  try {
    const data = await api("/api/entries/settlement-health");
    const queue = data.queue || {};
    const job = data.job || {};
    const database = data.database || {};
    const suspicious = data.suspicious_game_time_repairs || {};
    const sportRows = Object.entries(data.by_sport || {}).map(([sport, row]) =>
      `<span class="status-pill ${Number(row.overdue_legs || 0) ? "status-warning" : "status-connected"}">${escapeHtml(sport)}: ${Number(row.pending_legs || 0)} waiting${Number(row.overdue_legs || 0) ? ` · ${Number(row.overdue_legs)} overdue` : ""}</span>`,
    ).join("");
    const needsAttention = data.status === "attention";
    target.classList.toggle("attention", needsAttention);
    target.innerHTML = `
      <div class="settlement-health-heading">
        <strong>Settlement health</strong>
        <span class="status-pill ${needsAttention ? "status-warning" : "status-connected"}">${needsAttention ? "Needs attention" : "Healthy"}</span>
      </div>
      <div class="metric-strip compact-metrics">
        <span><strong>${Number(data.paid_pending_entries || 0)}</strong><small>Paid Pending</small></span>
        <span><strong>${Number(data.overdue_legs || 0)}</strong><small>SLA Overdue</small></span>
        <span><strong>${Number(queue.blocked || 0)}</strong><small>Blocked</small></span>
      </div>
      <div class="settlement-health-tags">${sportRows || '<span class="subtle">No legs are waiting for final stats.</span>'}</div>
      ${job.status && job.status !== "idle" ? `<p class="subtle">Worker: ${escapeHtml(job.phase || job.status)}${job.status === "running" ? ` · ${Number(job.progress || 0)}%` : ""}</p>` : ""}
      ${Number(suspicious.count || 0) ? `<p class="danger-text">${Number(suspicious.count)} large game-date correction${Number(suspicious.count) === 1 ? "" : "s"} require review.</p>` : ""}
      <p class="subtle">${escapeHtml(database.message || "Database status unavailable.")}${Number(database.size_gb || 0) ? ` · ${Number(database.size_gb).toFixed(2)} GB` : ""}</p>
    `;
  } catch (error) {
    target.classList.add("attention");
    target.textContent = `Settlement health could not be loaded: ${humanizeErrorText(error.message)}`;
  }
}

async function loadProps(options = {}) {
  const cascade = options.cascade !== false;
  $("props-status").textContent = "Loading props...";
  const platform = $("props-platform").value;
  const sport = $("props-sport").value;
  const data = await api(`/api/props/top?platform=${encodeURIComponent(platform)}&sport=${encodeURIComponent(sport)}`);
  $("props-status").textContent = sport === "All Sports"
    ? `Grouped by sport · showing up to ${data.per_sport_limit} unique-player props per sport`
    : `Showing top ${data.props.length} unique-player ${sport} props`;
  $("props-table").innerHTML = renderPropRows(data.props, platform, sport);
  document.querySelectorAll("[data-add-prop]").forEach((button) => {
    button.addEventListener("click", () => addFeedProp(data.props[Number(button.dataset.addProp)]));
  });
  document.querySelectorAll("[data-player-detail]").forEach((button) => {
    button.addEventListener("click", () => loadPlayerDetail(data.props[Number(button.dataset.playerDetail)]));
  });
  if (!cascade) return;
  Promise.allSettled([
    loadTrendingGames(platform, sport),
    loadDailyBriefing(),
    loadTimingAlerts(),
  ]);
}

function renderPropRows(props, platform, sport) {
  let previousSport = "";
  return (props || []).map((prop, index) => {
    const propSport = prop.league || prop.sport || sport || "";
    const showGroup = sport === "All Sports" && propSport !== previousSport;
    previousSport = propSport;
    const groupRow = showGroup ? `
      <tr class="sport-group-row">
        <td colspan="10">
          <span>${escapeHtml(propSport || "Other")}</span>
          <small>Top ${Number(prop.sport_rank || 1)}-${Math.min(5, Number(prop.sport_rank || 1) + ((props || []).slice(index + 1).filter((row) => (row.league || row.sport || "") === propSport).length))} shown for this sport</small>
        </td>
      </tr>
    ` : "";
    return `${groupRow}
    <tr>
      <td><span class="sport-rank-chip">${escapeHtml(propSport || "")} #${prop.sport_rank || index + 1}</span></td>
      <td>${prop.platform || platform}</td>
      <td>
        <button class="link-button" data-player-detail="${index}">${escapeHtml(prop.player)}</button>
        <button class="micro-button" data-add-prop="${index}">+</button>
      </td>
      <td>${directionBadge(prop.direction || "Over")}${String(prop.line_offer_type || "").toLowerCase() === "demon" ? `<small class="offer-rule-label">Demon · Over only</small>` : ""}</td>
      <td>${escapeHtml(prop.league || "")}</td>
      <td>${escapeHtml(prop.stat || "")}</td>
      <td>${prop.line ?? "-"}</td>
      <td>${escapeHtml(prop.game || "")}${prop.game_time ? ` · ${formatGameTime(prop.game_time)}` : ""}</td>
      <td>${Number(prop.trending_count || 0).toLocaleString()}</td>
      <td><button class="secondary" data-add-prop="${index}">Add</button></td>
    </tr>`;
  }).join("");
}

const askParlayPlatform = () => $("ai-parlay-platform")?.value || $("props-platform").value;
let askEntryRequest = null;
let askEntrySequence = 0;

async function loadAskParlayGames() {
  const platform = askParlayPlatform();
  const host = $("ai-parlay-games");
  $("ai-parlay-game-filter").hidden = false;
  host.dataset.platform = platform;
  const checked = new Set([...host.querySelectorAll("input:checked")].map((input) => input.value));
  try {
    const data = await api(`/api/entries/generator-games?${new URLSearchParams({ platform, sport: "All Sports" })}`, { timeoutMs: 30000 });
    if (platform !== askParlayPlatform()) return;
    host.innerHTML = (data.games || []).map((game) =>
      `<label class="generator-game-option"><input type="checkbox" value="${escapeHtml(game.key)}" ${checked.has(game.key) ? "checked" : ""}><span>${escapeHtml(game.sport)} · ${escapeHtml(game.game)}<small>${escapeHtml(formatDateTime(game.game_time))}</small></span></label>`
    ).join("") || '<p class="subtle">No cached games today. Refresh Providers on Today and try again.</p>';
  } catch (error) {
    if (platform !== askParlayPlatform()) return;
    if (!checked.size) host.textContent = "Games could not load. Try again.";
    $("ai-parlay-status").textContent = humanErrorMessage(error, "Games could not load.");
  }
}

async function askAiParlay(retry = null) {
  const sequence = ++askEntrySequence;
  $("ai-parlay-status").textContent = "Finding today's best fit...";
  $("ai-parlay-response").classList.add("muted-card");
  $("ai-parlay-response").textContent = "Scoring candidates, checking risk, and looking for clean alternatives...";
  const request = retry || {
      message: $("ai-parlay-input").value || "you need a parlay?",
      platform: askParlayPlatform(),
      sport: $("props-sport").value,
      standard_only: $("ai-parlay-standard").checked,
      positive_ev_3x: $("ai-parlay-ev").checked,
      ...($("ai-parlay-ev").checked ? { sport: "NBA", leg_count: 2 } : {}),
      game_keys: $("ai-parlay-games").dataset.platform === askParlayPlatform()
        ? [...$("ai-parlay-games").querySelectorAll("input:checked")].map((input) => input.value) : [],
  };
  let data;
  try {
    data = await api("/api/ai/parlay-chat", { method: "POST", body: JSON.stringify(request),
      ...(request.positive_ev_3x ? { timeoutMs: 180000 } : {}) });
  } catch (error) {
    if (sequence !== askEntrySequence) return;
    $("ai-parlay-status").textContent = "Search unavailable";
    $("ai-parlay-response").textContent = humanErrorMessage(error, "Try again. Your draft is unchanged.");
    return;
  }
  if (sequence !== askEntrySequence) return;
  askEntryRequest = request;
  state.lastAiRecommendation = data;
  $("ai-parlay-status").textContent = data.ai_enabled
    ? `${data.ai_provider || "AI"} assisted · ${data.model}`
    : `EdgeIQ Local · ${data.model} · ${data.request?.risk_profile || "balanced"} · ${data.request?.sport_label || "All Sports"} · ${data.request?.leg_count || 3} legs${data.ai_error ? ` · ${humanizeErrorText(data.ai_error)}` : ""}`;
  $("ai-parlay-response").classList.remove("muted-card");
  renderAiParlayResponse(data);
}

function plainMatchup(value, sport) {
  const teams = {
    NBA: {ATL:"Atlanta", BOS:"Boston", BKN:"Brooklyn", CHA:"Charlotte", CHI:"Chicago", CLE:"Cleveland",
      DAL:"Dallas", DEN:"Denver", DET:"Detroit", GS:"Golden State", GSW:"Golden State", HOU:"Houston",
      IND:"Indiana", LAC:"Los Angeles Clippers", LAL:"Los Angeles Lakers", MEM:"Memphis", MIA:"Miami",
      MIL:"Milwaukee", MIN:"Minnesota", NO:"New Orleans", NOP:"New Orleans", NY:"New York", NYK:"New York",
      OKC:"Oklahoma City", ORL:"Orlando", PHI:"Philadelphia", PHX:"Phoenix", PHO:"Phoenix", POR:"Portland",
      SAC:"Sacramento", SA:"San Antonio", SAS:"San Antonio", TOR:"Toronto", UTA:"Utah", WAS:"Washington"},
    NFL: {ARI:"Arizona", ATL:"Atlanta", BAL:"Baltimore", BUF:"Buffalo", CAR:"Carolina", CHI:"Chicago",
      CIN:"Cincinnati", CLE:"Cleveland", DAL:"Dallas", DEN:"Denver", DET:"Detroit", GB:"Green Bay",
      HOU:"Houston", IND:"Indianapolis", JAX:"Jacksonville", JAC:"Jacksonville", KC:"Kansas City",
      LAC:"Los Angeles Chargers", LAR:"Los Angeles Rams", LV:"Las Vegas", MIA:"Miami", MIN:"Minnesota",
      NE:"New England", NO:"New Orleans", NYG:"New York Giants", NYJ:"New York Jets", PHI:"Philadelphia",
      PIT:"Pittsburgh", SEA:"Seattle", SF:"San Francisco", TB:"Tampa Bay", TEN:"Tennessee", WAS:"Washington"},
  }[sport];
  const name = code => teams?.[code] || code;
  return String(value || "").replace(/\b([A-Z]{2,4})\s*@\s*([A-Z]{2,4})\b/g, (_, away, home) => `${name(away)} at ${name(home)}`)
    .replace(/\b(against|versus|vs\.?)\s+([A-Z]{2,4})\b/g, (_, prefix, code) => `${prefix} ${name(code)}`);
}

function explanationProse(values, sport) {
  return (Array.isArray(values) ? values : [values]).map(value => {
    const text = humanizeCopilotText(String(value || "")
      .replace(/(?:^|\n)\s*(?:[•*-]|\d+[.)])\s+/g, " ")
      .replace(/\bDirection:\s*(Over|Under)\b/gi, "$1.")
      .replace(/\bMain risk:\s*/gi, "The main risk is ")
      .replace(/\bContext:\s*/gi, "Consider this: "));
    const prose = plainMatchup(text, sport)
      .replace(/\b(\d+(?:\.\d+)?)\s*(?:pp|pts)\b\.?/gi, "$1 percentage points")
      .replace(/\bPRA\b/g, "points, rebounds and assists")
      .replace(/\s*\+\s*(?=assists|rebounds)/gi, " and ");
    return prose && !/[.!?]$/.test(prose) ? prose + "." : prose;
  }).filter(Boolean).join(" ");
}

function renderAiParlayResponse(data) {
  const suggestion = data.suggestion;
  const props = suggestion?.entry?.props || [];
  const reasons = data.local_model?.reasons || [];
  const cautions = data.local_model?.cautions || [];
  const alternatives = data.alternatives || [];
  $("ai-parlay-response").innerHTML = `
    <div class="ai-answer-header">
      ${data.request?.positive_ev_3x ? '<span class="status-pill status-available">3× assumed · verify payout in PrizePicks</span>' : ""}
      <span class="status-pill status-connected">${escapeHtml(data.request?.risk_profile || "balanced")}</span>
      <span class="status-pill ${data.request?.confirmed_only ? "status-connected" : "status-degraded"}">${data.request?.confirmed_only ? "confirmed board" : escapeHtml(data.search?.source || "provider board")}</span>
      <span class="status-pill status-available">${escapeHtml(data.request?.sport_label || "All Sports")}</span>
      <span class="status-pill status-available">${escapeHtml(data.request?.leg_count || 3)} legs · ${escapeHtml(data.request?.direction_filter === "Over" ? "Only Overs" : data.request?.direction_filter === "Under" ? "Only Unders" : "Both directions")}</span>
      ${data.request?.standard_only ? '<span class="status-pill status-available">Standard lines only</span>' : ""}
      ${data.request?.game_keys?.length ? `<span class="status-pill status-available">${data.request.game_keys.length} selected games</span>` : ""}
    </div>
    ${suggestion && data.search?.relaxed ? '<p class="warning">The initial search found no card. This alternative uses looser risk and correlation filters.</p>' : ""}
    <p>${escapeHtml(explanationProse(data.message, data.request?.sport || props[0]?.sport))}</p>
    ${!suggestion && data.search?.can_try_balanced ? '<button type="button" class="secondary" id="ask-try-balanced">Try balanced cards</button>' : ""}
    ${!suggestion && Number.isInteger(data.search?.filtered_offer_count) ? `<p class="subtle">${data.search.filtered_offer_count} matching offers before card checks.</p>` : ""}
    ${suggestion ? `
      <div class="ai-slip-summary">
        <div>
          <strong>${escapeHtml(suggestion.grade || "-")} · ${escapeHtml(suggestion.action || "Recommendation")}</strong>
          <p>${escapeHtml(suggestion.leg_count || props.length)} legs · ${escapeHtml(suggestion.risk_tier || "Standard")} · score ${Number(data.local_model?.selected_score || suggestion.score || 0).toFixed(1)}</p>
          ${suggestionMetaRow(suggestion)}
          ${suggestion.preview_3x ? `<p>${suggestion.preview_3x.all_hit_probability}% chance both hit · +${suggestion.preview_3x.expected_value}% EV at 3×</p>` : ""}
          ${confidenceMoveNotes(props)}
        </div>
        <button class="secondary" data-load-ai-suggestion="0">Load Paper Draft</button>
        <button class="secondary" data-explain-ai-suggestion>Why?</button>
      </div>
      <div class="ai-leg-list">
        ${props.map((prop, index) => `
          <div class="ai-leg-row">
            <strong>${escapeHtml(prop.player)}</strong>
            <span>${directionBadge(prop.direction || "Over")} ${escapeHtml(prop.stat)} ${escapeHtml(prop.line ?? "")}</span>
            <small>${escapeHtml(prop.sport || "")}${prop.game ? ` · ${escapeHtml(plainMatchup(prop.game, prop.sport))}` : ""}</small>
            ${prop.revision_pick_key ? `<label><input type="checkbox" data-keep-ai-leg="${index}"> Keep leg ${index + 1}</label>` : ""}
          </div>
        `).join("")}
      </div>
      ${props.length && props.every((prop) => prop.revision_pick_key) ? `<div class="toolbar">
        <label>Revised card size <input id="ai-revision-size" type="number" min="2" max="8" value="${props.length}"></label>
        <button class="secondary" id="revise-ai-card" type="button">Replace Unchecked Legs</button>
      </div><p id="ai-revision-status" role="status"></p>` : ""}
    ` : ""}
    ${suggestion ? `<div class="ai-reason-grid">
      <div>
        <strong>Why this one</strong>
        <p>${escapeHtml(explanationProse(reasons.length ? reasons : "This card ranked highest for its projected edge, confidence and data quality."))}</p>
      </div>
      <div>
        <strong>Watchouts</strong>
        <p>${escapeHtml(explanationProse(cautions.length ? cautions : "Check for injuries and line changes before placing the card."))}</p>
      </div>
    </div>` : ""}
    ${alternatives.length ? `
      <div class="ai-alternatives">
        <strong>Alternatives</strong>
        ${alternatives.map((candidate, index) => `
          <button class="secondary ai-alt-button" data-load-ai-suggestion="${index + 1}">
            <span>${escapeHtml(candidate.grade || "-")} · ${escapeHtml(candidate.leg_count)} legs · ${escapeHtml((candidate.entry?.props || []).map((prop) => prop.player).join(", "))}</span>
            ${modelTrustBadge(candidate, candidate.entry?.props || [])}
            ${candidate.preview_3x ? `<span>+${candidate.preview_3x.expected_value}% EV at 3× · ${candidate.preview_3x.all_hit_probability}% chance both hit</span>` : ""}
            ${candidate.kelly_scenario?.stake != null ? `<span>Quarter-Kelly estimate ${escapeHtml(money(candidate.kelly_scenario.stake))}</span>` : ""}
          </button>
        `).join("")}
      </div>
    ` : ""}
  `;
  const loadable = [suggestion, ...alternatives].filter(Boolean);
  $("ask-try-balanced")?.addEventListener("click", () => {
    if (askEntryRequest) askAiParlay({ ...askEntryRequest, try_balanced: true });
  });
  document.querySelectorAll("[data-load-ai-suggestion]").forEach((button) => {
    button.addEventListener("click", () => {
      const selected = loadable[Number(button.dataset.loadAiSuggestion)];
      if (!selected) return;
      if (state.entryProps.length && !window.confirm("Replace the current Entry Builder draft with this paper card?")) return;
      $("entry-mode").value = "paper";
      renderEntryPropsFromAnalyzed(selected.entry.props);
      if (selected.preview_3x) {
        $("entry-payout-type").value = "standard";
        syncEntryPayoutTiers();
        clearEntryPayoutQuote();
      }
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = "Paper draft loaded from Ask EdgeIQ. Analyze it before saving.";
    });
  });
  document.querySelector("[data-explain-ai-suggestion]")?.addEventListener("click", explainAiSuggestion);
  $("revise-ai-card")?.addEventListener("click", (event) => withButtonBusy(event.currentTarget, "Revising…", async () => {
    if (!askEntryRequest) return;
    const sequence = ++askEntrySequence;
    const kept = new Set([...$("ai-parlay-response").querySelectorAll("[data-keep-ai-leg]:checked")]
      .map((control) => Number(control.dataset.keepAiLeg)));
    const sizeField = $("ai-revision-size");
    if (!sizeField.reportValidity()) return;
    const legCount = Number(sizeField.value);
    const status = $("ai-revision-status");
    if (kept.size > legCount) {
      status.textContent = "Uncheck a kept leg or increase the revised card size.";
      return;
    }
    status.textContent = "Rechecking exact offers and searching for replacements…";
    const request = {
      ...askEntryRequest, leg_count: legCount,
      locked_picks: props.filter((_, index) => kept.has(index)).map((prop) => prop.revision_pick_key),
      replaced_picks: props.filter((_, index) => !kept.has(index)).map((prop) => prop.revision_pick_key),
    };
    try {
      const revised = await api("/api/ai/parlay-chat", { method: "POST", body: JSON.stringify(request),
        ...(request.positive_ev_3x ? { timeoutMs: 180000 } : {}) });
      if (sequence !== askEntrySequence) return;
      if (!revised.suggestion) {
        status.textContent = revised.message;
        return;
      }
      askEntryRequest = request;
      state.lastAiRecommendation = revised;
      renderAiParlayResponse(revised);
      $("ai-revision-status").textContent = "Revised card ready. Review it before loading.";
    } catch (error) {
      if (sequence === askEntrySequence) status.textContent = humanErrorMessage(error, "The previous card was kept.");
    }
  }));
}

async function explainAiSuggestion() {
  const current = state.lastAiRecommendation || {};
  if (!current.suggestion) return;
  lastCopilotResponse = null;
  $("copilot-response").classList.add("muted-card");
  $("copilot-response").textContent = "Checking the recommendation snapshot and alternatives...";
  const data = await api("/api/ai/explain-recommendation", {
    method: "POST",
    body: JSON.stringify({
      question: "Why is this card preferred, what could make it lose, and is there a stronger replacement leg?",
      suggestion: current.suggestion,
      alternatives: current.alternatives || [],
    }),
  });
  renderCopilotResponse(data);
}

let copilotFocus = null;
let copilotResponseMode = "standard";
let lastCopilotResponse = null;
let copilotRequestId = 0;

async function askCopilot() {
  const requestId = ++copilotRequestId;
  lastCopilotResponse = null;
  $("copilot-response").classList.add("muted-card");
  $("copilot-response").textContent = "Collecting verified EdgeIQ evidence...";
  const line = $("copilot-line").value;
  const context = { sport: $("props-sport").value, platform: $("props-platform").value };
  if (copilotFocus && (copilotFocus.sport !== context.sport || copilotFocus.platform !== context.platform)) {
    copilotFocus = null;
  }
  const player = $("copilot-player").value.trim();
  trackProductEvent("ask_edgeiq_query", "copilot", "", context);
  try {
    const data = await streamCopilot({
        question: $("copilot-question").value,
        player,
        stat: $("copilot-stat").value.trim(),
        line: line === "" ? null : Number(line),
        focus: copilotFocus,
        ...context,
      }, (label) => {
        if (requestId === copilotRequestId) $("copilot-response").textContent = label;
    });
    if (requestId !== copilotRequestId) return;
    trackProductEvent("ask_edgeiq_result", "copilot", "", {
      ...context, grounded: Boolean(data.grounded), ai_fallback: Boolean(data.ai_error),
    });
    if (data.focus) copilotFocus = data.focus;
    else if (player) copilotFocus = null;
    renderCopilotResponse(data);
  } catch (error) {
    if (requestId !== copilotRequestId) return;
    trackProductEvent("ask_edgeiq_failed", "copilot", "", context);
    throw error;
  }
}

function renderCopilotResponse(data) {
  lastCopilotResponse = data;
  const response = data.response || {};
  const citationMap = new Map((data.citations || []).map((row) => [row.id, row]));
  const usedCitationIds = new Set(response.citations || []);
  const quick = copilotResponseMode === "quick";
  const detailed = ["analyst", "quant"].includes(copilotResponseMode);
  const numericFacts = (data.quantitative_facts || []).filter((fact) => usedCitationIds.has(fact.citation_id) && citationMap.has(fact.citation_id));
  const claimReferences = (data.fact_references || []).filter((reference) => usedCitationIds.has(reference.citation_id) && citationMap.has(reference.citation_id)).slice(0, 8);
  $("copilot-response").classList.remove("muted-card");
  $("copilot-response").innerHTML = `
    <div class="ai-answer-header">
      <span class="status-pill status-connected">${escapeHtml(data.provider || "EdgeIQ Local")}</span>
      <span class="status-pill ${data.grounded ? "status-available" : "status-warning"}">${data.grounded ? "Grounded" : "Needs details"}</span>
      <span class="subtle">${escapeHtml(data.model || "")}</span>
    </div>
    <section class="copilot-decision-brief">
      <div class="copilot-bottom-line"><span>Bottom line</span><h3>${escapeHtml(humanizeCopilotText(response.recommendation || "Evidence review"))}</h3><p>${escapeHtml(explanationProse(response.answer || "No answer was available."))}</p></div>
      <div class="copilot-brief-grid ${quick ? "copilot-brief-quick" : ""}">
        ${quick ? "" : `
        <div><strong>Why</strong><p>${escapeHtml(explanationProse((response.supporting_evidence || []).slice(0, 4)) || "No verified evidence was available.")}</p></div>
        `}
        <div><strong>What could go wrong</strong><p>${escapeHtml(humanizeCopilotText(response.counterargument || "No counterargument was returned."))}</p></div>
        ${quick ? "" : `
        <div><strong>Suggested action</strong><p>${escapeHtml(humanizeCopilotText(response.suggested_correction || "No correction was suggested."))}</p></div>
        `}
        <div><strong>Still unknown</strong><p>${escapeHtml(explanationProse((response.missing_information || []).slice(0, 4)) || "No important gaps were reported.")}</p></div>
      </div>
    </section>
    ${copilotResponseMode === "quant" ? `<div class="copilot-quant-facts"><strong>Recorded figures</strong>${numericFacts.length
      ? `<dl>${numericFacts.map((fact) => `<div><dt>${escapeHtml(fact.subject)} · ${escapeHtml(fact.label)}</dt><dd>${escapeHtml(Number(fact.value).toLocaleString())}</dd></div>`).join("")}</dl>`
      : `<p class="subtle">No source-linked numeric breakdown was returned for this answer.</p>`}
      ${claimReferences.length ? `<strong>Numbers checked in this answer</strong><ul>${claimReferences.map((reference) => `<li>${escapeHtml(reference.number)} · ${escapeHtml(humanizeCopilotText(citationMap.get(reference.citation_id)?.label || "Recorded source"))}</li>`).join("")}</ul>` : ""}</div>` : ""}
    <div class="source-heading">Sources used</div>
    <div class="citation-row">
      ${(response.citations || []).map((id) => {
        const citation = citationMap.get(id);
        const label = escapeHtml(humanizeCopilotText(citation?.label || id));
        const timing = citation?.captured_at ? `Captured ${formatDateTime(citation.captured_at)}` : "Current EdgeIQ snapshot";
        const sourceLabel = detailed ? `${label} · ${escapeHtml(timing)}` : label;
        const selection = citation?.selection_reason ? ` · Selected: ${escapeHtml(citation.selection_reason)}` : "";
        const title = `${label} · ${escapeHtml(timing)}${selection}`;
        return /^https?:\/\//i.test(citation?.source_url || "")
          ? `<a class="copilot-source" href="${escapeHtml(citation.source_url)}" target="_blank" rel="noopener" title="${title}">${sourceLabel}</a>`
          : `<span class="copilot-source" title="${title}">${sourceLabel}</span>`;
      }).join("")}
    </div>
    ${data.ai_error ? `<p class="subtle"><strong>EdgeIQ evidence summary</strong> · The local AI answer could not be verified. This fallback explains recorded evidence; it does not confirm live offers or add legs.</p>` : ""}
  `;
}

function humanizeCopilotText(value) {
  return String(value || "")
    .replaceAll("_", " ")
    .replace(/[*`#]+/g, "")
    .replace(/[{}\[\]"]/g, "")
    .replace(/\s+/g, " ")
    .replace(/^[-*#\s]+/, "")
    .trim();
}

async function evaluateCopilotModel() {
  const data = await api("/api/ai/evaluate-model", {
    method: "POST",
    body: JSON.stringify({ model: $("copilot-model").value.trim() }),
  });
  const status = $("copilot-model-status");
  status.textContent = data.passed
    ? `${data.model} passed the single-card check. Full qualification has not been run.`
    : `${data.model} did not pass the single-card check: ${humanizeErrorText(data.error || data.note)}`;
  status.className = data.passed ? "success-text" : "warning-text";
}

async function loadTrendingGames(platform = $("props-platform").value, sport = $("props-sport").value) {
  const data = await api(`/api/games/trending?platform=${encodeURIComponent(platform)}&sport=${encodeURIComponent(sport)}`);
  $("trending-games-status").textContent = data.games.length
    ? `${data.games.length} games today · ${data.ranked_player_count} ranked players in view`
    : "No games scheduled for today.";
  $("trending-games-list").innerHTML = data.games.map((game) => {
    const players = game.ranked_players.length ? game.ranked_players : game.top_players;
    return `
      <div class="game-card">
        <div class="suggestion-top">
          <div>
            <span class="pill">${game.sport}</span>
            <strong>${game.game}</strong>
          </div>
          <span class="subtle">${Number(game.trending_count || 0).toLocaleString()} trending</span>
        </div>
        <p>${game.prop_count} props · ${game.ranked_player_count} ranked-player matches</p>
        <div class="player-chip-row">
          ${players.map((player) => `
            <span class="player-chip ${player.ranked ? "ranked" : ""}">
              ${player.player}${player.ranked ? " · ranked" : ""}
            </span>
          `).join("")}
        </div>
      </div>
    `;
  }).join("") || `<div class="suggestion">No trending games available.</div>`;
}

async function loadPlayerDetail(prop) {
  const detail = $("player-detail");
  detail.hidden = false;
  detail.classList.add("muted-card");
  detail.innerHTML = `Loading ${prop.player}...`;
  const data = await api(`/api/players/${encodeURIComponent(prop.player)}?platform=${encodeURIComponent(prop.platform || $("props-platform").value)}&sport=${encodeURIComponent(prop.league || $("props-sport").value)}`);
  detail.classList.remove("muted-card");
  detail.innerHTML = `
    <div class="suggestion-top">
      <div>
        <span class="pill">${data.sports.join(", ") || "Player"}</span>
        <strong>${data.player}</strong>
      </div>
      <button class="secondary" id="close-player-detail">Close</button>
    </div>
    <p>${data.teams.join(", ") || "Team unavailable"} · ${data.prop_count} active props · Avg confidence ${pct(data.average_confidence)} · Avg edge ${Number(data.average_edge).toFixed(2)}</p>
    ${playerResearchBars(data.props)}
    <div class="table-wrap compact">
      <table>
        <thead><tr><th>Platform</th><th>Stat</th><th>Line</th><th>Move</th><th>Hit Rate</th><th>Projection</th><th>Confidence</th><th></th></tr></thead>
        <tbody>
          ${data.props.map((playerProp, index) => `
            <tr>
              <td>${playerProp.platform}</td>
              <td>${directionBadge(playerProp.direction || "Over")} ${playerProp.stat}</td>
              <td>${playerProp.line}</td>
              <td>${formatMovement(playerProp.line_movement)}</td>
              <td>${pct(playerProp.hit_rate.estimated_hit_rate)}</td>
              <td>${playerProp.projection}</td>
              <td>${pct(playerProp.confidence)}</td>
              <td><button class="secondary" data-add-player-prop="${index}">Add</button></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
  $("close-player-detail").addEventListener("click", () => {
    detail.hidden = true;
  });
  document.querySelectorAll("[data-add-player-prop]").forEach((button) => {
    button.addEventListener("click", () => addFeedProp({
      ...data.props[Number(button.dataset.addPlayerProp)],
      league: data.props[Number(button.dataset.addPlayerProp)].sport,
    }));
  });
}

function playerResearchBars(props = []) {
  const rows = [...props]
    .sort((a, b) => Number(b.confidence || 0) - Number(a.confidence || 0))
    .slice(0, 6);
  if (!rows.length) return "";
  return `
    <div class="analysis-card player-research-bars">
      <h3>Prop Research Snapshot</h3>
      ${rows.map((prop) => {
        const confidence = Math.max(0, Math.min(100, Number(prop.confidence || 0)));
        const edge = Math.max(0, Math.min(100, Math.abs(Number(prop.edge || 0)) * 12));
        return `
          <div class="research-bar-row">
            <span>${escapeHtml(prop.stat)} ${prop.line ?? ""}</span>
            <div class="research-bar"><i style="width:${confidence}%"></i></div>
            <small>${pct(confidence)} conf · edge ${Number(prop.edge || 0).toFixed(2)}</small>
            <div class="research-bar edge-bar"><i style="width:${edge}%"></i></div>
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function formatMovement(movement) {
  if (!movement || movement.previous == null) return "flat";
  const prefix = movement.change > 0 ? "+" : "";
  return `${movement.direction} ${prefix}${Number(movement.change).toFixed(1)}`;
}

function entryDirectionAllowed(prop, direction) {
  return entryPropFromFeed(prop).allowed_directions.includes(direction);
}

function gameStartInputValue(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (part) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function gameStartFromInput(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function entryPropFromFeed(prop) {
  const demonOnly = String(prop.platform || "").toLowerCase() === "prizepicks"
    && (String(prop.line_offer_type || "").toLowerCase() === "demon" || Boolean(prop.is_premium_line));
  const declaredDirections = Object.prototype.hasOwnProperty.call(prop, "allowed_directions")
    ? (Array.isArray(prop.allowed_directions) ? prop.allowed_directions : []) : ["Over", "Under"];
  const allowedDirections = declaredDirections.filter((value) =>
    ["Over", "Under"].includes(value) && (!demonOnly || value === "Over"));
  return {
    player: prop.player,
    player_identity_id: prop.player_identity_id ?? null,
    player_provider: prop.player_provider || prop.platform || "",
    provider_player_id: prop.provider_player_id || prop.player_id || "",
    provider_event_id: prop.provider_event_id || prop.game_id || prop.event_id || "",
    provider_offer_id: prop.provider_offer_id || prop.projection_id || prop.offer_id || "",
    team: prop.team || "",
    position: prop.position || "",
    sport: prop.sport || prop.league || "WNBA",
    stat: prop.stat || "Points",
    line: Number(prop.line || 0),
    baseline_line: prop.baseline_line ?? null,
    standard_line: prop.standard_line ?? null,
    line_offer_type: prop.line_offer_type || "standard",
    adjusted_line: Boolean(prop.adjusted_line),
    is_discounted_line: Boolean(prop.is_discounted_line),
    is_premium_line: Boolean(prop.is_premium_line),
    line_discount: Number(prop.line_discount || 0),
    projection: prop.projection ?? null,
    confidence: prop.confidence ?? null,
    direction: prop.direction || "Over",
    preferred_direction: prop.preferred_direction || "",
    allowed_directions: allowedDirections,
    platform: prop.platform || $("entry-platform").value,
    game: prop.game || "",
    game_time: prop.game_time || "",
    season_type: prop.season_type || prop.seasonType || "",
    trending_count: Number(prop.trending_count || 0),
    auto_projected: prop.auto_projected,
    provider_backed: prop.provider_backed,
    projection_source: prop.projection_source,
    model_version: prop.model_version || "",
    feature_as_of: prop.feature_as_of || "",
    forecast_snapshot: prop.forecast_snapshot || {},
    forecast_paid_eligible: Boolean(prop.forecast_paid_eligible),
    data_quality: prop.data_quality,
    data_strength: prop.data_strength,
    end_to_end_confirmed: Boolean(prop.end_to_end_confirmed),
    settlement_path_supported: prop.settlement_path_supported,
    settlement_reason: prop.settlement_reason || "",
    settlement_provider: prop.settlement_provider || "",
    recommendation_snapshot_id: prop.recommendation_snapshot_id || "",
    leg_recommendation_snapshot_id: prop.leg_recommendation_snapshot_id || "",
    offer_snapshot_id: prop.offer_snapshot_id || "",
  };
}

function entrySourcePlatforms(props = state.entryProps) {
  return [...new Set((props || []).map((prop) => String(prop.platform || "").trim()).filter(Boolean))];
}

function sameEntryMarket(left, right) {
  const playerKey = (value) => String(value || "").normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]/g, "");
  return playerKey(left.player) === playerKey(right.player)
    && String(left.sport || "").toUpperCase() === String(right.sport || "").toUpperCase()
    && uploadedStatKey(left.stat) === uploadedStatKey(right.stat)
    && Number(left.line) === Number(right.line)
    && (!left.game_time || !right.game_time || String(left.game_time) === String(right.game_time));
}

function syncEntryPlatformFromProps(props = state.entryProps) {
  const platforms = entrySourcePlatforms(props);
  if (platforms.length === 1 && $("entry-platform")) {
    $("entry-platform").value = platforms[0];
    if (typeof syncEntryActionLabels === "function") syncEntryActionLabels();
  }
  return platforms;
}

function providerBaseMultiplier(platform, legCount) {
  const schedules = {
    PrizePicks: { 2: 3, 3: 6, 4: 10, 5: 20, 6: 37.5 },
    Underdog: { 2: 3.5, 3: 6.5, 4: 10, 5: 20, 6: 35, 7: 65, 8: 120 },
  };
  return schedules[platform]?.[Number(legCount)] || null;
}

function providerMaximumLegs(platform) {
  if (platform === "Underdog" || platform === "Sleeper") return 8;
  if (platform === "DraftKings Pick6") return 7;
  if (platform === "PrizePicks") return 6;
  return 5;
}

function addFeedProp(prop) {
  const nextProp = entryPropFromFeed(prop);
  if (!nextProp.allowed_directions.includes(nextProp.direction)) {
    $("entry-status").textContent = `This offer does not support ${nextProp.direction}. Refresh the sportsbook offer and choose an available direction.`;
    setView("entries", { showBuilder: true });
    return false;
  }
  const existingPlatforms = entrySourcePlatforms();
  if (existingPlatforms.length && nextProp.platform && !existingPlatforms.includes(nextProp.platform)) {
    $("entry-status").textContent = `This entry already contains ${existingPlatforms[0]} props. Build a separate ${nextProp.platform} entry.`;
    setView("entries", { showBuilder: true });
    return false;
  }
  if (state.entryProps.length >= providerMaximumLegs(nextProp.platform)
      || state.entryProps.some((item) => item.player === nextProp.player && item.stat === nextProp.stat && item.game_time === nextProp.game_time)) {
    $("entry-status").textContent = "This prop is already in the entry, or the sportsbook's leg limit has been reached. Review the entry before adding more.";
    setView("entries", { showBuilder: true });
    return false;
  }
  invalidateEntryReview();
  state.entryProps.push(nextProp);
  trackProductEvent("recommendation_added", "prop", nextProp.recommendation_snapshot_id || `${nextProp.player}|${nextProp.stat}`, { platform: nextProp.platform, sport: nextProp.sport });
  state.recommendationSnapshotId = nextProp.recommendation_snapshot_id || state.recommendationSnapshotId;
  syncEntryPlatformFromProps();
  renderEntryProps();
  setView("entries", { showBuilder: true });
  const demonNote = nextProp.allowed_directions?.length === 1
    ? ` This ${nextProp.platform} offer supports ${nextProp.allowed_directions[0]} only.`
    : "";
  $("entry-status").textContent = `${prop.player} added. Projection will auto-fill unless you enter one.${demonNote}`;
  return true;
}

function clearPreparedHandoff() {
  entryHandoffRequestId += 1;
  entryHandoffExpiresAt = 0;
  if ($("entry-handoff")) {
    $("entry-handoff").textContent = "No handoff prepared yet.";
    $("entry-handoff").classList.add("muted-card");
  }
}

function handoffIsCurrent() {
  if (entryHandoffExpiresAt && Date.now() < entryHandoffExpiresAt) return true;
  clearPreparedHandoff();
  $("entry-status").textContent = "Provider lines may have changed. Prepare a fresh handoff before using this slip.";
  return false;
}

function invalidateEntryReview() {
  entryReviewState.invalidate();
  clearPreparedHandoff();
  state.recommendationSnapshotId = "";
  ["ai-review-entry", "prepare-handoff", "place-entry"].forEach((id) => {
    if ($(id)) $(id).disabled = true;
  });
  if ($("entry-analysis")) {
    $("entry-analysis").textContent = "Analyze this entry to see its current assessment.";
    $("entry-analysis").classList.add("muted-card");
  }
  if (typeof renderEntryReviewOverview === "function") renderEntryReviewOverview();
}

function loadPaperProps(props) {
  invalidateEntryReview();
  state.entryProps = (props || []).map(entryPropFromFeed);
  if ($("entry-mode")) $("entry-mode").value = "paper";
  if ($("entry-platform") && props?.[0]?.platform) $("entry-platform").value = props[0].platform;
  renderEntryProps();
  setView("entries", { showBuilder: true });
  $("entry-status").textContent = `${state.entryProps.length} paper ${state.entryProps.length === 1 ? "prop" : "props"} loaded for review.`;
}

async function manageDatabase(action) {
  const result = await api(`/api/data/${action}`, { method: "POST" });
  const artifact = result[action === "backup" ? "backup" : "export"];
  $("data-management-status").textContent = `${action === "backup" ? "Backup" : "Export"} created: ${artifact.path}`;
}

async function optimizeBoardHistory() {
  const status = $("data-management-status");
  const preview = await api("/api/data/compact-board-history", { method: "POST" });
  if (!preview.eligible) {
    status.textContent = preview.message;
    return;
  }
  const approved = window.confirm(
    `${preview.eligible.toLocaleString()} redundant provider checkpoints can be removed. `
    + "EdgeIQ will create a backup first and preserve opening, latest, changed, analyzed, and settled evidence. Continue?"
  );
  if (!approved) {
    status.textContent = "History optimization canceled. No records were changed.";
    return;
  }
  status.textContent = "Creating a backup and optimizing provider history...";
  const result = await api("/api/data/compact-board-history?execute=true", { method: "POST" });
  status.textContent = `${result.message} Backup: ${result.backup?.path || "created"}.`;
}

function renderEntryProps() {
  syncEntryPayoutTiers();
  const hasCard = state.entryProps.length >= 2;
  const reviewTab = document.querySelector('[data-entry-step="review"]');
  if (reviewTab) reviewTab.disabled = !hasCard;
  if ($("entry-props-next")) $("entry-props-next").disabled = !hasCard;
  if ($("analyze-entry")) $("analyze-entry").disabled = !hasCard;
  if (!hasCard && $("prop-form")?.dataset?.activeStep === "review") {
    document.querySelector('[data-entry-step="props"]')?.click();
  }
  const corrections = new Map((entryReviewState.lastAnalysis?.corrections?.legs || []).map((leg) => [Number(leg.index), leg]));
  $("entry-props").innerHTML = state.entryProps.map((prop, index) => {
    const gameWinner = prop.stat === "Game Winner";
    const projection = prop.projection == null ? "Pending analysis" : gameWinner ? pct(Number(prop.projection) * 100) : Number(prop.projection).toFixed(1);
    const directionalEdge = String(prop.direction || "Over").toLowerCase() === "under"
      ? Number(prop.line) - Number(prop.projection)
      : Number(prop.projection) - Number(prop.line);
    const edge = prop.projection == null ? "Unavailable" : `${directionalEdge >= 0 ? "+" : ""}${directionalEdge.toFixed(1)}`;
    const correction = corrections.get(index);
    const differs = correction?.action === "flip";
    const directionWarning = !gameWinner && !entryDirectionAllowed(prop, prop.direction || "Over")
      ? `<small class="danger-text">Direction unavailable for this offer. Review before continuing.</small>` : "";
    const evidence = [
      escapeHtml(prop.platform || $("entry-platform")?.value || "Platform unavailable"),
      prop.game ? escapeHtml(plainMatchup(prop.game, prop.sport)) : "Matchup unavailable",
      prop.game_time ? `${escapeHtml(gameStartInputValue(prop.game_time).replace("T", " "))} local start` : "Start time unavailable",
      escapeHtml(prop.line_offer_type === "standard" ? "Standard line" : `${prop.line_offer_type || "Adjusted"} line`),
      confidenceLabel(prop.confidence),
      prop.provider_backed ? "Provider-backed" : prop.auto_projected ? "Auto-projected" : "Source unverified",
    ];
    const tracking = prop.end_to_end_confirmed ? "Final stat trackable"
      : prop.settlement_reason ? `Tracking needs review: ${prop.settlement_reason}`
      : prop.settlement_path_supported ? `Final-stat path: ${prop.settlement_provider || "supported"} · Exact offer not confirmed`
      : "Tracking needs review: no verified final-stat path recorded";
    return `
      <tr data-entry-leg="${index}">
        <td data-label="Player"><strong>${escapeHtml(prop.player)}</strong><small class="entry-leg-evidence">${evidence.join(" · ")}</small><small class="entry-leg-tracking ${prop.end_to_end_confirmed ? "is-ready" : ""}">${escapeHtml(tracking)}</small>${directionWarning}</td>
        <td data-label="Pick">${gameWinner ? `<span class="direction-badge direction-over">WIN</span>` : directionBadge(prop.direction || "Over")}${differs ? `<small class="model-disagreement">EdgeIQ: ${escapeHtml(correction.suggested_direction)}</small>` : ""}</td>
        <td data-label="Stat">${escapeHtml(prop.stat)}</td>
        <td data-label="Line">${gameWinner ? "Wins game" : prop.line}</td>
        <td data-label="Projection">${projection}</td>
        <td data-label="Edge">${edge}</td>
        <td data-label="Actions">${gameWinner ? "" : `<button type="button" class="secondary compact-button" data-evidence-entry="${index}">Evidence</button>`}<button class="secondary compact-button" data-edit-prop="${index}">Edit</button><button class="danger compact-button" data-remove-prop="${index}">Remove</button></td>
      </tr>
      <tr class="entry-leg-editor" data-entry-editor="${index}" hidden>
        <td colspan="7">
          <div class="entry-leg-edit-grid">
            <label>Player<input data-edit-field="player" value="${escapeHtml(prop.player)}"></label>
            <label>Team<input data-edit-field="team" value="${escapeHtml(prop.team || "")}"></label>
            <label>Stat<input data-edit-field="stat" value="${escapeHtml(prop.stat)}"></label>
            <label>Game<input data-edit-field="game" value="${escapeHtml(prop.game || "")}" placeholder="Away vs Home"></label>
            <label>Game Start<input data-edit-field="game_time" type="datetime-local" value="${gameStartInputValue(prop.game_time)}"></label>
            <label>Line<input data-edit-field="line" type="number" step="0.1" value="${Number(prop.line)}"></label>
            <label>Projection<input data-edit-field="projection" type="number" step="0.1" value="${prop.projection == null ? "" : Number(prop.projection)}"></label>
            <label>Pick<select data-edit-field="direction">${["Over", "Under"].map((direction) => `<option${prop.direction === direction ? " selected" : ""}${entryDirectionAllowed(prop, direction) ? "" : " disabled"}>${direction}</option>`).join("")}</select></label>
            <button class="secondary compact-button" data-save-prop="${index}">Apply</button>
            <button class="secondary compact-button" data-cancel-prop="${index}">Cancel</button>
          </div>
        </td>
      </tr>
    `;
  }).join("");
  document.querySelectorAll("[data-evidence-entry]").forEach((button) => {
    button.addEventListener("click", () => openPropEvidence(state.entryProps[Number(button.dataset.evidenceEntry)], { platform: $("entry-platform")?.value }));
  });
  document.querySelectorAll("[data-edit-prop]").forEach((button) => {
    button.addEventListener("click", () => {
      const editor = document.querySelector(`[data-entry-editor="${button.dataset.editProp}"]`);
      if (editor) editor.hidden = !editor.hidden;
    });
  });
  document.querySelectorAll("[data-save-prop]").forEach((button) => {
    button.addEventListener("click", () => {
      const index = Number(button.dataset.saveProp);
      const editor = document.querySelector(`[data-entry-editor="${index}"]`);
      const value = (field) => editor?.querySelector(`[data-edit-field="${field}"]`)?.value ?? "";
      if (!value("player").trim() || !value("stat").trim()
          || value("line").trim() === "" || !Number.isFinite(Number(value("line")))) {
        $("entry-status").textContent = "Enter a player, stat, and numeric line before applying this leg.";
        return;
      }
      if (!entryDirectionAllowed(state.entryProps[index], value("direction"))) {
        $("entry-status").textContent = "This direction is not available for the selected offer. Choose an allowed direction or reload the sportsbook offer.";
        return;
      }
      const previous = state.entryProps[index];
      const team = value("team").trim();
      const game = value("game").trim();
      const gameTimeEdited = value("game_time") !== gameStartInputValue(previous.game_time);
      const gameTime = value("game_time") === gameStartInputValue(previous.game_time)
        ? previous.game_time || ""
        : gameStartFromInput(value("game_time"));
      if (gameTime === null) {
        $("entry-status").textContent = "Enter a valid game start time, or leave it blank for EdgeIQ to match the schedule.";
        return;
      }
      const playerChanged = value("player").trim() !== previous.player;
      const statChanged = value("stat").trim() !== previous.stat;
      const lineChanged = Number(value("line")) !== Number(previous.line);
      const contextChanged = team !== (previous.team || "")
        || game !== (previous.game || "")
        || gameTime !== (previous.game_time || "");
      const marketChanged = playerChanged || statChanged || lineChanged || contextChanged;
      const directionChanged = value("direction") !== previous.direction;
      const editedProjection = value("projection") === "" ? null : Number(value("projection"));
      const projectionChanged = editedProjection !== previous.projection;
      const candidate = {
        ...previous,
        player: value("player").trim(),
        stat: value("stat").trim(),
        line: Number(value("line")),
        game_time: playerChanged && !gameTimeEdited ? "" : gameTime,
      };
      if (state.entryProps.some((prop, propIndex) => propIndex !== index && sameEntryMarket(prop, candidate))) {
        $("entry-status").textContent = "This edit repeats a player, stat, and line already on the entry.";
        return;
      }
      invalidateEntryReview();
      state.recommendationOrigin = false;
      state.entryProps[index] = {
        ...candidate,
        team: playerChanged && team === (previous.team || "") ? "" : team,
        game: playerChanged && game === (previous.game || "") ? "" : game,
        projection: (playerChanged || statChanged) && !projectionChanged ? null : editedProjection,
        direction: value("direction"),
        confidence: null,
        ...((marketChanged || directionChanged || projectionChanged) ? {
          projection_source: editedProjection !== null && projectionChanged
            ? "user" : playerChanged || statChanged ? "" : previous.projection_source || "",
          auto_projected: editedProjection !== null && !projectionChanged && !playerChanged && !statChanged
            ? previous.auto_projected : false,
          model_version: "",
          data_quality: null,
        } : {}),
        ...(marketChanged ? {
          provider_offer_id: "",
          offer_snapshot_id: "",
          provider_event_id: playerChanged || contextChanged ? "" : previous.provider_event_id || "",
          end_to_end_confirmed: false,
        } : {}),
        ...((marketChanged || directionChanged || projectionChanged) ? {
          recommendation_snapshot_id: "",
          leg_recommendation_snapshot_id: "",
          forecast_snapshot: {},
          feature_as_of: "",
          forecast_paid_eligible: false,
        } : {}),
        ...(playerChanged ? {
          player_identity_id: null,
          provider_player_id: "",
          provider_event_id: "",
        } : {}),
        ...((playerChanged || statChanged || lineChanged) ? {
          baseline_line: null,
          standard_line: null,
          line_offer_type: "standard",
          adjusted_line: false,
          is_discounted_line: false,
          is_premium_line: false,
          line_discount: 0,
        } : {}),
      };
      renderEntryProps();
      $("entry-status").textContent = playerChanged
        ? "Player changed. Old team, game, and provider offer were cleared. Confirm the new matchup, then analyze again."
        : marketChanged
          ? "Market changed. The previous offer verification was cleared. Analyze again before saving."
          : "Leg updated. Analyze the entry again before saving.";
    });
  });
  document.querySelectorAll("[data-cancel-prop]").forEach((button) => {
    button.addEventListener("click", () => {
      const editor = document.querySelector(`[data-entry-editor="${button.dataset.cancelProp}"]`);
      if (editor) editor.hidden = true;
    });
  });
  document.querySelectorAll("[data-remove-prop]").forEach((button) => {
    button.addEventListener("click", () => {
      invalidateEntryReview();
      state.recommendationOrigin = false;
      state.entryProps.splice(Number(button.dataset.removeProp), 1);
      renderEntryProps();
    });
  });
  if ($("entry-card-summary")) {
    const legs = state.entryProps.length;
    const platform = entrySourcePlatforms()[0] || $("entry-platform")?.value || "Sportsbook";
    const score = Number(entryReviewState.lastAnalysis?.recommendation?.score ?? entryReviewState.lastAnalysis?.score ?? 0);
    const risk = entryReviewState.lastAnalysis?.risk?.level || "";
    $("entry-card-summary").innerHTML = `
      <strong>${legs} ${legs === 1 ? "leg" : "legs"} · ${escapeHtml(platform)}</strong>
      <span>${legs < 2
        ? "Add at least two props to begin."
        : entryReviewState.lastAnalysis
          ? `${score.toFixed(0)}/100 model score${risk ? ` · ${escapeHtml(risk)} risk` : ""}`
          : "Ready for analysis."}</span>
    `;
  }
  if (typeof renderEntryReviewOverview === "function") renderEntryReviewOverview();
  syncMobileSlip();
}

function propFromForm() {
  const projectionValue = $("prop-projection").value;
  const selectedPlayer = entryState.selectedPlayerRecord;
  const selectedPlatform = $("entry-platform").value;
  const providerAlias = (selectedPlayer?.provider_aliases || []).find((row) => (
    String(row.provider || "").replaceAll(" ", "").toLowerCase() === selectedPlatform.replaceAll(" ", "").toLowerCase()
  ));
  const directProviderMatches = String(selectedPlayer?.provider || "").replaceAll(" ", "").toLowerCase() === selectedPlatform.replaceAll(" ", "").toLowerCase();
  return {
    player: $("prop-player").value.trim(),
    player_identity_id: entryState.selectedPlayerIdentityId,
    player_provider: selectedPlatform,
    provider_player_id: providerAlias?.provider_player_id || (directProviderMatches ? selectedPlayer.provider_player_id : ""),
    team: $("prop-team").value.trim(),
    sport: $("prop-sport").value,
    stat: $("prop-stat").value,
    line: Number($("prop-line").value),
    projection: projectionValue === "" ? null : Number(projectionValue),
    direction: $("prop-direction").value,
    platform: $("entry-platform").value,
    game: $("prop-game").value.trim(),
    game_time: gameStartFromInput($("prop-game-time").value),
    season_type: "",
    trending_count: 0,
  };
}

let entryPlayerLookupTimer = null;
let entryPostedOffers = [];

function resetEntryPostedOffers() {
  entryPostedOffers = [];
  if ($("entry-posted-offers")) {
    $("entry-posted-offers").innerHTML = "";
    $("entry-posted-offers").hidden = true;
  }
  if ($("entry-use-offer")) $("entry-use-offer").hidden = true;
  if ($("entry-offer-status")) $("entry-offer-status").textContent = "Uses the current provider snapshot. Custom lines remain available below.";
}

async function loadEntryPostedOffers() {
  const sport = $("prop-sport").value;
  const platform = $("entry-platform").value;
  const player = $("prop-player").value.trim();
  if (!sport || !player) {
    $("entry-offer-status").textContent = "Select a sport and player to find posted offers.";
    return;
  }
  resetEntryPostedOffers();
  $("entry-offer-status").textContent = `Checking cached ${platform} offers for ${player}...`;
  const data = await api(`/api/entries/builder-offers?sport=${encodeURIComponent(sport)}&platform=${encodeURIComponent(platform)}&player=${encodeURIComponent(player)}`, { timeoutMs: 15000 });
  if (sport !== $("prop-sport").value || platform !== $("entry-platform").value || player !== $("prop-player").value.trim()) return;
  entryPostedOffers = data.offers || [];
  if (!entryPostedOffers.length) {
    $("entry-offer-status").textContent = "No matching current offer was found. Enter a custom line and review tracking after analysis.";
    return;
  }
  $("entry-posted-offers").innerHTML = entryPostedOffers.map((offer, index) => {
    const sides = offer.allowed_directions?.join(" / ") || offer.direction || "Over";
    const check = offer.parlayapi_check === "matched" ? " · ParlayAPI checked" : "";
    return `<option value="${index}">${escapeHtml(`${offer.game} · ${offer.stat} ${offer.line} · ${sides} · ${offer.line_offer_type || "standard"}${check}`)}</option>`;
  }).join("");
  $("entry-posted-offers").hidden = false;
  $("entry-use-offer").hidden = false;
  $("entry-offer-status").textContent = `${entryPostedOffers.length} posted offer${entryPostedOffers.length === 1 ? "" : "s"} found. Analysis still must confirm tracking; check the line in ${platform}.`;
}

function entryPlayerProviderLabel(player) {
  const labels = {
    prizepicks: "PrizePicks",
    underdog: "Underdog",
    draftkingspick6: "DraftKings Pick6",
    sleeper: "Sleeper",
    espn: "ESPN stats",
  };
  const providers = [...new Set((player.provider_aliases || [])
    .map((alias) => labels[String(alias.provider || "").toLowerCase()] || "")
    .filter(Boolean))];
  return providers.length ? providers.join(", ") : "saved history";
}

async function loadEntryPlayerDirectory(query = "") {
  const sport = $("prop-sport")?.value || "";
  const playerInput = $("prop-player");
  const status = $("entry-player-lookup-status");
  const requestId = entryState.invalidatePlayerLookup();
  if (!sport) {
    entryState.playerDirectory = [];
    entryState.clearPlayerSelection();
    playerInput.disabled = true;
    playerInput.placeholder = "Select a sport first";
    $("entry-player-options").innerHTML = "";
    status.textContent = "Choose a sport to load saved players.";
    return;
  }
  playerInput.disabled = false;
  playerInput.placeholder = `Search ${sport} players`;
  status.textContent = `Loading saved ${sport} players...`;
  const requestedSport = sport;
  let data;
  try {
    data = await api(`/api/players/directory?sport=${encodeURIComponent(sport)}&query=${encodeURIComponent(query)}&limit=150`);
  } catch (error) {
    if (requestId !== entryState.directoryRequestId) return;
    throw error;
  }
  if ($("prop-sport").value !== requestedSport || !entryState.acceptPlayerLookup(requestId, data.players)) return;
  $("entry-player-options").innerHTML = entryState.playerDirectory.map((player) => (
    `<option value="${escapeHtml(player.name)}">${escapeHtml(`${player.team || (player.last_verified_team ? `Last verified ${player.last_verified_team} (${player.last_verified_team_date})` : player.sport)} · ${entryPlayerProviderLabel(player)}`)}</option>`
  )).join("");
  status.textContent = data.count
    ? `${data.count} saved ${sport} ${data.count === 1 ? "player" : "players"} available.`
    : `No saved ${sport} players match yet. You can still enter a name manually.`;
  applyEntryPlayerSelection();
}

function applyEntryPlayerSelection() {
  const playerName = $("prop-player")?.value.trim().toLowerCase() || "";
  const match = entryState.playerDirectory.find((player) => String(player.name).trim().toLowerCase() === playerName);
  entryState.selectedPlayerIdentityId = match?.id || null;
  entryState.selectedPlayerRecord = match || null;
  if (match?.team && !$("prop-team").value.trim()) $("prop-team").value = match.team;
  if (match && $("entry-player-lookup-status")) {
    $("entry-player-lookup-status").textContent = `${match.name} · ${entryPlayerProviderLabel(match)}.`;
  }
}

function entryPayload() {
  const entryMode = $("entry-mode")?.value || "real";
  const providerBalanceText = String($("entry-provider-balance")?.value ?? "").trim();
  const sourcePlatforms = syncEntryPlatformFromProps();
  const platform = sourcePlatforms.length === 1 ? sourcePlatforms[0] : $("entry-platform").value;
  syncEntryPayoutTiers();
  return {
    platform,
    wager: entryMode === "paper" ? 0 : Number($("entry-wager").value || 0),
    provider_available_balance: providerBalanceText === "" ? null : Number(providerBalanceText),
    multiplier: Number($("entry-multiplier").value || 1),
    payout_type: $("entry-payout-type")?.value || "standard",
    payout_schedule: readEntryPayoutSchedule(),
    payout_promotion: $("entry-payout-promotion")?.value || "unknown",
    entry_mode: entryMode,
    tracking_override: false,
    recommended_by_app: Boolean(state.recommendationOrigin),
    recommendation_snapshot_id: state.recommendationSnapshotId || state.entryProps.find((prop) => prop.recommendation_snapshot_id)?.recommendation_snapshot_id || "",
    props: state.entryProps.map((prop) => ({ ...prop, platform: prop.platform || platform })),
  };
}

function entryAnalysisValidationMessage(payload) {
  const props = payload?.props || [];
  const sourcePlatforms = entrySourcePlatforms(props);
  if (sourcePlatforms.length > 1) {
    return `This entry mixes ${sourcePlatforms.join(" and ")}. Build one entry per sportsbook.`;
  }
  const maxLegs = providerMaximumLegs(payload?.platform || "");
  if (props.length > maxLegs) {
    return `${payload.platform} entries support at most ${maxLegs} legs.`;
  }
  const payoutError = entryPayoutValidationMessage();
  if (payoutError) return payoutError;
  for (const [index, prop] of props.entries()) {
    const leg = `Leg ${index + 1}`;
    if (props.slice(0, index).some((earlier) => sameEntryMarket(earlier, prop))) {
      return `${leg} repeats a player, stat, and line already on this entry. Remove or edit the duplicate leg.`;
    }
    if (!String(prop.player || "").trim()) return `${leg} needs a player name.`;
    if (!String(prop.sport || "").trim()) return `${leg} needs a sport.`;
    if (!String(prop.stat || "").trim()) return `${leg} needs a stat.`;
    if (prop.line == null || prop.line === "" || !Number.isFinite(Number(prop.line))) {
      return `${leg} needs a valid numeric line.`;
    }
    if (prop.projection != null && prop.projection !== "" && !Number.isFinite(Number(prop.projection))) {
      return `${leg} has an invalid projection. Clear it or enter a number.`;
    }
    if (!["Over", "Under"].includes(String(prop.direction || ""))) {
      return `${leg} needs an Over or Under pick.`;
    }
  }
  return "";
}

function clearEntryPayoutQuote() {
  $("entry-payout-tiers")?.querySelectorAll("input").forEach((input) => { input.value = ""; });
  if ($("entry-payout-blanks")) $("entry-payout-blanks").checked = false;
  if ($("entry-payout-promotion")) $("entry-payout-promotion").value = "unknown";
}

function syncEntryPayoutTiers() {
  const target = $("entry-payout-tiers");
  if (!target) return;
  const flex = $("entry-payout-type")?.value === "flex";
  const count = state.entryProps.length;
  const identity = JSON.stringify([
    $("entry-platform")?.value, flex,
    state.entryProps.map(({sport, player, stat, line, direction}) =>
      [sport, player, stat, Number(line), direction]),
  ]);
  if (target.dataset.card === identity) return;
  clearEntryPayoutQuote();
  target.dataset.card = identity;
  const wins = count < 2 ? [] : flex ? Array.from({length: count + 1}, (_, i) => count - i) : [count];
  target.innerHTML = wins.map((hits) => `<label class="field-label">${hits} correct (×)
    <input type="number" min="0" step="any" inputmode="decimal" data-payout-wins="${hits}">
  </label>`).join("");
  $("entry-payout-blanks-label").hidden = !flex || !wins.length;
}

function readEntryPayoutSchedule() {
  const zeroBlanks = $("entry-payout-blanks")?.checked && $("entry-payout-type")?.value === "flex";
  return Object.fromEntries(Array.from($("entry-payout-tiers")?.querySelectorAll("input") || [])
    .filter((input) => (input.value !== "" || zeroBlanks) && input.validity.valid)
    .map((input) => [input.dataset.payoutWins, input.value === "" ? 0 : input.valueAsNumber]));
}

function entryPayoutValidationMessage() {
  const fields = Array.from($("entry-payout-tiers")?.querySelectorAll("input") || []);
  if (fields.some((input) => !input.validity.valid)) return "Enter valid, nonnegative payout multipliers.";
  if (!fields.some((input) => input.value !== "")) return "";
  if (!(fields[0].valueAsNumber > 1)) return "Enter the displayed all-correct payout multiplier above 1.";
  if (fields.some((input) => input.value === "") && !$("entry-payout-blanks")?.checked) {
    return "Enter the remaining payout tiers or confirm that blank tiers pay nothing.";
  }
  return "";
}

function analysisBulletList(values, className = "", limit = Infinity) {
  const items = (Array.isArray(values) ? values : [values])
    .flatMap((value) => String(value || "").trim().split(/(?<=[.!?])\s+(?=[A-Z0-9])/))
    .map((value) => value.trim())
    .filter(Boolean);
  if (!items.length) return "";
  return `<p class="${className.replace("analysis-bullet-list", "")}">${escapeHtml(items.slice(0, limit).join(" "))}</p>`;
}

function renderAnalysis(data) {
  const rec = data.recommendation;
  const risk = data.risk;
  const components = rec.components || {};
  const warnings = data.warnings || [];
  const espn = data.espn_context || {};
  const fusion = data.source_fusion || {};
  const platformValue = data.platform_value || {};
  const guardrails = data.risk_guardrails || [];
  const checklist = data.confirmation_checklist || [];
  const evidence = data.evidence_validation || {};
  const release = data.release_verdict || {};
  const corrections = data.corrections || {};
  const allHit = data.model_payout_analysis?.all_hit_probability;
  const payoutComparison = window.EdgeIQEntrySummary?.payoutComparison(data);
  const cardPayout = payoutComparison?.payout;
  const history = data.historical_payout;
  const historyMarkup = history ? `<div class="entry-analysis-section">
    <h3>Historical PrizePicks payouts</h3>
    ${history.status === "estimated"
      ? `<p>${Object.entries(history.payouts_by_wins || {}).map(([wins, tier]) =>
        `For ${Number(wins)} correct picks, the payout ranged from ${Number(tier.min)}× to ${Number(tier.max)}× across ${Number(tier.samples)} saved quotes.`).join(" ")}</p>`
      : `<p>Not enough comparable quotes (${Number(history.sample_count)} found; ${Number(history.minimum_samples)} needed per payout tier).</p>`}
    <p class="subtle">Historical, user-reported payouts only. Check the current PrizePicks payout.</p>
  </div>` : "";
  const hitLabel = Number.isFinite(allHit) ? `${allHit.toFixed(1)}%` : "Unavailable";
  const evidenceLabel = evidence.verified_offer ? "Verified offers"
    : evidence.legs?.length ? "Review needed" : "Unavailable";
  const lead = release.summary || rec.reason || "EdgeIQ reviewed the entry against its current evidence.";
  const analyzedProp = data.entry?.props?.[0] || {};
  const kelly = data.kelly_preview;
  const stake = data.stake_guidance;
  window.EdgeIQBeta?.setAnalysisContext({
    prediction_record_id: analyzedProp.prediction_record_id || null,
    entry_id: data.entry?.id || null,
    entry_prop_id: analyzedProp.id || analyzedProp.entry_prop_id || null,
    player: analyzedProp.player || "Entry analysis",
    stat: analyzedProp.stat || "",
    sport: analyzedProp.sport || "",
    platform: analyzedProp.platform || data.entry?.platform || "",
    line: analyzedProp.line ?? null,
  });
  const renderCorrection = (leg) => {
    const action = String(leg.action || "keep");
    const actionLabel = action === "flip" ? `Use ${leg.suggested_direction}` : action === "remove" ? "Remove" : "Keep";
    return `
      <div class="entry-correction correction-${escapeHtml(action)}">
        <div class="entry-correction-copy">
          <div class="suggestion-top">
            <strong>${escapeHtml(leg.player)} · ${escapeHtml(leg.stat)} ${Number(leg.line).toFixed(1)}</strong>
            <span class="status-pill status-${action === "keep" ? "positive" : action === "flip" ? "warning" : "danger"}">${escapeHtml(actionLabel)}</span>
          </div>
          ${analysisBulletList([
            leg.message || "",
            leg.reason || "",
            leg.confidence == null ? "" : `The model estimates a ${Number(leg.confidence).toFixed(1)}% chance that this pick hits.`,
          ], "analysis-bullet-list compact-analysis-bullets")}
        </div>
        ${action === "flip" || action === "remove"
          ? `<button class="secondary compact-action" data-correction-action="${escapeHtml(action)}" data-correction-index="${Number(leg.index)}">${escapeHtml(actionLabel)}</button>`
          : ""}
      </div>`;
  };
  const kellyMarkup = kelly && stake ? `<section class="entry-analysis-section"><h3>Suggested stake</h3>
    <p><strong>${money(stake.stake)}</strong> · ${escapeHtml(stake.message)}</p>
    ${stake.message !== kelly.message ? `<p><strong>Quarter Kelly:</strong> ${kelly.stake > 0 ? money(kelly.stake) + " · " : ""}${escapeHtml(kelly.message)}</p>` : ""}
    <p class="subtle">Available ${money(kelly.available_bankroll)} · Reserved ${money(kelly.reserved_bankroll)} · Remaining open exposure allowance ${money(kelly.remaining_open_exposure)}</p>
    ${kelly.provider_available_balance != null ? `<p class="subtle">Entered sportsbook balance: ${money(kelly.provider_available_balance)}</p>` : ""}
    ${kelly.remaining_daily_stake != null ? `<p class="subtle">Remaining daily stake allowance: ${money(kelly.remaining_daily_stake)}</p>` : ""}
    ${kelly.daily_realized_loss != null ? `<p class="subtle">Today's net settled losses: ${money(kelly.daily_realized_loss)} · Daily loss limit: ${money(kelly.daily_loss_limit)}</p>` : ""}
    ${kelly.remaining_player_stake != null ? `<p class="subtle">Tightest remaining player limit: ${money(kelly.remaining_player_stake)}</p>` : ""}
    ${kelly.remaining_game_stake != null ? `<p class="subtle">Tightest remaining matchup limit: ${money(kelly.remaining_game_stake)}</p>` : ""}
  </section>` : "";
  const correctionLegs = corrections.legs || [];
  const correctionRows = correctionLegs.filter((leg) => ["flip", "remove"].includes(leg.action)).map(renderCorrection).join("");
  const unchangedRows = correctionLegs.filter((leg) => !["flip", "remove"].includes(leg.action)).map(renderCorrection).join("");
  const espnRows = (data.entry.props || [])
    .filter((prop) => prop.espn && prop.espn.sample_size)
    .map((prop) => `
      <div class="suggestion compact-suggestion">
        <strong>${propPickText(prop)}</strong>
        <p>${prop.espn.hit_rate == null ? "The hit rate is unavailable." : `This pick hit in ${Number(prop.espn.hit_rate).toFixed(1)}% of the ${Number(prop.espn.sample_size)} games ESPN recorded.`} ${prop.espn.recent_average == null ? "" : `The player recently averaged ${escapeHtml(prop.espn.recent_average)} for this stat.`}</p>
        <p class="subtle">EdgeIQ checked the projection against ESPN history. ${Number(prop.espn.confidence_adjustment) ? `That ${prop.espn.confidence_adjustment > 0 ? "raised" : "lowered"} confidence by ${Math.abs(Number(prop.espn.confidence_adjustment)).toFixed(1)} percentage points.` : ""}</p>
        ${confidenceMovementText(prop) ? `<p class="confidence-move-note">${escapeHtml(confidenceMovementText(prop))}</p>` : ""}
      </div>
    `).join("");
  const signalRows = (data.entry.props || [])
    .flatMap((prop) => (prop.source_signals || []).map((signal) => ({ prop, signal })))
    .map(({ prop, signal }) => `
      <div class="suggestion compact-suggestion">
        <strong>${signal.source} · ${prop.player}</strong>
        <p>${signal.message}</p>
        <p class="subtle">Projection ${signal.projection_delta >= 0 ? "+" : ""}${Number(signal.projection_delta || 0).toFixed(2)} · Confidence ${signal.confidence_delta >= 0 ? "+" : ""}${Number(signal.confidence_delta || 0).toFixed(1)}</p>
        ${Number(signal.confidence_delta || 0) ? `<p class="confidence-move-note">Evidence from ${escapeHtml(signal.source)} ${signal.confidence_delta > 0 ? "raised" : "lowered"} confidence by ${Math.abs(Number(signal.confidence_delta || 0)).toFixed(1)} percentage points.</p>` : ""}
      </div>
    `).join("");
  const matchupRows = (data.entry.props || [])
    .filter((prop) => prop.forecast_snapshot?.features?.matchup_projection_shadow)
    .map((prop) => researchMatchupProjection(prop.forecast_snapshot, { prop }))
    .filter(Boolean);
  const qualityRows = (data.entry.props || []).map((prop) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${prop.player}</strong>
        <span class="subtle">${prop.data_quality?.label || "unscored"} · ${Number(prop.data_quality?.score || 0).toFixed(0)}/100</span>
      </div>
      ${dataStrengthBadges([prop])}
      <p>${(prop.data_quality?.flags || []).join(" · ") || "No major data-quality warnings."}</p>
    </div>
  `).join("");
  const platformValueRows = (platformValue.legs || []).map((leg) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${escapeHtml(leg.player)} · ${escapeHtml(leg.stat)}</strong>
        <span class="subtle">${escapeHtml(leg.best_platform || "-")} ${leg.best_line ?? "-"}</span>
      </div>
      <p>${escapeHtml(leg.direction || "Over")} · selected ${escapeHtml(platformValue.selected_platform || "-")} ${leg.selected_line ?? "-"} · value ${Number(leg.best_value || 0) >= 0 ? "+" : ""}${Number(leg.best_value || 0).toFixed(2)}</p>
      ${leg.market_consensus?.available
        ? `<p class="subtle">After removing the sportsbooks’ margin, the estimated chance is ${Number(leg.market_consensus.market_probability || 0).toFixed(1)}%. This uses the same line at ${Number(leg.market_consensus.book_count || 0)} sportsbooks.</p>`
        : `<p class="subtle">${escapeHtml(leg.market_consensus?.reason || "Exact-line market consensus unavailable.")}</p>`}
    </div>
  `).join("");
  const platformEconomicsRows = (platformValue.platforms || []).map((row) => {
    const economics = row.payout_analysis || {};
    const payoutEvidence = row.payout_evidence || {};
    return `<div class="suggestion compact-suggestion">
      <div class="suggestion-top"><strong>${escapeHtml(row.platform || "Platform")}</strong><span class="status-pill ${payoutEvidence.verified ? "status-connected" : "status-warning"}">${payoutEvidence.verified ? "Payout verified" : "Payout confirmation needed"}</span></div>
      <p>${payoutEvidence.verified
        ? `Expected value ${Number(economics.expected_value || 0) >= 0 ? "+" : ""}${Number(economics.expected_value || 0).toFixed(1)}% · profit chance ${Number(economics.profit_probability || 0).toFixed(1)}% · break-even ${Number(economics.break_even_probability || 0).toFixed(1)}%`
        : "Enter the exact payout shown in the provider app before using expected value to make a paid decision."}</p>
      <p class="subtle">${escapeHtml(payoutEvidence.note || economics.message || "Confirm the complete card payout.")}</p>
    </div>`;
  }).join("");
  $("entry-analysis").classList.remove("muted-card");
  $("entry-analysis").innerHTML = `
    <div class="entry-analysis-summary">
      <div>
        <p class="eyebrow">EdgeIQ decision</p>
        <h2>${escapeHtml(release.verdict || rec.action || "Review")}</h2>
        ${analysisBulletList(
          lead,
          "analysis-bullet-list entry-analysis-lead",
          3,
        )}
      </div>
      <div class="entry-analysis-risk">
        <strong>${escapeHtml(risk.level || "Unknown")}</strong>
        <span>risk level</span>
      </div>
    </div>
    ${kellyMarkup}
    <div class="entry-analysis-metrics">
      <span><small>EdgeIQ Score</small><strong>${Number.isFinite(rec.score) ? rec.score.toFixed(0) : "Unavailable"}</strong></span>
      <span><small>Estimated chance all legs hit</small><strong>${hitLabel}</strong></span>
      <span><small>Break-even payout</small><strong>${escapeHtml(payoutComparison?.breakEven || "Unavailable")}</strong></span>
      <span><small>Average leg confidence</small><strong>${risk.average_confidence == null ? "Unavailable" : pct(risk.average_confidence)}</strong></span>
      <span><small>Offer evidence</small><strong>${evidenceLabel}</strong></span>
    </div>
    <p class="subtle">${escapeHtml(payoutComparison?.breakEvenNote || "")} The EdgeIQ Score is not a probability.</p>
    ${evidence.legs?.length ? `<details class="entry-analysis-details">
      <summary><span>Offer evidence</span><small>${evidence.verified_offer ? "Provider terms verified" : "Review provider terms"}</small></summary>
      <div class="entry-analysis-detail-body">
        <p class="subtle">A saved offer snapshot records the observed line. It does not guarantee the sportsbook still offers it or that the complete card payout is available.</p>
        ${evidence.legs.map((leg) => `<p>Leg ${Number(leg.index)}: ${escapeHtml(leg.offer_freshness || "UNKNOWN")}${leg.verified_offer ? " · Verified source" : " · Confirm at sportsbook"}${leg.recommendation_verified ? " · Recommendation linked" : ""}</p>`).join("")}
        ${analysisBulletList([...(evidence.invalidations || []), ...(evidence.warnings || [])])}
      </div>
    </details>` : ""}
    ${data.entry.props.some(prop => prop.forecast_snapshot?.line_feedback) ? `<details class="entry-analysis-details">
      <summary>Confidence changes from past results</summary>
      ${confidenceMoveNotes(data.entry.props)}
    </details>` : ""}
    <details class="entry-analysis-details">
      <summary>Complete-card outlook</summary>
      ${analysisBulletList(lead)}
      ${window.EdgeIQEntrySummary?.render(data, escapeHtml) || '<p class="subtle">Complete-card estimates are unavailable.</p>'}
    </details>
    ${warnings.length ? `<details class="entry-analysis-details entry-analysis-alert"><summary>Before you continue · ${warnings.length} ${warnings.length === 1 ? "warning" : "warnings"}</summary>${analysisBulletList(warnings)}</details>` : ""}
    <section class="entry-analysis-section correction-plan">
      <div class="suggestion-top">
        <h3>${Number(corrections.change_count || 0) ? "Recommended changes" : "Leg review"}</h3>
        <span class="status-pill ${Number(corrections.change_count || 0) ? "status-warning" : "status-positive"}">${Number(corrections.change_count || 0)} changes</span>
      </div>
      ${analysisBulletList(corrections.summary || "EdgeIQ reviewed every leg against the current model.")}
      ${correctionRows ? `<div class="correction-list">${correctionRows}</div>` : ""}
      ${unchangedRows ? `<details class="entry-analysis-details"><summary>Legs without suggested changes</summary><div class="correction-list">${unchangedRows}</div></details>` : ""}
    </section>
    <details class="entry-analysis-details">
      <summary><span>Matchup projections</span><small>Research only</small></summary>
      <div class="entry-analysis-detail-body">
        ${matchupRows.join("") || '<p class="subtle">No model matchup comparison is available for these legs.</p>'}
      </div>
    </details>
    <details class="entry-analysis-details">
      <summary><span>Payout and sportsbook value</span><small>${escapeHtml(payoutComparison?.payoutLabel || "Unverified payout")}</small></summary>
      ${historyMarkup}
      <div class="entry-analysis-detail-body">
        <div class="suggestion-top">
          <h3>Current card payout</h3>
          <span class="status-pill ${cardPayout ? "status-connected" : "status-warning"}">${escapeHtml(payoutComparison?.payoutLabel || "Unverified payout")}</span>
        </div>
        ${cardPayout ? "" : '<p class="subtle">Enter the exact card payout under Displayed card payout, then reanalyze to see an estimated return.</p>'}
        <div class="metric-strip">
          <span><strong>${Number.isFinite(cardPayout?.expected_value) ? `${cardPayout.expected_value >= 0 ? "+" : ""}${pct(cardPayout.expected_value)}` : "Not verified"}</strong><small>Estimated card EV</small></span>
          <span><strong>${Number.isFinite(cardPayout?.expected_return) ? `${cardPayout.expected_return.toFixed(2)}×` : "Unavailable"}</strong><small>Expected return</small></span>
          <span><strong>${Number.isFinite(cardPayout?.profit_probability) ? pct(cardPayout.profit_probability) : "Unavailable"}</strong><small>Chance of profit</small></span>
        </div>
        <p class="subtle">${escapeHtml(cardPayout?.message || "Confirm the final displayed payout before placing.")}</p>
        <h3>Line comparison</h3>
        <p class="subtle">Line advantage measures the difference between thresholds, not expected profit.</p>
        <p>${escapeHtml(platformValue.recommendation || "No cross-platform value comparison was available.")}</p>
        ${platformValue.recommended_platform ? `<p class="subtle">Best match: ${escapeHtml(platformValue.recommended_platform)} · line advantage ${Number(platformValue.value_delta || 0) >= 0 ? "+" : ""}${Number(platformValue.value_delta || 0).toFixed(2)}</p>` : ""}
        ${platformEconomicsRows}
        ${platformValueRows || `<p class="subtle">No matching PrizePicks or Underdog legs were found.</p>`}
      </div>
    </details>
    <details class="entry-analysis-details">
      <summary><span>Safety checks</span><small>${guardrails.length} safeguards · ${checklist.length} final checks</small></summary>
      <div class="entry-analysis-detail-body">
        ${guardrails.map((guard) => `<p class="${guard.severity === "danger" ? "danger-text" : guard.severity === "warning" ? "warning" : "subtle"}">${escapeHtml(guard.message || "")}</p>`).join("") || '<p class="subtle">No additional placement warnings.</p>'}
        <div class="checklist-grid">
          ${checklist.map((item) => `
            <div class="checklist-item status-${String(item.status || "").replaceAll(" ", "-")}">
              <strong>${escapeHtml(item.label || "Check")}</strong>
              <span>${escapeHtml(item.status || "Review")}</span>
              <p>${escapeHtml(item.detail || "")}</p>
            </div>
          `).join("")}
        </div>
      </div>
    </details>
    <details class="entry-analysis-details">
      <summary><span>Model evidence</span><small>Data quality, player history, and supporting sources</small></summary>
      <div class="entry-analysis-detail-body">
        <p class="subtle">Model score uses leg confidence, projection cushion, and source support. These are estimates, not guarantees.</p>
        <p class="subtle">Confidence ${pct(components.average_confidence)} · projection cushion ${Number(components.average_edge || 0).toFixed(2)} · source strength ${Number(components.average_source_score || 0).toFixed(1)}</p>
        <h3>Data quality</h3>
        ${qualityRows}
        <h3>Recent player history</h3>
        <p>${espn.props_with_history || 0} legs have verified game history${espn.average_hit_rate ? ` · ${Number(espn.average_hit_rate).toFixed(1)}% average hit rate` : ""}</p>
        ${espnRows || `<p class="subtle">No matching final-stat history yet. Settled entries will strengthen this section.</p>`}
        <h3>Other supporting sources</h3>
        <p>${fusion.signal_count || 0} additional signals${fusion.sources && fusion.sources.length ? ` from ${fusion.sources.map((source) => escapeHtml(source)).join(", ")}` : ""}</p>
        ${signalRows || `<p class="subtle">No additional source signals were available for this entry.</p>`}
      </div>
    </details>
  `;
  document.querySelectorAll("[data-correction-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const index = Number(button.dataset.correctionIndex);
      const action = button.dataset.correctionAction;
      const correction = (corrections.legs || []).find((leg) => Number(leg.index) === index);
      if (!correction || !state.entryProps[index]) return;
      if (action === "flip") {
        if (!entryDirectionAllowed(state.entryProps[index], correction.suggested_direction)) {
          $("entry-status").textContent = "This suggestion is not available for the selected sportsbook offer. Choose a different offer before changing direction.";
          return;
        }
        state.entryProps[index] = {
          ...state.entryProps[index],
          direction: correction.suggested_direction,
          provider_offer_id: "",
          offer_snapshot_id: "",
          recommendation_snapshot_id: "",
          leg_recommendation_snapshot_id: "",
          confidence: null,
          forecast_snapshot: {},
          feature_as_of: "",
          end_to_end_confirmed: false,
          forecast_paid_eligible: false,
        };
        $("entry-status").textContent = `${correction.player} changed to ${correction.suggested_direction}. Analyze again to refresh the verdict.`;
      } else if (action === "remove") {
        state.entryProps.splice(index, 1);
        $("entry-status").textContent = `${correction.player} removed. Analyze again to refresh the verdict.`;
      }
      invalidateEntryReview();
      state.recommendationOrigin = false;
      renderEntryProps();
      $("entry-analysis").classList.add("muted-card");
      $("entry-analysis").innerHTML = "Analyze the revised entry to see its updated score, payout economics, and release checks.";
    });
  });
}

async function analyzeEntry() {
  if (state.entryProps.length < 2) {
    $("entry-status").textContent = "Add at least two props.";
    return;
  }
  const sourcePlatforms = entrySourcePlatforms();
  if (sourcePlatforms.length > 1) {
    $("entry-status").textContent = `This entry mixes ${sourcePlatforms.join(" and ")}. Build one entry per sportsbook.`;
    return;
  }
  const payload = entryPayload();
  const validationMessage = entryAnalysisValidationMessage(payload);
  if (validationMessage) {
    $("entry-status").textContent = validationMessage;
    playCircuitSound("warning");
    return;
  }
  const requestId = entryReviewState.invalidate();
  clearPreparedHandoff();
  const requestedEntry = JSON.stringify(payload);
  const isCurrent = () => entryReviewState.analysisRequestId === requestId
    && JSON.stringify(entryPayload()) === requestedEntry;
  ["ai-review-entry", "prepare-handoff", "place-entry"].forEach((id) => {
    if ($(id)) $(id).disabled = true;
  });
  renderEntryProps();
  $("entry-analysis").textContent = "Analyzing this entry. Previous review cleared.";
  $("entry-status").textContent = "Checking projections, player history, and calibration...";
  let data;
  try {
    data = await api("/api/entries/analyze", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 60000,
    });
  } catch (error) {
    if (!isCurrent()) return;
    $("entry-status").textContent = `Analysis could not finish: ${humanizeErrorText(error.message)} Your entry is still in the builder.`;
    $("entry-analysis").textContent = "Analysis did not finish. Review the status and try again.";
    return;
  }
  if (!isCurrent()) return;
  const checks = await reviewEntryIdentity(payload.platform, payload.props, true);
  if (!isCurrent()) return;
  const conflictIndex = checks.findIndex(check => check.conflict);
  entryReviewState.identityConflict = conflictIndex < 0 ? "" :
    `${payload.props[conflictIndex].player}: ${checks[conflictIndex].message} Edit this prop and analyze again before saving.`;
  renderEntryPropsFromAnalyzed(data.entry.props, false, true);
  recordComparison("Entry Builder", state.entryProps);
  entryReviewState.lastAnalysis = data;
  trackProductEvent("entry_analyzed", "entry", state.recommendationSnapshotId || "manual", { legs: state.entryProps.length, platform: payload.platform, mode: payload.entry_mode });
  renderAnalysis(data);
  entryReviewState.lastEntryPayload = entryPayload();
  renderEntryProps();
  $("ai-review-entry").disabled = false;
  const isPaper = payload.entry_mode === "paper";
  $("prepare-handoff").disabled = !isPaper && !data.release_verdict?.paid_allowed;
  $("place-entry").disabled = Boolean(entryReviewState.identityConflict);
  $("mobile-place-entry").disabled = $("place-entry").disabled;
  $("entry-status").textContent = entryReviewState.identityConflict || (isPaper
    ? "Entry analyzed. Save it as a paper entry when ready."
    : data.release_verdict?.paid_allowed
      ? "Paid-entry checks passed. Review before placing."
      : `${data.release_verdict?.verdict || "Not recommended"}: ${data.release_verdict?.reasons?.[0] || "Release checks did not pass."} You can still press Track Paid Entry after submitting in the sportsbook and reviewing the warning.`);
  syncEntryActionLabels();
}

async function reviewEntryWithAi() {
  if (state.entryProps.length < 2) {
    $("entry-status").textContent = "Analyze an entry before asking AI to review it.";
    return;
  }
  $("entry-status").textContent = "AI is reviewing the entry...";
  const data = await api("/api/ai/entry-review", {
    method: "POST",
    body: JSON.stringify({
      ...entryPayload(),
      question: "Should I place this entry? Identify strongest leg, weakest leg, and risk flags.",
    }),
  });
  $("entry-analysis").classList.remove("muted-card");
  $("entry-analysis").innerHTML += `
    <div class="analysis-card" style="margin-top:14px">
      <h3>AI Entry Review</h3>
        <p class="subtle">${data.ai_enabled ? `${escapeHtml(data.ai_provider || "AI")} assisted · ${escapeHtml(data.model)}` : `EdgeIQ Local review${data.ai_error ? ` · ${humanizeErrorText(data.ai_error)}` : ""}`}</p>
      <p>${escapeHtml(explanationProse(data.review, state.entryProps[0]?.sport))}</p>
    </div>
  `;
  $("entry-status").textContent = data.ai_enabled ? `${data.ai_provider || "AI"} review complete.` : "EdgeIQ Local review complete.";
}

async function prepareEntryHandoff() {
  const reviewed = entryReviewState.lastEntryPayload;
  if (!reviewed?.props || reviewed.props.length < 2) {
    $("entry-status").textContent = "Add and analyze at least two props before preparing handoff.";
    return;
  }
  const payload = { ...reviewed, props: state.entryProps.map((prop) => ({ ...prop })) };
  payload.platform = $("entry-platform").value || payload.platform || "PrizePicks";
  payload.entry_mode = $("entry-mode")?.value || payload.entry_mode || "real";
  payload.wager = payload.entry_mode === "paper" ? 0 : Number($("entry-wager").value || payload.wager || 0);
  payload.multiplier = Number($("entry-multiplier").value || payload.multiplier || 1);
  const providerBalanceText = String($("entry-provider-balance")?.value ?? "").trim();
  payload.provider_available_balance = providerBalanceText === "" ? null : Number(providerBalanceText);
  const requestId = ++entryHandoffRequestId;
  const analysisId = entryReviewState.analysisRequestId;
  $("entry-handoff").classList.remove("muted-card");
  $("entry-handoff").textContent = "Preparing platform handoff...";
  let data;
  try {
    data = await api("/api/entries/handoff", { method: "POST", body: JSON.stringify(payload) });
  } catch (error) {
    if (requestId !== entryHandoffRequestId || analysisId !== entryReviewState.analysisRequestId) return;
    clearPreparedHandoff();
    $("entry-status").textContent = `Handoff could not be prepared: ${humanizeErrorText(error.message)} Try again after checking the provider line.`;
    return;
  }
  if (requestId !== entryHandoffRequestId || analysisId !== entryReviewState.analysisRequestId) return;
  renderEntryHandoff(data);
  if (requestId !== entryHandoffRequestId) return;
  $("entry-status").textContent = data.ready_for_handoff
    ? `Handoff ready for ${data.handoff_platform || data.platform}.`
    : `Handoff prepared, but ${data.blocks?.[0] || "release checks still need review."}`;
}

function renderEntryHandoff(data) {
  const verifiedAt = Date.parse(data.live_verification?.verified_at || "");
  entryHandoffExpiresAt = Number.isFinite(verifiedAt)
    ? verifiedAt + 5 * 60 * 1000 : 0;
  const requestId = entryHandoffRequestId;
  if (!entryHandoffExpiresAt || !handoffIsCurrent()) return;
  setTimeout(() => {
    if (requestId === entryHandoffRequestId && Date.now() >= entryHandoffExpiresAt) handoffIsCurrent();
  }, Math.max(0, entryHandoffExpiresAt - Date.now()) + 100);
  $("entry-handoff").classList.remove("muted-card");
  $("entry-handoff").innerHTML = `
    <div class="suggestion-top">
      <div>
        <span class="pill">${escapeHtml(data.handoff_platform || data.platform || "Platform")}</span>
        <strong>${data.ready_for_handoff ? "Handoff Ready" : "Review Before Handoff"}</strong>
      </div>
      <span class="subtle">${data.legs?.length || 0} legs</span>
    </div>
    <p>${escapeHtml(data.platform_value?.recommendation || "Verify the best platform manually.")}</p>
    ${data.recommended_platform && data.recommended_platform !== (data.handoff_platform || data.platform)
      ? `<p class="warning">${escapeHtml(data.recommended_platform)} may offer better value, but this slip remains on ${escapeHtml(data.handoff_platform || data.platform)}. Build a separate entry to switch apps.</p>` : ""}
    <p class="subtle">Checked ${escapeHtml(formatDateTime(data.live_verification.verified_at))}. This slip expires five minutes after verification.</p>
    ${data.stake_review ? `<div class="suggestion compact-suggestion">
      <strong>Stake check</strong>
      <p>Suggested ${money(data.stake_review.suggested)} · Your wager ${money(data.stake_review.requested)} · Maximum ${money(data.stake_review.maximum)}</p>
      <p class="subtle">EdgeIQ bankroll ${money(data.stake_review.bankroll)} · Open exposure ${money(data.stake_review.open_exposure)}${data.stake_review.provider_balance == null ? " · PrizePicks balance not entered" : ` · PrizePicks balance ${money(data.stake_review.provider_balance)}`}</p>
      <p class="subtle">${escapeHtml(data.stake_review.source)}</p>
    </div>` : ""}
    ${(data.blocks || []).map((block) => `<p class="danger-text">${escapeHtml(block)}</p>`).join("")}
    ${(data.warnings || []).slice(0, 3).map((warning) => `<p class="warning">${escapeHtml(warning)}</p>`).join("")}
    <div class="suggestion-list">
      ${(data.legs || []).map((leg, index) => `
        <div class="suggestion compact-suggestion ${leg.offer_status === "current" && leg.identity_verified && leg.offer_freshness_status === "fresh" && leg.game_start_status === "upcoming" ? "insight-positive" : "insight-warning"}">
          <div class="suggestion-top">
            <strong>${index + 1}. ${escapeHtml(leg.player)}</strong>
            <span class="subtle">${escapeHtml(data.handoff_platform || data.platform || "")} ${leg.line}</span>
          </div>
          <p>${escapeHtml(leg.direction || "Over")} ${escapeHtml(leg.stat)} ${leg.line ?? ""}${leg.game ? ` · ${escapeHtml(leg.game)}` : ""}</p>
          <p class="subtle">${escapeHtml(leg.line_offer_type === "standard" ? "Standard line" : `${leg.line_offer_type || "Adjusted"} line`)} · ${leg.game_time ? escapeHtml(formatDateTime(leg.game_time)) : "Start time unavailable"}</p>
          <p class="subtle">Provider board: ${escapeHtml(({current: 'Matching line', changed: 'Line changed', unavailable: 'No exact match'})[leg.offer_status] || 'Not checked')} · requested ${leg.requested_line ?? leg.line}${leg.current_line == null ? "" : ` · found ${leg.current_line}`}</p>
          <p class="subtle">Offer evidence: ${escapeHtml(({fresh: 'Recently verified', expired: 'Refresh needed'})[leg.offer_freshness_status] || 'Not verified')} · Forecast: ${escapeHtml(({fresh: 'Recent', expired: 'Reanalyze'})[leg.freshness_status] || 'Not dated')}</p>
          <p class="subtle">${escapeHtml(leg.blocking_reason || leg.value_note || "")}</p>
        </div>
      `).join("")}
    </div>
    <div class="handoff-copy">${escapeHtml(data.copy_text || "")}</div>
    <div class="button-row">
      <button class="secondary" id="copy-handoff">Copy Slip</button>
      <button class="secondary" id="share-handoff">Share Slip</button>
      ${data.open_url && data.ready_for_handoff ? `<button class="secondary" id="open-handoff">Open ${escapeHtml(data.handoff_platform || data.platform || "App")}</button>` : ""}
    </div>
  `;
  $("copy-handoff").addEventListener("click", async () => {
    if (!handoffIsCurrent()) return;
    const copied = await copyText(data.copy_text || "");
    $("entry-status").textContent = copied ? "Slip copied for manual entry." : "Copy is unavailable in this browser; use the handoff text.";
  });
  $("share-handoff").addEventListener("click", shareCurrentSlip);
  if ($("open-handoff")) {
    $("open-handoff").addEventListener("click", () => {
      if (handoffIsCurrent()) window.open(data.open_url, "_blank", "noopener");
    });
  }
}

async function shareCurrentSlip() {
  if (!handoffIsCurrent()) return;
  const reviewed = entryReviewState.lastEntryPayload;
  if (!reviewed) {
    $("entry-status").textContent = "Analyze this entry before sharing a slip.";
    return;
  }
  const requestId = entryHandoffRequestId;
  const payload = { ...reviewed, props: state.entryProps.map((prop) => ({ ...prop })) };
  payload.platform = $("entry-platform").value || payload.platform || "PrizePicks";
  payload.entry_mode = $("entry-mode")?.value || payload.entry_mode || "real";
  payload.wager = payload.entry_mode === "paper" ? 0 : Number($("entry-wager").value || payload.wager || 0);
  payload.multiplier = Number($("entry-multiplier").value || payload.multiplier || 1);
  payload.note = "Generated by EdgeIQ. Verify current provider lines before placing.";
  const data = await api("/api/entries/share", { method: "POST", body: JSON.stringify(payload) });
  if (requestId !== entryHandoffRequestId || !handoffIsCurrent()) return;
  const url = new URL(data.share_url, window.location.origin).toString();
  const copied = await copyText(url);
  $("entry-status").textContent = copied ? "Share link copied." : `Share link: ${url}`;
  $("entry-handoff").innerHTML += `<p class="subtle">Share link: <a href="${url}" target="_blank" rel="noopener">${url}</a></p>`;
}

function renderPlacementAudit(data) {
  const audit = data.audit || {};
  const protection = data.loss_protection || audit.loss_protection || {};
  const status = audit.status || (data.ok ? "clear" : "blocked");
  const tone = status === "clear" ? "positive" : status === "review" ? "warning" : "danger-text";
  $("entry-handoff").classList.remove("muted-card");
  $("entry-handoff").innerHTML = `
    <div class="placement-audit-card placement-${escapeHtml(status)}">
      <div class="suggestion-top">
        <div>
          <span class="pill">Final Entry Audit</span>
          <strong class="${tone}">${escapeHtml(friendlyStatus(status))} · ${Number(audit.score || 0).toFixed(0)}/100</strong>
        </div>
        <span class="subtle">${escapeHtml(audit.recommended_platform || data.platform_value?.recommended_platform || "Platform")}</span>
      </div>
      <div class="stats-grid" style="margin-top:14px">
        <div class="stat-card"><div class="stat-value">${money(audit.wager || 0)}</div><div class="stat-label">Wager</div></div>
        <div class="stat-card"><div class="stat-value">${money(audit.projected_exposure || 0)}</div><div class="stat-label">Open Exposure</div></div>
        <div class="stat-card"><div class="stat-value">${money(audit.open_exposure_cap || 0)}</div><div class="stat-label">Exposure Cap</div></div>
        <div class="stat-card"><div class="stat-value">${money(audit.bankroll || 0)}</div><div class="stat-label">Bankroll</div></div>
      </div>
      ${protection.label ? `
        <div class="entry-protection-inline ${protection.active ? "protection-active" : "protection-clear"}">
          <strong>${escapeHtml(protection.label)}</strong>
          <span>${escapeHtml((protection.reasons || [])[0] || "Recovery checks are clear.")}</span>
        </div>
      ` : ""}
      <div class="checklist-grid placement-audit-grid">
        ${(audit.items || []).map((item) => `
          <div class="checklist-item status-${escapeHtml(item.status || "review")}">
            <strong>${escapeHtml(item.label)}</strong>
            <span>${escapeHtml(item.status || "review")}</span>
            <p>${escapeHtml(item.detail || "")}</p>
          </div>
        `).join("")}
      </div>
      ${(data.blocks || []).map((block) => `<p class="danger-text">${escapeHtml(block)}</p>`).join("")}
      ${(data.warnings || []).slice(0, 4).map((warning) => `<p class="warning">${escapeHtml(warning)}</p>`).join("")}
    </div>
  `;
}

function renderEntryPropsFromAnalyzed(props, invalidateReview = true, preserveOffer = false) {
  if (props == null) return;
  if (invalidateReview) invalidateEntryReview();
  const original = state.entryProps;
  state.entryProps = (preserveOffer ? props : uniqueUploadedProps(props)).map((prop, index) => entryPropFromFeed(
    preserveOffer ? {
      ...original[index],
      ...prop,
      allowed_directions: original[index]?.allowed_directions ?? prop.allowed_directions,
      recommendation_snapshot_id: original[index]?.recommendation_snapshot_id || prop.recommendation_snapshot_id,
      leg_recommendation_snapshot_id: original[index]?.leg_recommendation_snapshot_id || prop.leg_recommendation_snapshot_id,
      offer_snapshot_id: original[index]?.offer_snapshot_id || prop.offer_snapshot_id,
      end_to_end_confirmed: original[index]?.end_to_end_confirmed ?? prop.end_to_end_confirmed,
      settlement_provider: original[index]?.settlement_provider || prop.settlement_provider,
    } : prop,
  ));
  syncEntryPlatformFromProps();
  if (!preserveOffer) recordComparison("Draft", state.entryProps);
  renderEntryProps();
}

function uniqueUploadedProps(props) {
  const selected = new Map();
  (props || []).forEach((prop) => {
    const player = String(prop.player || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]/g, "");
    const stat = uploadedStatKey(prop.stat);
    const direction = String(prop.direction || "").toLowerCase();
    const key = [player, stat, Number(prop.line || 0).toFixed(4), direction, String(prop.platform || "").toLowerCase()].join("|");
    if (!selected.has(key)) selected.set(key, prop);
  });
  return [...selected.values()];
}

function uploadedStatKey(value) {
  const key = String(value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const aliases = {
    pra: "pointsreboundsassists",
    ptsrebsasts: "pointsreboundsassists",
    pa: "pointsassists",
    ptsasts: "pointsassists",
    pr: "pointsrebounds",
    ptsrebs: "pointsrebounds",
    ra: "reboundsassists",
    rebsasts: "reboundsassists",
  };
  return aliases[key] || key;
}

function chooseEntrySaveMode(reasons, paidAllowed = true) {
  return new Promise((resolve) => {
    const modal = $("entry-mode-choice");
    const paperButton = $("entry-choice-paper");
    const paidButton = $("entry-choice-paid");
    const cancelButton = $("entry-choice-cancel");
    const reasonText = (reasons || []).slice(0, 4).join(" ");
    $("entry-choice-message").textContent = paidAllowed
      ? `EdgeIQ considers this a weak paid entry. ${reasonText} Do you want to continue with a paid entry or switch to paper?`
      : `This entry cannot be tracked safely as paid. ${reasonText} You can still save it as a paper entry.`;
    paidButton.disabled = !paidAllowed;
    modal.hidden = false;
    const finish = (choice) => {
      modal.hidden = true;
      paperButton.onclick = null;
      paidButton.onclick = null;
      cancelButton.onclick = null;
      resolve(choice);
    };
    paperButton.onclick = () => finish("paper");
    paidButton.onclick = () => finish("paid");
    cancelButton.onclick = () => finish("cancel");
    paperButton.focus();
  });
}

async function placeEntry(triggerButton = $("place-entry")) {
  if (!entryReviewState.lastEntryPayload || entryReviewState.identityConflict) return false;
  const reviewedPayload = entryReviewState.lastEntryPayload;
  const reviewRevision = entryReviewState.analysisRequestId;
  const reviewIsCurrent = () => entryReviewState.lastEntryPayload === reviewedPayload
    && entryReviewState.analysisRequestId === reviewRevision;
  const payload = {...reviewedPayload, props: state.entryProps.map((prop) => ({...prop}))};
  const sourcePlatforms = syncEntryPlatformFromProps();
  if (sourcePlatforms.length > 1) {
    $("entry-status").textContent = `This entry mixes ${sourcePlatforms.join(" and ")}. Build one entry per sportsbook.`;
    finishCircuitFeedback(triggerButton, "warning");
    return false;
  }
  payload.entry_mode = $("entry-mode")?.value || payload.entry_mode || "real";
  payload.wager = payload.entry_mode === "paper" ? 0 : Number($("entry-wager").value || payload.wager || 0);
  payload.multiplier = Number($("entry-multiplier").value || payload.multiplier || 1);
  payload.payout_type = $("entry-payout-type")?.value || payload.payout_type || "standard";
  const payoutError = entryPayoutValidationMessage();
  if (payoutError) {
    $("entry-status").textContent = payoutError;
    return false;
  }
  payload.payout_schedule = readEntryPayoutSchedule();
  payload.payout_promotion = $("entry-payout-promotion")?.value || "unknown";
  payload.platform = sourcePlatforms[0] || $("entry-platform").value || payload.platform || "PrizePicks";
  payload.tracking_override = false;
  if (payload.entry_mode !== "paper" && payload.wager <= 0) {
    $("entry-status").textContent = "Enter the amount wagered before placing.";
    playCircuitSound("warning");
    finishCircuitFeedback(triggerButton, "warning");
    return false;
  }
  let isPaper = payload.entry_mode === "paper";
  const checks = await reviewEntryIdentity(payload.platform, payload.props, true);
  if (!reviewIsCurrent()) return false;
  const conflictIndex = checks.findIndex(check => check.conflict);
  if (conflictIndex >= 0) {
    entryReviewState.identityConflict = `${payload.props[conflictIndex].player}: ${checks[conflictIndex].message} Edit this prop and analyze again before saving.`;
    $("entry-status").textContent = entryReviewState.identityConflict;
    $("place-entry").disabled = $("mobile-place-entry").disabled = true;
    finishCircuitFeedback(triggerButton, "warning");
    return false;
  }
  let placementCheck = { ok: true, blocks: [], warnings: [] };
  if (!isPaper) {
    try {
      placementCheck = await api("/api/entries/placement-check", { method: "POST", body: JSON.stringify(payload) });
    } catch (error) {
      if (!reviewIsCurrent()) return false;
      $("entry-status").textContent = `Provider check needs review: ${humanizeErrorText(error.message)}`;
      playCircuitSound("warning");
      finishCircuitFeedback(triggerButton, "warning");
      return false;
    }
    if (!reviewIsCurrent()) {
      $("entry-status").textContent = "Entry changed during the provider check. Analyze the revised entry before saving.";
      return false;
    }
    renderPlacementAudit(placementCheck);
    if (!placementCheck.ok) {
      const blockMessage = placementCheck.blocks?.[0] || "Provider check blocked this entry.";
      const choiceReasons = placementCheck.tracking_override_allowed
        ? placementCheck.blocks || [blockMessage]
        : placementCheck.tracking_blocks || [blockMessage];
      const choice = await chooseEntrySaveMode(choiceReasons, Boolean(placementCheck.tracking_override_allowed));
      if (!reviewIsCurrent()) return false;
      if (choice === "cancel") {
        $("entry-status").textContent = "Entry save canceled. No wager or paper result was recorded.";
        playCircuitSound("warning");
        finishCircuitFeedback(triggerButton, "warning");
        return false;
      }
      if (choice === "paper") {
        payload.entry_mode = "paper";
        payload.wager = 0;
        payload.tracking_override = false;
        $("entry-mode").value = "paper";
        isPaper = true;
        syncEntryActionLabels();
      } else {
        payload.tracking_override = true;
      }
    }
  }
  const checkWarnings = [...(placementCheck.blocks || []), ...(placementCheck.warnings || [])];
  const valueText = placementCheck.platform_value?.recommendation
    ? `\n\nBest app value:\n- ${placementCheck.platform_value.recommendation}`
    : "";
  const checkText = isPaper
    ? "\n\nPaper entries do not affect bankroll. EdgeIQ will retain the verified game and stat context for settlement."
    : checkWarnings.length
    ? `\n\nProvider check:\n${checkWarnings.slice(0, 6).map((warning) => `- ${warning}`).join("\n")}${checkWarnings.length > 6 ? "\n- More warnings hidden." : ""}`
    : "\n\nProvider check passed: current lines and available game times were reviewed.";
  const paidPrompt = placementCheck.loss_protection?.active
    ? "Loss Protection is active and EdgeIQ recommends against this entry. Have you already submitted it in the sportsbook and want EdgeIQ to track it?"
    : "Have you already submitted this paid entry in the sportsbook? EdgeIQ only tracks it; this button does not place a wager.";
  const confirmed = window.confirm(
    (payload.entry_mode === "paper" ? "Save this as a paper entry for calibration?" : paidPrompt)
    + checkText
    + valueText
  );
  if (!confirmed || !reviewIsCurrent()) return false;
  triggerButton.textContent = "Saving...";
  let data;
  try {
    data = await api("/api/entries/place", { method: "POST", body: JSON.stringify(payload) });
    trackProductEvent("entry_saved", "entry", data.id, { mode: payload.entry_mode, platform: payload.platform, legs: payload.props.length });
  } catch (error) {
    $("entry-status").textContent = humanizeErrorText(error.message);
    playCircuitSound("warning");
    finishCircuitFeedback(triggerButton, "warning");
    return false;
  }
  $("entry-status").textContent = payload.entry_mode === "paper"
    ? `Paper entry #${data.id} saved${data.settlement_tracking === "verified" ? " for verified calibration." : " with manual final-stat verification required."}`
    : `Entry #${data.id} saved as pending${data.tracking_override ? " by user override" : ""}. Bankroll reserved ${money(payload.wager)}.${data.settlement_tracking === "verified" ? "" : " Manual final-stat verification is required for at least one leg."}`;
  if (payload.entry_mode === "paper") {
    const ledger = document.createElement("button");
    ledger.type = "button";
    ledger.className = "secondary compact-button";
    ledger.textContent = "Open Results Ledger";
    ledger.onclick = () => setView("bets");
    $("entry-status").append(" ", ledger);
  }
  playCircuitSound("success");
  finishCircuitFeedback(triggerButton, "success");
  if (reviewIsCurrent()) {
    state.entryProps = [];
    invalidateEntryReview();
    state.recommendationOrigin = false;
    clearEntryPayoutQuote();
    if ($("entry-provider-balance")) $("entry-provider-balance").value = "";
    renderEntryProps();
  }
  Promise.allSettled([loadPending(), loadDashboard(), loadCommandCenter()]).then((results) => {
    const failure = results.find((result) => result.status === "rejected");
    if (failure) console.warn("Post-save panel refresh did not finish", failure.reason);
  });
  return true;
}

async function loadProviderSuggestions(platform, sportId, legsId, listId) {
  const list = $(listId);
  const sport = $(sportId).value;
  const legCount = Number($(legsId).value || 3);
  const controlPrefix = sportId.replace(/-sport$/, "");
  if ($(`${controlPrefix}-games`)?.dataset.matchupUnavailable) {
    list.textContent = "The selected matchup has no matching offers for these filters. Change filters or clear the matchup.";
    return;
  }
  const direction = $(`${controlPrefix}-direction`)?.value || "Both";
  const lineMode = $(`${controlPrefix}-line-mode`)?.value || "standard";
  const stat = $(`${controlPrefix}-stat`)?.value || "";
  const minConfidence = $(`${controlPrefix}-min-confidence`)?.value || "0";
  const gameKey = $(`${controlPrefix}-games`)?.dataset.selectedGames || "";
  const historyKey = `${platform}|${sport}|${legCount}|${direction}|${lineMode}|${minConfidence}|${stat}|${gameKey}`;
  const filtersAreCurrent = () => ($(`${controlPrefix}-stat`)?.value || "") === stat &&
    ($(`${controlPrefix}-min-confidence`)?.value || "0") === minConfidence;
  const recentPropKeys = marketState.generatorRecentProps[historyKey] || [];
  list.innerHTML = `<div class="suggestion">Building ${escapeHtml(platform)} ${legCount}-leg entries...</div>`;
  const briefingId = state.dailyBriefing?.recommendation_snapshot_id;
  const avoidQuery = (recentPropKeys.length ? `&avoid=${encodeURIComponent(recentPropKeys.join(","))}` : "")
    + (briefingId ? `&briefing_id=${encodeURIComponent(briefingId)}` : "");
  let data;
  try {
    data = await api(`/api/entries/suggestions?sport=${encodeURIComponent(sport)}&platform=${encodeURIComponent(platform)}&leg_count=${legCount}&direction=${encodeURIComponent(direction)}&line_mode=${encodeURIComponent(lineMode)}&min_leg_confidence=${encodeURIComponent(minConfidence)}&stat=${encodeURIComponent(stat)}&game_key=${encodeURIComponent(gameKey)}${avoidQuery}`, { timeoutMs: 30000 });
  } catch (error) {
    if (!filtersAreCurrent()) return;
    list.innerHTML = `<div class="suggestion"><strong>${escapeHtml(platform)} entries could not be generated.</strong><p>${escapeHtml(humanizeErrorText(error.message))}</p><button class="secondary" type="button" data-retry-generator>Try again</button></div>`;
    list.querySelector("[data-retry-generator]")?.addEventListener("click", () => loadProviderSuggestions(platform, sportId, legsId, listId));
    return;
  }
  if (!filtersAreCurrent()) return;
  recordComparison("Best Entries", (data.suggestions || []).flatMap(card => card.entry?.props || []));
  const generatedPropKeys = [...new Set(
    (data.suggestions || []).flatMap((suggestion) => suggestion.diversification?.prop_keys || []),
  )];
  if (generatedPropKeys.length) marketState.generatorRecentProps[historyKey] = generatedPropKeys.slice(0, 32);
  const diversity = data.diversification || {};
  const actionableCount = (data.suggestions || []).filter((suggestion) =>
    suggestion.grade !== "F" && suggestion.release_status?.ok === true).length;
  const restoredNote = data.restored_provider_board ? '<div class="generator-diversity-note warning"><strong>Saved provider board</strong><span>Paper review only. Refresh the sportsbook before relying on current lines.</span></div>' : "";
  const qualityNote = data.suggestions.length && !actionableCount
    ? `<div class="generator-diversity-note warning"><strong>No cleared entry today</strong><span>These cards are paper-only until full analysis confirms the complete-card probability and live offer evidence.</span></div>`
    : "";
  const diversityNote = data.suggestions.length
    ? `<div class="generator-diversity-note">
        <strong>${Number(diversity.unique_players ?? diversity.unique_props ?? 0)} different players across ${data.suggestions.length} ${data.suggestions.length === 1 ? "card" : "cards"}</strong>
        <span>${Number(diversity.reused_props || 0) ? `${Number(diversity.reused_props)} exact picks repeated. Add games or reduce card size for more variety.` : "No exact props repeated across this batch"}${data.performance?.source === "daily_briefing_snapshot" ? " · Briefing shortlist" : ""}</span>
      </div>`
    : "";
  const reviewedPlayers = data.reviewed_qualifying_players;
  const qualifyingNote = data.qualifying_players == null ? "" : `<div class="generator-diversity-note" role="status">
    <strong>${reviewedPlayers == null ? "" : `${Number(reviewedPlayers)} after review · `}${Number(data.qualifying_players)} before review</strong>
    <span>Unique players at ${Number(minConfidence)}%+. After review counts only cards where every leg met the minimum.</span>
  </div>`;
  list.innerHTML = qualifyingNote + restoredNote + qualityNote + diversityNote + (data.suggestions.map((suggestion, index) => `
    <div class="suggestion ${gradeClass(suggestion.grade)}">
      <div class="suggestion-top ranked-card-header">
        <div><span class="pill">${escapeHtml(platform)} #${suggestion.rank} · ${suggestion.leg_count} Legs</span>
          <strong>${suggestion.review_status === "complete" ? "EdgeIQ score" : "Preliminary rank score"} ${escapeHtml(suggestion.score ?? "Unavailable")}</strong>
        </div>
        <div class="ranked-card-verdict">
          <strong>${suggestion.review_status === "complete" ? "Reviewed" : "Preliminary"} ${escapeHtml(suggestion.grade)} · ${escapeHtml(suggestion.action)}</strong>
          ${suggestion.release_status?.ok !== true || suggestion.grade === "F" ? '<span class="warning">Paper only</span>' : '<span class="subtle">Paid review available</span>'}
        </div>
        <span class="subtle">${escapeHtml(suggestion.risk_tier || "Standard")}${suggestion.review_status === "complete" ? ` · Full-card probability ${suggestion.card_probability == null ? "Unavailable" : escapeHtml(Number(suggestion.card_probability).toFixed(1)) + "%"}` : ""}</span>
      </div>
      ${suggestionMetaRow(suggestion)}
      ${platform === "PrizePicks" && suggestion.review_status === "complete" ? `
        <div class="inline-controls" data-kelly-quote-panel data-quote-card="${index}">
          <label>PrizePicks Power payout (×)<input type="number" min="1" step="any" inputmode="decimal" data-kelly-multiplier></label>
          ${suggestion.kelly_scenario?.payout_input ? `<button type="button" class="secondary" data-estimate-quoted-kelly="${index}">Preview Kelly</button>` : ""}
          <p class="subtle" data-quote-grade role="status">Grade assumes the base payout. Enter the exact payout to update it.</p>
          <p class="subtle" data-kelly-quote-result role="status"></p>
        </div>` : ""}
      <p>${suggestion.entry.props.map(prop => {
        const discounted = prop.platform === "PrizePicks" && (prop.is_discounted_line || prop.line_offer_type === "goblin");
        return propPickText(prop) + (discounted ? "" : ` <small class="subtle">${escapeHtml(confidenceLabel(prop.confidence))}</small>`);
      }).join(", ")}</p>
      ${suggestion.entry.props.filter(prop => prop.preferred_direction && prop.preferred_direction !== prop.direction)
        .map(prop => `<p class="warning">${escapeHtml(prop.player)}: requested ${escapeHtml(prop.direction)}. EdgeIQ prefers ${escapeHtml(prop.preferred_direction)}.</p>`).join("")}
      ${suggestion.entry.props.some((prop) => prop.settlement_path_supported !== undefined)
        ? `<p class="subtle">${suggestion.entry.props.filter((prop) => prop.settlement_path_supported).length}/${suggestion.leg_count} legs have a supported final-stat path. This does not confirm live offers or guarantee settlement.</p>`
        : ""}
      ${confidenceMoveNotes(suggestion.entry.props)}
      ${releaseStatusBlock(suggestion.release_status)}
      ${suggestion.warnings.length ? `<p class="warning">${escapeHtml(suggestion.warnings.join(" · "))}</p>` : ""}
      <div class="button-row">
        <button class="secondary" data-load-provider-suggestion="${index}">${suggestion.grade === "F" || suggestion.release_status?.ok !== true ? "Load as Paper" : `Load ${escapeHtml(platform)}`}</button>
        <button class="secondary" data-explain-provider-suggestion="${index}">Why?</button>
      </div>
    </div>
  `).join("") || `<div class="suggestion"><strong>${data.mode === "waiting_for_same_day_lines" ? "No same-day card available." : "No card cleared the safeguards."}</strong><p>${escapeHtml(data.message || `No ${platform} ${legCount}-leg card cleared the selected game and direction. Try fewer legs or another filter.`)}</p></div>`);
  list.querySelectorAll("[data-quote-card]").forEach(panel => {
    const card = panel.closest(".suggestion");
    const suggestion = data.suggestions[Number(panel.dataset.quoteCard)];
    const input = panel.querySelector("[data-kelly-multiplier]");
    const status = panel.querySelector("[data-quote-grade]");
    const score = card.querySelector(".ranked-card-header > div > strong");
    const verdict = card.querySelector(".ranked-card-verdict strong");
    const availability = verdict.nextElementSibling;
    const original = [score.textContent, verdict.textContent, availability.textContent, card.className];
    let timer, sequence = 0;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const revision = ++sequence;
      const multiplier = input.valueAsNumber;
      delete panel.quotedReview;
      [score.textContent, verdict.textContent, availability.textContent, card.className] = original;
      status.textContent = "Grade assumes the base payout. Enter the exact payout to update it.";
      if (!Number.isFinite(multiplier) || multiplier <= 1) return;
      score.textContent = "Updating EdgeIQ score…";
      verdict.textContent = "Reviewing payout…";
      availability.textContent = "Paper only";
      card.className = "suggestion";
      status.textContent = "Checking the entered payout…";
      timer = setTimeout(async () => {
        try {
          const result = await api("/api/entries/analyze", {
            method: "POST", timeoutMs: 30000,
            body: JSON.stringify({platform, entry_mode: "paper", payout_type: "standard",
              props: suggestion.entry.props, payout_schedule: {[suggestion.leg_count]: multiplier}}),
          });
          if (revision !== sequence || !panel.isConnected) return;
          const payout = result.model_payout_analysis;
          const grade = result.recommendation;
          if (payout?.source !== "user_entered_payout" || !Number.isFinite(payout.expected_value)
              || !Number.isFinite(grade?.score)) throw new Error("Unavailable");
          score.textContent = `EdgeIQ score ${grade.score}`;
          panel.quotedReview = { multiplier, grade: grade.grade, score: grade.score,
            action: grade.model_action || grade.action };
          verdict.textContent = `Reviewed ${grade.grade} · ${grade.model_action || grade.action}`;
          card.className = `suggestion ${gradeClass(grade.grade)}`;
          if (grade.grade !== "F") availability.textContent = original[2];
          status.textContent = `Estimated EV ${payout.expected_value.toFixed(2)}% at ${multiplier}× · User-entered payout`;
        } catch {
          if (revision !== sequence || !panel.isConnected) return;
          score.textContent = "EdgeIQ score unavailable";
          verdict.textContent = "Payout review unavailable";
          status.textContent = "Check the payout and try again.";
        }
      }, 350);
    });
  });
  list.querySelectorAll("[data-estimate-quoted-kelly]").forEach((button) => {
    const panel = button.closest("[data-kelly-quote-panel]");
    const input = panel.querySelector("[data-kelly-multiplier]");
    const output = panel.querySelector("[data-kelly-quote-result]");
    const preview = data.suggestions[Number(button.dataset.estimateQuotedKelly)].kelly_scenario;
    input.addEventListener("input", () => { output.textContent = ""; });
    button.addEventListener("click", async () => {
      const multiplier = input.valueAsNumber;
      if (!Number.isFinite(multiplier) || multiplier <= 1) {
        output.textContent = "Enter the total payout multiplier shown for your Power card, greater than 1×.";
        return;
      }
      button.disabled = true;
      try {
        const dashboard = await api("/api/dashboard");
        if (input.valueAsNumber !== multiplier) return;
        const bankroll = Number(dashboard.bankroll);
        const basis = preview.payout_input;
        if (bankroll !== preview.available_bankroll || Number(dashboard.pending_entry_exposure || 0) !== basis.reserved_bankroll) {
          output.textContent = "Your bankroll or reserved exposure changed. Generate the card again to refresh the stake limits.";
          return;
        }
        const stake = quotedQuarterKelly(bankroll, basis.stake_cap, basis.all_hit_probability, multiplier);
        output.textContent = stake == null ? "Kelly estimate unavailable." :
          `Quarter-Kelly estimate ${money(stake)} · ${money(bankroll)} available · ${multiplier}× entered. All-hit Power payout only; excludes Flex, refunds, and reduced cards. ${basis.lockdown ? "Read-only. Loss Protection Lockdown is still active." : "Preview only."}`;
      } catch (_) {
        output.textContent = "Could not verify the current bankroll. Try again.";
      } finally {
        button.disabled = false;
      }
    });
  });
  list.querySelectorAll("[data-load-provider-suggestion]").forEach((button) => {
    button.addEventListener("click", () => {
      const quote = button.closest?.(".suggestion")?.querySelector("[data-quote-card]")?.quotedReview;
      const suggestion = {...data.suggestions[Number(button.dataset.loadProviderSuggestion)], ...quote};
      renderEntryPropsFromAnalyzed(suggestion.entry.props);
      const baseMultiplier = providerBaseMultiplier(platform, suggestion.leg_count);
      if (baseMultiplier && $("entry-multiplier")) $("entry-multiplier").value = String(baseMultiplier);
      if ($("entry-payout-type")) $("entry-payout-type").value = "standard";
      syncEntryPayoutTiers();
      clearEntryPayoutQuote();
      if (quote) {
        const field = $("entry-payout-tiers")?.querySelector(`[data-payout-wins="${suggestion.leg_count}"]`);
        if (field) field.value = String(quote.multiplier);
      }
      if (suggestion.grade === "F" || suggestion.release_status?.ok !== true) {
        $("entry-mode").value = "paper";
        syncEntryActionLabels();
      }
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = suggestion.grade === "F"
        ? `Loaded ${suggestion.leg_count}-leg ${platform} card in paper mode because EdgeIQ graded it Pass. Review the legs before saving.`
        : suggestion.release_status?.ok !== true
          ? `Loaded ${suggestion.leg_count}-leg ${platform} card in paper mode. ${suggestion.review_status === "complete" ? "The card was reviewed, but its offer or model evidence is not cleared for paid tracking." : "Its generator grade is preliminary."} Analyze again before saving.`
          : `Loaded ${suggestion.leg_count}-leg ${platform} entry #${suggestion.rank}. Analyze the full card before saving; the builder detected ${platform} from its source lines.`;
    });
  });
  list.querySelectorAll("[data-explain-provider-suggestion]").forEach((button) => {
    button.addEventListener("click", () => {
      const quote = button.closest?.(".suggestion")?.querySelector("[data-quote-card]")?.quotedReview;
      const suggestion = {...data.suggestions[Number(button.dataset.explainProviderSuggestion)], ...quote};
      openExplanationDrawer(suggestionExplanation(suggestion, `${platform} Entry #${suggestion.rank}`));
    });
  });
}

async function loadPastHitsCard() {
  const status = $("past-hits-status");
  const output = $("past-hits-result");
  output.replaceChildren();
  const params = new URLSearchParams({
    sport: $("past-hits-sport").value, platform: $("past-hits-platform").value,
    legs: $("past-hits-legs").value,
  });
  status.textContent = "Checking yesterday's hits against today's cached lines...";
  try {
    const data = await api(`/api/entries/past-hits?${params}`);
    if (!data.props.length) {
      status.textContent = !data.prior_hits ? "No verified winners were recorded yesterday for this sport."
        : !data.cached_offers ? "None of yesterday's winners match an eligible cached offer. Try another sportsbook or refresh providers."
        : `Only ${data.available_legs} distinct legs met the history and game limits. Try a smaller card.`;
      return;
    }
    status.textContent = `${data.props.length}-leg paper draft · Verified hits from ${data.source_date}`;
    output.innerHTML = `<ul>${data.props.map((prop) => {
      const evidence = prop.past_hits_evidence;
      return `<li><strong>${escapeHtml(prop.player)} · ${escapeHtml(prop.direction)} ${escapeHtml(prop.line)} ${escapeHtml(prop.stat)}</strong>
        <p>${escapeHtml(prop.game)} · ${evidence.wins}/${evidence.decisions} prior games hit today's line · ${evidence.pushes} pushes excluded</p>
        <p class="subtle">Previous line ${escapeHtml(evidence.previous_line ?? "unavailable")} · final ${escapeHtml(evidence.previous_final ?? "unavailable")} · ${escapeHtml(evidence.previous_game || "matchup unavailable")}</p></li>`;
    }).join("")}</ul><p class="subtle">Kelly estimate unavailable: historical hit rates are not complete-card forecast probabilities. Analyze this draft in Entry Builder.</p>
      <button class="secondary" type="button" data-load-past-hits>Load as Paper</button>`;
    output.querySelector("[data-load-past-hits]").addEventListener("click", () => {
      if (state.entryProps.length && !window.confirm("Replace the current unsaved draft with this paper card?")) return;
      renderEntryPropsFromAnalyzed(data.props);
      $("entry-mode").value = "paper";
      $("entry-payout-type").value = "standard";
      clearEntryPayoutQuote();
      $("entry-multiplier").value = String(providerBaseMultiplier(data.platform, data.props.length) || 1);
      syncEntryActionLabels();
      state.recommendationOrigin = true;
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = "Past Hits draft loaded as paper. Review and analyze before saving.";
    });
  } catch (error) {
    status.textContent = humanErrorMessage(error, "Past Hits could not load. Try again.");
  }
}

async function loadConfirmedEntries() {
  $("confirmed-entries-list").innerHTML = `<div class="suggestion">Building confirmed entries...</div>`;
  const sport = $("confirmed-sport").value;
  const platform = $("confirmed-platform").value;
  const data = await api(`/api/entries/confirmed-suggestions?sport=${encodeURIComponent(sport)}&platform=${encodeURIComponent(platform)}`);
  $("confirmed-props-status").textContent = `${data.confirmed_count} confirmed props used for entry generation · ${data.platform} ${data.sport}`;
  $("confirmed-entries-list").innerHTML = data.suggestions.map((suggestion, index) => `
    <div class="suggestion ${gradeClass(suggestion.grade)}">
      <div class="suggestion-top">
        <span class="pill">Confirmed #${suggestion.rank} · ${suggestion.leg_count} Legs</span>
        <strong>${suggestion.grade} · ${suggestion.action}</strong>
        <span class="subtle">${suggestion.risk_tier || "Standard"} · Score ${suggestion.score}</span>
      </div>
      ${suggestionMetaRow(suggestion)}
      <p>${propPickList(suggestion.entry.props)}</p>
      ${confidenceMoveNotes(suggestion.entry.props)}
      ${releaseStatusBlock(suggestion.release_status)}
      ${suggestion.warnings.length ? `<p class="warning">${suggestion.warnings.join(" · ")}</p>` : ""}
      <div class="button-row">
        <button class="secondary" data-load-confirmed-entry="${index}">Load Confirmed Entry</button>
        <button class="secondary" data-explain-confirmed-entry="${index}">Why?</button>
      </div>
    </div>
  `).join("") || `<div class="suggestion">Not enough confirmed props to build entries for this filter.</div>`;
  document.querySelectorAll("[data-load-confirmed-entry]").forEach((button) => {
    button.addEventListener("click", () => {
      const suggestion = data.suggestions[Number(button.dataset.loadConfirmedEntry)];
      renderEntryPropsFromAnalyzed(suggestion.entry.props);
      state.recommendationOrigin = true;
      trackProductEvent("recommendation_added", "card", suggestion.snapshot_id || `confirmed-${suggestion.rank}`, { legs: suggestion.leg_count });
      $("entry-status").textContent = `Loaded confirmed ${suggestion.leg_count}-leg entry #${suggestion.rank}. Analyze/place when ready.`;
    });
  });
  document.querySelectorAll("[data-explain-confirmed-entry]").forEach((button) => {
    button.addEventListener("click", () => {
      const suggestion = data.suggestions[Number(button.dataset.explainConfirmedEntry)];
      openExplanationDrawer(suggestionExplanation(suggestion, `Confirmed Entry #${suggestion.rank}`));
    });
  });
}

async function runOptimizer(portfolioBatch = false) {
  $("optimizer-list").innerHTML = `<div class="suggestion">${portfolioBatch ? "Building five diversified cards..." : "Optimizing slips..."}</div>`;
  const [minLegs, maxLegs] = $("optimizer-legs").value.split("-").map(Number);
  const platform = $("optimizer-platform").value;
  const sport = $("optimizer-sport").value;
  const params = new URLSearchParams({
    platform,
    sport,
    min_legs: minLegs,
    max_legs: maxLegs,
    min_confidence: $("optimizer-min-confidence").value || "62",
    min_edge: $("optimizer-min-edge").value || "0",
    max_same_team: $("optimizer-max-same-team").value || "5",
    exclude_correlated: $("optimizer-exclude-correlated").checked ? "true" : "false",
    apply_feedback: $("optimizer-apply-feedback").checked ? "true" : "false",
    limit: "5",
    batch: portfolioBatch ? "true" : "false",
  });
  const data = await api(`/api/entries/optimizer?${params.toString()}`, {
    timeoutMs: sport === "All Sports" ? 60000 : 30000,
  }).catch((error) => {
    $("optimizer-list").innerHTML = `<div class="suggestion"><strong>Cards could not be generated.</strong><p>${escapeHtml(humanizeErrorText(error.message))}</p><p class="subtle">Your entries have not changed. Try one sport, fewer legs, or refresh provider lines.</p></div>`;
    return null;
  });
  if (!data) return;
  const suggestionsHtml = data.suggestions.map((suggestion, index) => `
    <div class="suggestion ${gradeClass(suggestion.grade)}">
      <div class="suggestion-top">
        <span class="pill">#${suggestion.rank} · ${suggestion.leg_count} Legs</span>
        <strong>${suggestion.grade} · ${suggestion.action}</strong>
        <span class="subtle">Score ${suggestion.score} · Value ${Number(suggestion.value_adjusted_score || suggestion.score || 0).toFixed(1)}</span>
      </div>
      ${suggestionMetaRow(suggestion)}
      ${platformValueBlock(suggestion.platform_value)}
      ${portfolioSuggestionBlock(suggestion)}
      <p>${propPickList(suggestion.entry.props)}</p>
      ${confidenceMoveNotes(suggestion.entry.props)}
      ${releaseStatusBlock(suggestion.release_status)}
      ${suggestion.warnings.length ? `<p class="warning">${suggestion.warnings.join(" · ")}</p>` : ""}
      <div class="button-row">
        <button class="secondary" data-load-optimized="${index}">Load Slip</button>
        ${(suggestion.portfolio?.replacements || []).length ? `<button class="secondary" data-load-portfolio-adjusted="${index}">Load Lower-Exposure Version</button>` : ""}
        <button class="secondary" data-explain-optimized="${index}">Why?</button>
      </div>
    </div>
  `).join("") || `<div class="suggestion"><strong>No matching cards yet.</strong><p>${data.batch?.candidates === 0 ? "No same-day provider cards are available for this selection. Refresh provider lines or check the next slate." : "Try All Sports, fewer legs, or a lower minimum confidence. Only same-day provider lines can be used."}</p></div>`;
  $("optimizer-list").innerHTML = optimizerSummaryBlock(data) + suggestionsHtml;
  loadPortfolioIntelligence().catch(() => {});
  document.querySelectorAll("[data-load-optimized]").forEach((button) => {
    button.addEventListener("click", () => {
      const suggestion = data.suggestions[Number(button.dataset.loadOptimized)];
      renderEntryPropsFromAnalyzed(suggestion.entry.props);
      state.recommendationOrigin = true;
      $("entry-status").textContent = `Loaded optimized ${suggestion.leg_count}-leg slip #${suggestion.rank}.`;
    });
  });
  document.querySelectorAll("[data-explain-optimized]").forEach((button) => {
    button.addEventListener("click", () => {
      const suggestion = data.suggestions[Number(button.dataset.explainOptimized)];
      openExplanationDrawer(suggestionExplanation(suggestion, `Optimized Slip #${suggestion.rank}`));
    });
  });
  document.querySelectorAll("[data-load-portfolio-adjusted]").forEach((button) => {
    button.addEventListener("click", () => {
      const suggestion = data.suggestions[Number(button.dataset.loadPortfolioAdjusted)];
      const props = portfolioAdjustedProps(suggestion);
      renderEntryPropsFromAnalyzed(props);
      state.recommendationOrigin = true;
      $("entry-status").textContent = `Loaded a lower-exposure ${props.length}-leg version. Analyze it to confirm current value and release checks.`;
    });
  });
}

async function loadPending() {
  const data = await api("/api/entries/pending");
  $("pending-list").innerHTML = data.entries.map((entry) => {
    const maxDnp = Math.max(0, entry.props.length - 1);
    const isPaper = entry.entry_mode === "paper";
    return `
    <div class="suggestion ${highConfidenceCard(entry) ? "high-confidence-card" : ""}">
      ${highConfidenceCard(entry) ? `<div class="high-confidence-banner">Reviewed score ${entryModelScore(entry).toFixed(1)} · ${pct(entry.card_probability)} estimated all-hit chance</div>` : ""}
      <div class="suggestion-top">
        <span class="pill">#${entry.id}</span>
        <strong>${entry.platform}</strong>
        ${isPaper ? `<span class="pill paper-pill">Paper</span>` : ""}
        <span class="subtle">${formatDateTime(entry.placed_at)}</span>
      </div>
      <div class="pending-entry-legs">${entry.props.map((prop) => `
        <div class="pending-entry-leg">${propPickText(prop)}<span class="subtle">${confidenceLabel(prop.confidence)}</span></div>
      `).join("")}</div>
      <p class="subtle">${confidenceLabel(entry.average_confidence)} average${entry.score_version === "entry-analysis-100-v1" && entryModelScore(entry) !== null ? ` · EdgeIQ score ${entryModelScore(entry).toFixed(1)}` : ""}${entry.card_probability != null ? ` · All-hit chance ${pct(entry.card_probability)}` : ""}${isPaper ? ` · Avg leg bucket ${confidenceBucketLabel(entry.average_confidence)}` : ""}${calibrationTarget(entry) ? ` · Calibration target ${escapeHtml(calibrationTarget(entry))}` : ""}</p>
      <p>${isPaper ? (entry.calibration_sample ? "Automatic calibration sample · no bankroll impact" : "Paper entry · no bankroll impact") : `${money(entry.wager)} wagered · ${Number(entry.multiplier || 1).toFixed(1)}x · ${money(entry.potential_payout)} payout`}</p>
      <div class="form-grid compact-controls">
        <input id="dnp-legs-${entry.id}" type="number" min="0" max="${maxDnp}" step="1" value="0" placeholder="DNP legs" aria-label="DNP legs for entry ${entry.id}" />
      </div>
      <div class="button-row">
        <button data-settle="${entry.id}:Win">Win</button>
        <button class="danger" data-settle="${entry.id}:Loss">Loss</button>
        <button class="secondary" data-settle="${entry.id}:Push">Push</button>
        <button class="secondary" data-settle="${entry.id}:DNP">DNP Refund</button>
      </div>
    </div>
  `;
  }).join("") || `<div class="suggestion">No pending entries.</div>`;
  document.querySelectorAll("[data-settle]").forEach((button) => {
    button.addEventListener("click", async () => {
      const [id, result] = button.dataset.settle.split(":");
      const status = $("manual-settlement-status");
      if (status) status.textContent = `Settling entry #${id}...`;
      try {
        await withButtonBusy(button, "Settling...", async () => {
          const settled = await api(`/api/entries/${id}/settle`, {
            method: "POST",
            body: JSON.stringify({
              result,
              dnp_legs: Number($(`dnp-legs-${id}`)?.value || 0),
            }),
          });
          if (status) status.textContent = `Entry #${id} settled as ${settled.result}.${settled.research_evidence_warning ? ` ${settled.research_evidence_warning}` : ""}`;
          const updates = await Promise.allSettled([loadPending(), loadDashboard(), loadPerformance()]);
          if (updates.some((update) => update.status === "rejected") && status) {
            status.textContent += " Some panels could not refresh; use Refresh to update them.";
          }
        });
      } catch (error) {
        if (status) status.textContent = humanErrorMessage(error, "Entry could not be settled. Please try again.");
      }
    });
  });
}

async function loadDnpSetting() {
  const data = await api("/api/settings/dnp");
  $("dnp-handling").value = data.mode;
}

async function saveDnpSetting() {
  const data = await api("/api/settings/dnp", {
    method: "POST",
    body: JSON.stringify({ mode: $("dnp-handling").value }),
  });
  $("auto-check-status").textContent = `DNP handling saved: ${data.mode}.`;
}

async function autoCheckEntries() {
  $("auto-check-status").textContent = "Checking pending entries...";
  const data = await api("/api/entries/auto-check", { method: "POST" });
  const estimateNote = data.estimated ? " Some entries used projection estimates." : "";
  const refresh = data.final_stats_refresh || {};
  const refreshNote = refresh.provider
    ? ` ESPN refreshed ${refresh.imported || 0} final stat rows.`
    : "";
  const errorNote = refresh.errors && refresh.errors.length
    ? ` ${refresh.errors.length} ESPN refresh issue${refresh.errors.length === 1 ? "" : "s"}.`
    : "";
  const pendingNote = data.settled === 0 ? " Waiting on matching final stats for any unsettled legs." : "";
  $("auto-check-status").textContent = `Checked ${data.checked}, settled ${data.settled}.${refreshNote}${estimateNote}${errorNote}${pendingNote}`;
  await loadPending();
  await loadDashboard();
  await loadEntryProgress({ autoCheck: false });
}

async function expediteEntries() {
  const confirmed = window.confirm("Expedite stale entries using projection estimates where final stat data is unavailable?");
  if (!confirmed) return;
  $("auto-check-status").textContent = "Expediting stale entries with estimate fallback...";
  const data = await api("/api/entries/auto-check?allow_estimates=true", { method: "POST" });
  const refresh = data.final_stats_refresh || {};
  const refreshNote = refresh.provider
    ? ` Provider refresh imported ${refresh.imported || 0} final stat rows.`
    : "";
  $("auto-check-status").textContent = `Expedited ${data.settled} of ${data.checked} entries.${refreshNote} Estimated settlements are marked as projection-based.`;
  await loadPending();
  await loadDashboard();
  await loadEntryProgress({ autoCheck: false });
  await loadBets();
  await loadPerformance();
}

async function runSync() {
  $("sync-status").textContent = "Syncing provider stats, imports, and pending entries...";
  const data = await api("/api/sync/run", { method: "POST" });
  const auto = data.auto_check || {};
  const finalFile = data.final_stats_file || {};
  const betFile = data.bet_history_file || {};
  const liveStats = data.live_stats || {};
  $("sync-status").textContent = `Sync complete: checked ${auto.checked || 0}, settled ${auto.settled || 0}, live rows ${liveStats.imported || 0}, final rows ${finalFile.imported || 0}, bet rows ${betFile.imported || 0}.`;
  await loadPending();
  await loadDashboard();
  await loadEntryProgress();
  await loadPerformance();
}

async function classifyDefaultWagers() {
  $("auto-check-status").textContent = "Classifying missing entry wagers...";
  const data = await api("/api/entries/classify-default-wagers", { method: "POST" });
  $("auto-check-status").textContent = data.updated
    ? `Classified ${data.updated} entries as ${money(data.default_wager)} default wagers.`
    : "No placed entries needed default wager classification.";
  await loadPending();
  await loadDashboard();
  await loadPerformance();
}

async function shopLines(event) {
  return window.EdgeIQBestLines.search(event);
}

function researchMatchupProjection(forecast, { prop } = {}) {
  const shadow = forecast?.features?.matchup_projection_shadow;
  if (forecast?.source !== "verified_history_distribution" || shadow?.applied_to_projection !== false
      || !Number.isFinite(shadow.base_projection)) return "";
  const hasEstimate = Number.isFinite(shadow.adjusted_projection) && Boolean(shadow.opponent)
    && Number.isInteger(shadow.games) && shadow.games > 0 && Number.isFinite(shadow.weight);
  const delta = hasEstimate ? Number((shadow.adjusted_projection - shadow.base_projection).toFixed(2)) : null;
  const heading = prop ? `${escapeHtml(prop.player)} · ${escapeHtml(prop.stat)}` : "Matchup projection comparison";
  const cardProjection = Number.isFinite(prop?.projection) && prop.projection.toFixed(2) !== shadow.base_projection.toFixed(2)
    ? ` This card uses a different projection (${prop.projection.toFixed(2)}).` : "";
  return `<section class="research-game-context">
    <h3>${heading}</h3>
    <div class="metric-strip">
      <span><strong>${shadow.base_projection.toFixed(2)}</strong><small>Selected model estimate</small></span>
      <span><strong>${hasEstimate ? shadow.adjusted_projection.toFixed(2) : "Unavailable"}</strong><small>Matchup-adjusted estimate</small></span>
      ${hasEstimate ? `<span><strong>${delta > 0 ? "+" : ""}${delta.toFixed(2)}</strong><small>Stat change</small></span>` : ""}
    </div>
    <p class="subtle">${hasEstimate
      ? `Head-to-head history against ${escapeHtml(shadow.opponent)}: ${shadow.games} verified game${shadow.games === 1 ? "" : "s"}, ${pct(shadow.weight * 100)} weight. Small samples carry less weight.`
      : shadow.opponent ? "Not enough eligible prior games for a comparison against this opponent." : "Opponent identity is unavailable."}</p>
    <p class="subtle">Research only. This comparison does not change the entry projection or confidence.${cardProjection}</p>
  </section>`;
}

function researchWorkloadEvidence(forecast) {
  const features = forecast?.features || {};
  if (forecast?.source !== "verified_history_distribution" || !features.opportunity_metric) return "";
  const workload = features.opportunity_projection || {};
  const historical = features.opportunity_walk_forward_validation || {};
  return `<div class="research-drivers">
    <h4>Workload evidence</h4>
    <p><strong>${escapeHtml(features.opportunity_metric)}</strong> · ${workload.verified
      ? `${Number(workload.games || 0)} games with recorded workload`
      : "Not enough recorded workload for a verified rate estimate."}</p>
    ${workload.verified && workload.projection != null ? `<p>Workload-based stat estimate: ${escapeHtml(workload.projection)}. This is one input, not the final projection.</p>` : ""}
    ${historical.samples > 0 && historical.mae != null ? `<p>Historical check across ${Number(historical.samples)} later games: workload estimate missed by ${escapeHtml(historical.mae)} on average${historical.recent_five_mae == null ? "" : `; the prior-five average missed by ${escapeHtml(historical.recent_five_mae)} on the same games`}. This measures stat error, not exact-line probability accuracy.</p>` : ""}
  </div>`;
}

async function loadPlayerResearch(event) {
  event.preventDefault();
  const player = $("research-context-player").value.trim();
  const stat = $("research-context-stat").value.trim();
  if (!player || !stat) return;
  $("player-research-result").classList.add("muted-card");
  $("player-research-result").textContent = "Loading player research...";
  const params = new URLSearchParams({
    stat,
    sport: $("research-context-sport").value,
    platform: $("research-context-platform").value,
  });
  if ($("research-context-line").value) params.set("line", $("research-context-line").value);
  const started = performance.now();
  let data;
  try {
    data = await api(`/api/players/${encodeURIComponent(player)}/research?${params.toString()}`);
  } catch (error) {
    $("player-research-result").textContent = humanizeCopilotText(error?.message || "Player research is temporarily unavailable. Refresh provider data and try again.");
    $("research-context-status").textContent = "Research could not finish. Check the player, stat, sport, and current provider status.";
    return;
  }
  const split = data.splits || {};
  const trend = data.trend || {};
  const distribution = data.forecast?.distribution || {};
  const verifiedDistribution = data.forecast?.source === "verified_history_distribution";
  const gameContext = data.forecast?.features?.game_intelligence;
  const sensitivity = data.projection_sensitivity || {};
  const assessment = data.season_assessment || {};
  window.EdgeIQBeta?.setAnalysisContext({
    prediction_record_id: data.prediction_record_id || null,
    player: data.player || player,
    stat: data.stat || stat,
    sport: data.sport || $("research-context-sport").value,
    platform: $("research-context-platform").value,
    line: data.line ?? null,
  });
  if (Number(gameContext?.opportunity_factor || 1) !== 1) {
    trackProductEvent("game_context_influenced_prop", "prop", `${data.player || player}|${data.stat || stat}`, {
      sport: data.sport || $("research-context-sport").value,
      adjustment_count: gameContext.adjustments.length,
      opportunity_factor: Number(gameContext.opportunity_factor),
      shadow_only: true,
    });
  }
  const bestHittingStats = data.best_hitting_stats || [];
  const selectedLine = data.line == null ? null : Number(data.line);
  const maxActual = Math.max(1, ...((data.chart || []).map((row) => Number(row.actual) || 0)), selectedLine || 0);
  $("player-research-result").classList.remove("muted-card");
  $("player-research-result").innerHTML = `
    <div class="suggestion-top">
      <div>
        <span class="pill">${escapeHtml(data.sport)}</span>
        <strong>${escapeHtml(data.player)} · ${escapeHtml(data.stat)}</strong>
      </div>
      <span class="subtle">${data.nba_points_intelligence ? `${Number(data.nba_points_intelligence.season_provenance?.regular_games || 0)} verified regular-season games` : `${Number(data.history_count || 0)} historical results`} · ${data.active_props.length} active</span>
    </div>
    <div class="button-row research-line-tests">
      ${(data.line_tests || []).map((test, index) => test ? `<button class="secondary" type="button" data-test-line="${index}">Test this line · ${escapeHtml(test.platform)} ${escapeHtml(test.direction)} ${escapeHtml(test.standard.line)}</button>` : "").join("")}
    </div>
    ${window.EdgeIQOpportunityScore?.render(data.edgeiq_score, escapeHtml) || `<p class="subtle">No scored provider opportunity is available for this research selection.</p>`}
    <section class="season-assessment">
      <div class="suggestion-top"><div><p class="eyebrow">Season Assessment</p><h3>${escapeHtml(assessment.headline || "Season evidence is still building")}</h3></div><span class="status-pill ${assessment.strength === "Strong" ? "status-positive" : "status-warning"}">${escapeHtml(assessment.strength || "Not ready")}</span></div>
      <p>${escapeHtml(assessment.summary || "Sync the selected sport to collect verified season game logs.")}</p>
      <div class="metric-strip">
        <span><strong>${assessment.verified_games ?? 0}</strong><small>Verified season games</small></span>
        <span><strong>${assessment.season_average ?? "-"}</strong><small>Season average</small></span>
        <span><strong>${assessment.last_10_average ?? "-"}</strong><small>Last 10 average</small></span>
        <span><strong>${assessment.opponent_games ?? 0}</strong><small>Games vs opponent</small></span>
        <span><strong>${assessment.opponent_average ?? "-"}</strong><small>Average vs opponent</small></span>
      </div>
    </section>
    <details class="consumer-research-section"><summary>Recent Form and Hit Rankings</summary>
    <section>
      <h3>Recorded prop results</h3>
      ${(data.prop_win_history || []).map((row) => `<p><span class="status-pill">${escapeHtml(row.direction)} · ${escapeHtml(row.label)}</span><br><span class="subtle">At this exact line: ${Number(row.exact_line_wins || 0)} wins, ${Number(row.exact_line_losses || 0)} losses</span></p>`).join("") || `<p class="subtle">No verified settled lines recorded for this player and stat yet.</p>`}
      <p class="subtle">Includes winning legs from losing entries. Recent recorded lines may differ from today's line; past wins do not predict the next result.</p>
    </section>
    <section class="best-hitting-stats">
      <div class="section-heading compact-heading">
        <div><p class="eyebrow">Best-Hitting Stats</p><h3>Strongest current lines for this player</h3></div>
        <span class="status-pill ${bestHittingStats.length ? "status-positive" : "status-warning"}">${bestHittingStats.length} compared</span>
      </div>
      <p class="subtle">Ranked by verified season results against each currently available standard line. Recent form and sample size are shown separately so a small hot streak is not mistaken for a proven edge.</p>
      <div class="hit-stat-ranking">
        ${window.EdgeIQPlayerHitRankings?.render(bestHittingStats, { escapeHtml, pct }) || `<p class="subtle">No other active stats have enough verified season games to compare yet.</p>`}
      </div>
    </section>
    <div class="stats-grid" style="margin-top:14px">
      ${researchSplitCard("Last 5", split.last_5)}
      ${researchSplitCard("Last 10", split.last_10)}
      ${researchSplitCard("Last 15", split.last_15)}
      ${researchSplitCard("Last 20", split.last_20)}
      ${researchSplitCard("Season", split.season)}
      ${researchSplitCard("Home", split.home)}
      ${researchSplitCard("Away", split.away)}
      ${researchSplitCard("Starter", split.starter)}
      ${researchSplitCard("Bench", split.bench)}
      ${researchSplitCard(data.opponent ? `vs ${data.opponent}` : "Opponent", split.opponent)}
      <div class="stat-card"><div class="stat-value">${data.line ?? "-"}</div><div class="stat-label">Research Line</div></div>
      <div class="stat-card"><div class="stat-value">${trend.delta > 0 ? "+" : ""}${Number(trend.delta || 0).toFixed(1)}</div><div class="stat-label">Recent Trend</div></div>
      <div class="stat-card"><div class="stat-value">${pct(trend.consistency_score || 0)}</div><div class="stat-label">Consistency</div></div>
    </div>
    </details>
    <details class="consumer-research-section"><summary>Projection and Uncertainty</summary>
    <section class="research-distribution">
      <div class="section-heading compact-heading">
        <div><p class="eyebrow">Projection Distribution</p><h3>Range, not just one number</h3></div>
        <span class="status-pill ${!verifiedDistribution || distribution.uncertainty_level === "High" ? "status-warning" : "status-positive"}">${verifiedDistribution ? `${escapeHtml(distribution.uncertainty_level || "Unknown")} uncertainty` : "Forecast unavailable"}</span>
      </div>
      ${!verifiedDistribution ? `<p class="subtle">An independent ${escapeHtml(data.stat)} projection is unavailable. The entered line is a market reference, not an EdgeIQ forecast. Historical results remain separate from future probability.</p>` : `<div class="metric-strip research-distribution-metrics">
        <span><strong>${distribution.expected_result ?? "-"}</strong><small>Expected</small></span>
        <span><strong>${distribution.median ?? "-"}</strong><small>Historical median</small></span>
        <span><strong>${distribution.percentile_25 ?? "-"}–${distribution.percentile_75 ?? "-"}</strong><small>Historical middle 50%</small></span>
        <span><strong>${distribution.floor ?? "-"}–${distribution.ceiling ?? "-"}</strong><small>Historical 10th–90th</small></span>
        <span><strong>${distribution.probability_over_exact_line == null ? "Unavailable" : pct(distribution.probability_over_exact_line)}</strong><small>Exact-line Over</small></span>
        <span><strong>${distribution.expected_minutes ?? distribution.expected_opportunities ?? "-"}</strong><small>Minutes / Chances</small></span>
      </div><p class="subtle">Observed ranges describe past games; they are not calibrated prediction intervals.</p>`}
      ${!verifiedDistribution ? "" : `<div class="sensitivity-grid">
        ${(sensitivity.scenarios || []).map((scenario) => `<span><strong>${scenario.line}</strong><small>${pct(scenario.probability)} ${escapeHtml(data.recommendation?.direction || "Over")}</small></span>`).join("")}
      </div>`}
      <div class="research-drivers"><h4>Why this number?</h4><ul>
        ${(sensitivity.drivers || []).slice(0, 5).map((driver) => `<li>${escapeHtml(driver)}</li>`).join("") || `<li>Verified minutes, role, and matchup adjustments are not available for this projection.</li>`}
      </ul></div>
      ${researchWorkloadEvidence(data.forecast)}
    </section>
    </details>
    <details class="consumer-research-section"><summary>Matchup and Game Context</summary>
    ${researchMatchupProjection(data.forecast) || `<p class="subtle">${!data.history_count
      ? "No verified game history for this player and stat. Check the sport and stat or sync season data."
      : selectedLine == null ? "Select an exact line to compare projections."
      : "No verified head-to-head comparison for this player, stat and opponent."}</p>`}
    ${window.EdgeIQGames?.propContextMarkup(
      gameContext,
      data.forecast?.projection,
      data.forecast?.features?.game_aware_shadow_projection,
    ) || `<p class="subtle">No matching game prediction is linked to this offer. Check Games for the matchup and start time.</p>`}
    </details>
    <details class="consumer-research-section"><summary>Game Logs</summary>
    <p class="subtle">${selectedLine == null ? "Add an exact line to compare these final results." : `Selected line: ${selectedLine}. The vertical marker shows that line; bars show recorded finals.`}</p>
    <div class="player-research-bars">
      ${(data.chart || []).map((row) => `
        <div class="research-bar-row">
          <span>${escapeHtml(row.game || row.game_date || "Tracked game")}</span>
          <div class="research-bar research-game-log-bar"><i style="width:${Math.min(100, ((Number(row.actual) || 0) / maxActual) * 100)}%"></i>${selectedLine == null ? "" : `<b class="research-line-marker" style="left:${Math.min(100, (selectedLine / maxActual) * 100)}%" aria-hidden="true"></b>`}</div>
          <strong>${Number(row.actual).toFixed(1)}</strong>
          <span class="${selectedLine == null ? "subtle" : Number(row.actual) > selectedLine ? "positive" : "negative"}">${selectedLine == null ? "Line needed" : Number(row.actual) > selectedLine ? "Above line" : Number(row.actual) < selectedLine ? "Below line" : "On line"}</span>
        </div>
      `).join("") || `<p class="subtle">No final-stat chart data yet.</p>`}
    </div>
    </details>
    <details class="consumer-research-section" ${data.line_tests?.some(Boolean) ? "open" : ""}><summary>Market and Recorded Lines</summary>
    <div class="research-market-lines">
      ${(data.market_lines || []).map((row, index) => `
        <span>
          <strong>${escapeHtml(row.platform)}</strong>
          ${escapeHtml(row.direction || "Over")} ${row.line}
          <small>${escapeHtml(humanizeCopilotText(row.offer_type || "standard"))} · ${row.confidence == null ? "Probability unavailable" : pct(row.confidence)}</small>
          ${data.line_tests?.[index] ? `<button class="secondary" type="button" data-test-line="${index}">Test this line</button>` : ""}
        </span>
      `).join("") || `<p class="subtle">No active market lines found.</p>`}
    </div>
    ${(data.closing_lines || []).length ? `<p class="subtle">Recent recorded lines: ${(data.closing_lines || []).slice(0, 6).map((row) => Number(row.line).toFixed(1)).join(" → ")}</p>` : `<p class="subtle">Historical closing lines are not available for this exact market yet.</p>`}
    </details>
    <details class="consumer-research-section"><summary>Evidence and Limitations</summary>
    <ul>${(data.evidence_citations || []).map((row) => `<li>${escapeHtml(row.source || "Unknown source")} · ${row.fresh ? "Current" : "Expired"} · ${escapeHtml(formatDateTime(row.captured_at))}</li>`).join("") || `<li>No timestamped evidence is available yet.</li>`}</ul>
    ${(data.teammate_splits || []).map((row) => `<p class="subtle">With ${escapeHtml(row.teammate)}: ${pct(row.with.hit_rate || 0)} · Without: ${pct(row.without.hit_rate || 0)}</p>`).join("") || `<p class="subtle">With/without teammate splits will appear when lineup participation history is available.</p>`}
    ${data.recommendation ? `<p>Best active look: ${data.recommendation.platform} ${directionBadge(data.recommendation.direction || "Over")} ${data.recommendation.line} · confidence ${pct(data.recommendation.confidence)}</p>` : ""}
    ${(data.notes || []).map((note) => `<p class="subtle">${escapeHtml(humanizeCopilotText(note))}</p>`).join("")}
    </details>
  `;
  const historyLabel = data.nba_points_intelligence
    ? `${Number(data.nba_points_intelligence.season_provenance?.regular_games || 0)} verified NBA regular-season games`
    : `${Number(data.history_count || 0)} historical results`;
  $("player-research-result").querySelectorAll("[data-test-line]").forEach(button => {
    button.addEventListener("click", () => {
      try {
        sessionStorage.setItem("edgeiq.simlab.line", JSON.stringify(data.line_tests[Number(button.dataset.testLine)]));
        location.assign("/static/simlab.html?line=research");
      } catch {
        $("research-context-status").textContent = "Could not open the comparison. Allow session storage and retry.";
      }
    });
  });
  $("research-context-status").textContent = `Research ready in ${((performance.now() - started) / 1000).toFixed(1)}s · ${historyLabel} · ${Number(data.active_props?.length || 0)} current standard offer${Number(data.active_props?.length || 0) === 1 ? "" : "s"}.`;
  window.EdgeIQPlayerWorkspace?.mount($("player-research-result"), data, { escapeHtml, pct, formatDateTime, api });
  $("player-research-result").scrollIntoView({ behavior: "smooth", block: "start" });
}

function researchSplitCard(label, split = {}) {
  return `
    <div class="stat-card">
      <div class="stat-value">${split.hit_rate === null || split.hit_rate === undefined ? "-" : pct(split.hit_rate)}</div>
      <div class="stat-label">${label} · ${escapeHtml(split.direction || "Over")} · ${split.sample || 0} games · avg ${split.average ?? "-"}</div>
    </div>
  `;
}

async function loadSharpConsensus(event) {
  event.preventDefault();
  const player = $("consensus-player").value.trim();
  const stat = $("consensus-stat").value.trim();
  if (!player || !stat) return;
  $("sharp-consensus-result").classList.add("muted-card");
  $("sharp-consensus-result").textContent = "Checking consensus...";
  const params = new URLSearchParams({
    player,
    stat,
    sport: $("consensus-sport").value,
    platform: $("consensus-platform").value,
  });
  if ($("consensus-over-odds").value) params.set("over_odds", $("consensus-over-odds").value);
  if ($("consensus-under-odds").value) params.set("under_odds", $("consensus-under-odds").value);
  const data = await api(`/api/market/sharp-consensus?${params.toString()}`);
  $("sharp-consensus-result").classList.remove("muted-card");
  if (!data.available) {
    $("sharp-consensus-result").innerHTML = `<h2>No active market</h2><p>${data.message || "No matching provider lines found."}</p>`;
    return;
  }
  $("sharp-consensus-result").innerHTML = `
    <div class="suggestion-top">
      <div>
        <span class="pill">${data.confidence} consensus</span>
        <strong>${data.player} · ${data.stat}</strong>
      </div>
      <span class="subtle">${data.platform_count} platforms</span>
    </div>
    <div class="stats-grid" style="margin-top:14px">
      <div class="stat-card"><div class="stat-value">${data.fair_line}</div><div class="stat-label">Fair Line</div></div>
      <div class="stat-card"><div class="stat-value">${data.market_width}</div><div class="stat-label">Market Width</div></div>
      <div class="stat-card"><div class="stat-value">${data.best_over.platform}</div><div class="stat-label">Best Over ${data.best_over.line}</div></div>
      <div class="stat-card"><div class="stat-value">${data.best_under.platform}</div><div class="stat-label">Best Under ${data.best_under.line}</div></div>
    </div>
    ${data.no_vig ? `<p>No-vig: Over ${pct(data.no_vig.over_probability)} (${data.no_vig.over_fair_odds}) · Under ${pct(data.no_vig.under_probability)} (${data.no_vig.under_fair_odds}) · ${escapeHtml(data.no_vig_source || "Supplied odds")}</p>` : ""}
    ${(data.notes || []).map((note) => `<p class="subtle">${escapeHtml(note)}</p>`).join("")}
  `;
}

async function calculateHedge(event) {
  event.preventDefault();
  const payload = {
    original_odds: Number($("hedge-original-odds").value),
    hedge_odds: Number($("hedge-odds").value),
    original_stake: Number($("hedge-stake").value),
    target: $("hedge-target").value,
  };
  const data = await api("/api/market/hedge-calculator", { method: "POST", body: JSON.stringify(payload) });
  $("hedge-result").classList.remove("muted-card");
  $("hedge-result").innerHTML = calculatorResultHtml(`Hedge ${money(data.hedge_stake)}`, data);
}

async function calculateMiddle(event) {
  event.preventDefault();
  const payload = {
    over_line: Number($("middle-over-line").value),
    under_line: Number($("middle-under-line").value),
    over_odds: Number($("middle-over-odds").value || -110),
    under_odds: Number($("middle-under-odds").value || -110),
    over_stake: Number($("middle-over-stake").value || 0),
    under_stake: Number($("middle-under-stake").value || 0),
  };
  const data = await api("/api/market/middle-calculator", { method: "POST", body: JSON.stringify(payload) });
  $("middle-result").classList.remove("muted-card");
  const zone = data.middle_available ? `${data.middle_zone.from} to ${data.middle_zone.to}` : "No middle";
  $("middle-result").innerHTML = calculatorResultHtml(zone, data);
}

function calculatorResultHtml(title, data) {
  return `
    <h2>${title}</h2>
    <div class="stats-grid" style="margin-top:14px">
      ${(data.outcomes || []).map((outcome) => `
        <div class="stat-card">
          <div class="stat-value">${outcome.profit === null ? "-" : money(outcome.profit)}</div>
          <div class="stat-label">${escapeHtml(outcome.label)}</div>
        </div>
      `).join("")}
    </div>
    <p class="subtle">${escapeHtml(data.note || "")}</p>
  `;
}

async function runEvScanner(event) {
  event.preventDefault();
  $("ev-scanner-result").classList.add("muted-card");
  $("ev-scanner-result").textContent = "Scanning the board...";
  const params = new URLSearchParams({
    platform: $("scan-platform").value,
    sport: $("scan-sport").value,
    line_only: "true",
    limit: "25",
  });
  const data = await api(`/api/market/ev-scanner?${params.toString()}`);
  $("ev-scanner-result").classList.remove("muted-card");
  const props = data.props.filter(p => $("scan-min-ev").value !== "1" || p.line_advantage > 0);
  $("ev-scanner-result").innerHTML = `<p class="subtle">Line advantage compares the same pick across providers. It is not a payout estimate. For PrizePicks or Underdog, enter the exact card payout in Entry Builder to see estimated card EV.</p>` + props.map((prop, index) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <span class="pill">${prop.line_advantage == null ? "No comparable line" : `Line advantage: ${prop.line_advantage > 0 ? "+" : ""}${prop.line_advantage}`}</span>
        <strong>${escapeHtml(prop.player)}</strong>
        <span class="subtle">${escapeHtml(prop.platform)}</span>
      </div>
      <p>${escapeHtml(prop.sport)} · ${directionBadge(prop.direction || "Over")} ${escapeHtml(prop.stat)} ${escapeHtml(String(prop.line))} · Projection ${escapeHtml(String(prop.projection))} · Adjusted hit ${pct(prop.estimated_probability)}</p>
      ${prop.probability_adjustment ? `<p class="subtle">${escapeHtml(prop.probability_adjustment)}</p>` : ""}
      ${dataStrengthBadges([prop])}
      ${prop.comparison_platform ? `<p class="subtle">Compared with ${escapeHtml(prop.comparison_platform)} at ${escapeHtml(String(prop.comparison_line))}.</p>` : ""}
      <details><summary>Standalone sportsbook bet only</summary>
        <label>Posted American odds <input type="number" step="1" data-standalone-odds="${index}" placeholder="Example: -110"></label>
        <p class="subtle" role="status">Enter the odds for this exact pick, not a pick’em payout.</p>
      </details>
      <button class="secondary" data-load-scan-prop="${index}">Add Prop</button>
    </div>
  `).join("") + (props.length ? "" : `<div class="suggestion">No matching lines. Try another sport or show all lines.</div>`);
  $("ev-scanner-result").querySelectorAll("[data-standalone-odds]").forEach(input => {
    input.addEventListener("input", () => {
      const odds = input.valueAsNumber;
      const output = input.closest("details").querySelector("[role=status]");
      if (!Number.isInteger(odds) || Math.abs(odds) < 100) {
        output.textContent = "Enter American odds of −100 or lower, or +100 or higher.";
        return;
      }
      const payout = 1 + (odds > 0 ? odds / 100 : 100 / -odds);
      const ev = props[Number(input.dataset.standaloneOdds)].estimated_probability * payout - 100;
      output.textContent = `Estimated standalone EV: ${ev > 0 ? "+" : ""}${ev.toFixed(2)}%. Break-even hit rate: ${(100 / payout).toFixed(1)}%. Based on your entered odds.`;
    });
  });
  document.querySelectorAll("[data-load-scan-prop]").forEach((button) => {
    button.addEventListener("click", () => addFeedProp({
      ...props[Number(button.dataset.loadScanProp)],
      league: props[Number(button.dataset.loadScanProp)].sport,
    }));
  });
}

async function loadClvReport() {
  const data = await api("/api/market/clv");
  $("clv-result").classList.remove("muted-card");
  $("clv-result").innerHTML = `
    <div class="stats-grid" style="margin-top:0">
      <div class="stat-card"><div class="stat-value">${Number(data.average_clv).toFixed(2)}</div><div class="stat-label">Avg CLV</div></div>
      <div class="stat-card"><div class="stat-value">${pct(data.positive_clv_rate)}</div><div class="stat-label">Positive CLV</div></div>
      <div class="stat-card"><div class="stat-value">${data.tracked_legs}</div><div class="stat-label">Tracked Legs</div></div>
      <div class="stat-card"><div class="stat-value">${data.quarantined_legs || 0}</div><div class="stat-label">Legacy Excluded</div></div>
    </div>
    ${data.entries.slice(0, 8).map((entry) => `
      <div class="suggestion compact-suggestion">
        <div class="suggestion-top">
          <strong>Entry #${entry.id}</strong>
          <span class="subtle">${entry.status} ${entry.result || ""}</span>
        </div>
        <p>${entry.legs.some((leg) => leg.clv != null)
          ? `Avg CLV ${Number(entry.average_clv).toFixed(2)} · ${entry.positive_legs}/${entry.legs.filter((leg) => leg.clv != null).length} positive verified legs`
          : "CLV unavailable: this legacy entry lacks exact market provenance."}</p>
      </div>
    `).join("") || `<div class="suggestion">No CLV data yet.</div>`}
  `;
}

async function loadGradingReport() {
  if (!$("grading-report-list")) return;
  const data = await api("/api/entries/grading-report?compact=true");
  const summary = data.summary || {};
  const pending = data.pending || [];
  const needsAttention = (entry) => entry.ready_to_settle || Number(entry.overdue_legs) > 0 ||
    (entry.legs || []).some((leg) => ["time_unknown", "manual_review"].includes(leg.timeline_status));
  const renderGroup = (label, entries) => `<section class="ledger-status-group"><h3>${label} <small>${entries.length}</small></h3>
    ${entries.map((entry) => `<details class="ledger-entry-details">
      <summary>Entry #${Number(entry.id)} · ${escapeHtml(entry.ready_to_settle ? "Ready to settle" : entry.timeline_label || "Awaiting results")}</summary>
      ${Number(entry.overdue_legs) > 0 ? `<p>${Number(entry.overdue_legs)} overdue for final stats.</p>` : ""}
      <ul>${(entry.legs || []).map((leg) => `<li>${escapeHtml(leg.player || "Player")}: ${escapeHtml(leg.settlement_note || leg.timeline_label || "Pending")}${leg.next_retry_at ? ` · Next check around ${escapeHtml(formatDateTime(leg.next_retry_at))}` : ""}</li>`).join("")}</ul>
    </details>`).join("") || "<p class='subtle'>No entries in this group.</p>"}</section>`;
  $("grading-report-status").textContent = `${summary.pending_entries || 0} pending · ${summary.unknown_legs || 0} unknown legs · ${pct(summary.verification_rate || 0)} verified`;
  $("grading-report-list").innerHTML = `
    <div class="stats-grid">
      <div class="stat-card"><div class="stat-value">${summary.pending_entries || 0}</div><div class="stat-label">Pending</div></div>
      <div class="stat-card"><div class="stat-value">${summary.unknown_legs || 0}</div><div class="stat-label">Unknown Legs</div></div>
      <div class="stat-card"><div class="stat-value">${summary.clv_available === false ? "—" : pct(summary.positive_clv_rate || 0)}</div><div class="stat-label">Positive CLV</div></div>
      <div class="stat-card"><div class="stat-value">${summary.clv_available === false ? "—" : Number(summary.average_clv || 0).toFixed(2)}</div><div class="stat-label">Avg CLV</div></div>
      <div class="stat-card"><div class="stat-value">${summary.clv_available === false ? "—" : Number(summary.quarantined_clv_legs || 0)}</div><div class="stat-label">Legacy CLV Excluded</div></div>
    </div>
    ${summary.clv_available === false ? '<p class="subtle">No recent CLV calculation. Open the CLV Report in Research to load it.</p>' : ""}
    ${(data.next_actions || []).map((action) => `<p class="subtle">${escapeHtml(action)}</p>`).join("")}
    ${renderGroup("Needs Attention", pending.filter(needsAttention))}
    ${renderGroup("Waiting", pending.filter((entry) => !needsAttention(entry)))}
    ${(data.settled_awaiting_verification || []).length ? `<section class="ledger-status-group"><h3>Card settled · legs awaiting verification</h3>
      ${data.settled_awaiting_verification.map((card) => `<details class="ledger-entry-details">
        <summary>Entry #${Number(card.id)} · ${escapeHtml(card.result)} · ${card.legs.length} unresolved</summary>
        <ul>${card.legs.map((leg) => `<li>${escapeHtml(leg.player)}: ${escapeHtml(leg.message)}${leg.next_retry_at ? ` · Next check around ${escapeHtml(formatDateTime(leg.next_retry_at))}` : ""}</li>`).join("")}</ul>
      </details>`).join("")}</section>` : ""}
    ${Number(summary.pending_entries) > pending.length ? `<p class="subtle">Showing ${pending.length} of ${Number(summary.pending_entries)} pending entries.</p>` : ""}
  `;
}

async function loadSettlementAudit() {
  if (!$("settlement-audit-list")) return;
  const data = await api("/api/entries/settlement-audit?limit=150");
  const integrity = data.integrity || {};
  const integrityWarning = $("settlement-integrity-warning");
  if (integrityWarning) {
    const affected = Number(integrity.affected_entries || 0);
    integrityWarning.hidden = !affected;
    integrityWarning.innerHTML = affected ? `
      <strong>${affected} settled entr${affected === 1 ? "y needs" : "ies need"} result review</strong>
      <p>Stored card results and leg evidence do not fully agree. No result or payout was changed automatically.</p>
      <p>${Number(integrity.counts?.all_win_recorded_loss || 0)} all-win cards recorded as losses · ${Number(integrity.counts?.win_contains_loss || 0)} standard wins with losing legs · ${Number(integrity.counts?.settled_with_unresolved_leg || 0)} settled cards with unresolved legs</p>
      <details><summary>Review all ${affected} entries</summary>
        <div class="settlement-integrity-entries">${(integrity.entries || integrity.examples || []).map((entry) => `
          <details class="settlement-integrity-entry">
            <summary>#${Number(entry.entry_id)} · ${escapeHtml(entry.entry_mode === "real" ? "Paid" : "Paper")} · recorded ${escapeHtml(entry.result || "unknown")} · ${Number(entry.wins || 0)} won, ${Number(entry.losses || 0)} lost, ${Number(entry.unresolved || 0)} unresolved</summary>
            <p>${(entry.reasons || []).map((reason) => escapeHtml({
              all_win_recorded_loss: "All stored legs won, but the card says loss.",
              win_contains_loss: "A standard-payout card says win despite a losing leg.",
              settled_with_unresolved_leg: "The card settled before every leg was verified."
            }[reason] || reason)).join(" ")}</p>
            <ul>${(entry.leg_details || []).map((leg) => `<li>
              <strong>${escapeHtml(leg.player)} · ${escapeHtml(leg.stat)}</strong>
              ${escapeHtml(leg.direction)} ${leg.line == null ? "?" : escapeHtml(String(leg.line))}
              · ${escapeHtml(leg.result)}${leg.actual == null ? "" : ` (${escapeHtml(String(leg.actual))})`}
              · ${escapeHtml(leg.game || "Game unknown")}${leg.game_time ? ` · ${escapeHtml(leg.game_time)}` : ""}
              · ${escapeHtml(leg.source || "Source unavailable")}
            </li>`).join("")}</ul>
          </details>`).join("")}</div>
      </details>
    ` : "";
  }
  $("settlement-audit-status").textContent = `${data.verified || 0} verified · ${data.scheduled || 0} scheduled · ${data.waiting || 0} waiting · ${data.blocked || 0} currently blocked · ${data.historical_review || 0} historical review`;
  $("settlement-audit-list").innerHTML = `
    <div class="stats-grid">
      <div class="stat-card"><div class="stat-value">${data.verified || 0}</div><div class="stat-label">Verified</div></div>
      <div class="stat-card"><div class="stat-value">${data.scheduled || 0}</div><div class="stat-label">Scheduled</div></div>
      <div class="stat-card"><div class="stat-value">${data.waiting || 0}</div><div class="stat-label">Automatic Retry</div></div>
      <div class="stat-card"><div class="stat-value">${data.blocked || 0}</div><div class="stat-label">Currently Blocked</div></div>
      <div class="stat-card"><div class="stat-value">${data.historical_review || 0}</div><div class="stat-label">Historical Review</div></div>
    </div>
    ${(data.items || []).slice(0, 30).map((item) => `
      <div class="suggestion compact-suggestion settlement-diagnostic insight-${item.status === "verified" ? "positive" : item.status === "scheduled" ? "neutral" : "warning"}">
        <div class="suggestion-top">
          <strong>Entry #${item.entry_id} · ${escapeHtml(item.requested_player || "Unknown player")}</strong>
          <span class="pill">${escapeHtml(item.status || "waiting")}</span>
        </div>
        ${item.scope === "historical" ? `<p class="subtle">Historical record · entry ${escapeHtml(item.entry_status || "archived")}</p>` : ""}
        <p>${escapeHtml(item.details?.stat || "Stat")} ${item.details?.line ?? ""} · ${escapeHtml(item.result || "Pending")} ${item.actual == null ? "" : `· Final ${item.actual}`}</p>
        ${item.status !== "verified" ? `<p class="human-error"><strong>Blocking reason:</strong> ${escapeHtml(item.blocking_reason || item.message || "Waiting for verified final data.")}</p>
        <p class="subtle"><strong>Retry:</strong> ${item.retry_state?.active && item.retry_state?.due ? "Due now" : item.retry_state?.active && item.next_retry_at ? escapeHtml(formatDateTime(item.next_retry_at)) : escapeHtml(item.retry_state?.label || "No automatic retry scheduled")}</p>` : ""}
        <p class="subtle">${escapeHtml(item.provider || "Provider pending")} · checked ${Number(item.attempt_count || 0)} times · Match confidence ${Number(item.match_confidence || 0)}%</p>
        <div class="settlement-checks">
          ${Object.values(item.match_checks || {}).map((check) => `<span class="check-${escapeHtml(check.status || "missing")}">${escapeHtml(check.label || "Evidence pending")}</span>`).join("")}
        </div>
        <div class="provider-attempt-list">
          ${(item.provider_attempts || []).map((attempt) => `
            <span><strong>${escapeHtml(attempt.provider || "Provider")}</strong><small>${Number(attempt.attempts || 0)} attempt${Number(attempt.attempts || 0) === 1 ? "" : "s"} · ${escapeHtml(String(attempt.last_status || "not tried").replaceAll("_", " "))}</small></span>
          `).join("") || `<span><strong>Provider pending</strong><small>No attempt recorded</small></span>`}
        </div>
        ${item.matched_player ? `<p class="subtle">Matched ${escapeHtml(item.matched_player)} · ${escapeHtml(item.matched_game || "game unavailable")}</p>` : ""}
        <div class="settlement-resolution">
          <div><strong>${escapeHtml(item.resolution_action?.label || "Review leg")}</strong><small>${escapeHtml(item.resolution_action?.description || "Confirm the saved player, game, and stat.")}</small></div>
          ${item.resolution_action?.code === "recheck" ? `<button class="secondary compact-button recheck-final-stats" type="button">Recheck</button>` : ""}
        </div>
      </div>
    `).join("") || `<div class="suggestion">No settlement attempts have been recorded yet. Recheck final stats to populate the audit.</div>`}
  `;
  $("settlement-audit-list").querySelectorAll(".recheck-final-stats").forEach((button) => {
    button.addEventListener("click", () => withButtonBusy(button, "Checking...", recheckFinalStats));
  });
}

async function loadLossProtection() {
  if (!$("entry-loss-protection")) return;
  const data = await api("/api/loss-protection");
  const metrics = data.metrics || {};
  const active = Boolean(data.active);
  const enabled = data.enabled !== false;
  const toggleLabel = data.forced && active && !enabled ? "Auto warning" : enabled ? "On" : "Off";
  $("entry-loss-protection").classList.remove("muted-card");
  $("entry-loss-protection").classList.toggle("protection-active", active);
  $("entry-loss-protection").classList.toggle("protection-clear", !active);
  $("entry-loss-protection").innerHTML = `
    <details class="protection-disclosure">
      <summary>
        <div><span class="status-dot ${active ? "status-dot-warning" : "status-dot-ready"}" aria-hidden="true"></span><strong>${escapeHtml(data.label || "Paid Entries Enabled")}</strong><small>${escapeHtml((data.reasons || [])[0] || "Recovery checks are clear.")}</small></div>
      <label class="toggle-control" title="Turn Loss Protection enforcement on or off">
        <input id="loss-protection-toggle" type="checkbox" ${enabled ? "checked" : ""} />
        <span class="toggle-track" aria-hidden="true"></span>
        <span>${toggleLabel}</span>
      </label>
      </summary>
      <div class="protection-detail-body">
        ${!enabled && data.triggered ? `<p class="warning">Current performance would activate protection if you turn it back on.</p>` : ""}
        <div class="briefing-metric-row compact-metrics">
          <span>Month ${money(metrics.monthly_profit || 0)}</span>
          <span>ROI ${pct(metrics.roi || 0)}</span>
          <span>CLV ${Number(metrics.average_clv || 0).toFixed(2)}</span>
          <span>${Number(metrics.positive_clv_rate || 0).toFixed(0)}% +CLV</span>
        </div>
        ${(data.paid_rules || []).slice(0, active ? 3 : 1).map((rule) => `<p class="subtle">${escapeHtml(rule)}</p>`).join("")}
      </div>
    </details>
  `;
  $("loss-protection-toggle").addEventListener("change", async (event) => {
    const nextEnabled = Boolean(event.target.checked);
    event.target.disabled = true;
    $("entry-status").textContent = `${nextEnabled ? "Turning on" : "Turning off"} Loss Protection...`;
    try {
      const updated = await api("/api/loss-protection", {
        method: "POST",
        body: JSON.stringify({ enabled: nextEnabled }),
      });
      $("entry-status").textContent = updated.active
        ? "Loss Protection is active. EdgeIQ will warn against paid entries, but user-selected paid entries can still be tracked after confirmation."
        : updated.enabled
          ? "Loss Protection is on and monitoring performance."
          : "Loss Protection is off. Standard bankroll and provider checks still apply.";
      await Promise.allSettled([loadLossProtection(), loadCommandCenter()]);
    } catch (error) {
      event.target.checked = !nextEnabled;
      event.target.disabled = false;
      $("entry-status").textContent = humanizeErrorText(error.message);
    }
  });
}

async function loadLossReview() {
  if (!$("loss-review-list")) return;
  const data = await api("/api/analytics/loss-review");
  const summary = data.summary || {};
  const profiles = data.profiles || {};
  const wins = profiles.wins || {};
  const losses = profiles.losses || {};
  $("loss-review-status").textContent = `${summary.wins_reviewed || 0} wins vs ${summary.losses_reviewed || 0} losses · verified finals only`;
  $("loss-review-list").innerHTML = `
    <div class="coaching-card">
      <div>
        <span class="pill">Outcome Learning</span>
        <strong>${data.model_feedback?.active ? "Verified segments are informing confidence" : "Building a trustworthy learning sample"}</strong>
        <p>${escapeHtml(data.model_feedback?.message || "Only verified final stats influence recommendation confidence.")}</p>
      </div>
      <button class="secondary" type="button" data-view-shortcut="entries">Build Safer Entry</button>
    </div>
    <div class="comparison-grid">
      ${outcomeProfileCard("Winning Entries", wins, "positive")}
      ${outcomeProfileCard("Losing Entries", losses, "danger")}
    </div>
    <div class="analysis-card">
      <strong>What separates them</strong>
      ${(data.insights || []).map((insight) => `<p>${escapeHtml(insight)}</p>`).join("")}
      ${summary.excluded_unverified ? `<p class="subtle">${summary.excluded_unverified} unverified settled entries were excluded from learning.</p>` : ""}
    </div>
    <div class="suggestion-list">
      ${(data.learning_segments || []).slice(0, 8).map((segment) => `
        <div class="suggestion compact-suggestion">
          <div class="suggestion-top">
            <strong>${escapeHtml(segment.dimension)} · ${escapeHtml(segment.name)}</strong>
            <span class="pill ${segment.model_eligible ? "status-verified" : ""}">${segment.model_eligible ? "Learning active" : "Tracking"}</span>
          </div>
          <p>${segment.wins}-${segment.losses} verified legs · ${pct(segment.hit_rate)} hit rate · ${pct(segment.avg_confidence)} expected · ${Number(segment.calibration_gap || 0).toFixed(1)} pt gap</p>
        </div>
      `).join("") || `<div class="suggestion">No segment has five verified decisions yet.</div>`}
    </div>
    ${(data.entries || []).map((entry) => `
      <div class="suggestion compact-suggestion ${entry.result === "Win" ? "positive" : "danger"}">
        <div class="suggestion-top">
          <strong>${escapeHtml(entry.result)} #${entry.id} · ${entry.leg_count} legs</strong>
          <span class="subtle">${escapeHtml(entry.platform || "")} · ${formatDateTime(entry.placed_at)}</span>
        </div>
        <div class="pill-row">${(entry.reasons || []).map((reason) => `<span class="pill">${escapeHtml(reason)}</span>`).join("")}</div>
        <div class="mini-leg-list">
          ${(entry.legs || []).map((leg) => `
            <span>${escapeHtml(leg.player)} ${escapeHtml(leg.direction || "Over")} ${escapeHtml(leg.stat || "")} ${escapeHtml(leg.line ?? "")} · ${escapeHtml(leg.result || "Unknown")} · ${escapeHtml(leg.source || "")}</span>
          `).join("")}
        </div>
      </div>
    `).join("") || `<div class="suggestion">No fully verified winning or losing entries to compare yet.</div>`}
  `;
  document.querySelectorAll("#loss-review-list [data-view-shortcut]").forEach((button) => {
    button.addEventListener("click", () => setView(button.dataset.viewShortcut));
  });
}

function outcomeProfileCard(title, profile, tone) {
  return `
    <div class="suggestion ${tone}">
      <div class="suggestion-top"><strong>${escapeHtml(title)}</strong><span class="subtle">${profile.entries || 0} entries</span></div>
      <div class="metric-strip">
        <span><strong>${Number(profile.avg_legs || 0).toFixed(1)}</strong><small>Avg Legs</small></span>
        <span><strong>${pct(profile.avg_confidence || 0)}</strong><small>Confidence</small></span>
        <span><strong>${pct(profile.provider_backed_pct || 0)}</strong><small>Provider Backed</small></span>
        <span><strong>${pct(profile.positive_clv_pct || 0)}</strong><small>Positive CLV</small></span>
      </div>
    </div>
  `;
}

function lossCoachHeadline(summary, buckets) {
  if (!Number(summary.losses_reviewed || 0)) return "No loss pattern yet";
  const top = buckets[0]?.reason || "Result variance";
  return `Biggest leak: ${top}`;
}

function lossCoachBody(buckets) {
  const reasons = buckets.slice(0, 3).map((bucket) => bucket.reason);
  if (reasons.includes("Negative CLV")) return "EdgeIQ should line-shop harder and avoid paying worse numbers than the market.";
  if (reasons.includes("Too many legs")) return "EdgeIQ should stay in singles or 2-leg mode until the recovery score improves.";
  if (reasons.includes("Auto-projected leg")) return "Auto-projected props should stay in paper mode until they prove themselves by segment.";
  if (reasons.includes("Unknown final stats")) return "The next best move is rechecking finals before trusting the calibration report.";
  return "Keep tracking verified results. EdgeIQ will turn repeated loss causes into stricter rules.";
}

async function loadImportWizard() {
  const data = await api("/api/import-wizard");
  $("import-wizard-result").classList.remove("muted-card");
  $("import-wizard-result").innerHTML = `
    <h2>${escapeHtml(data.title)}</h2>
    <p>${escapeHtml(data.summary)}</p>
    <div class="wizard-step-list">
      ${(data.steps || []).map((step, index) => `
        <div class="wizard-step">
          <span class="pill">Step ${index + 1}</span>
          <strong>${escapeHtml(step.label)}</strong>
          <p class="subtle">${escapeHtml(step.detail)}</p>
        </div>
      `).join("")}
    </div>
    ${(data.templates || []).map((template) => `
      <div class="import-template">
        <strong>${escapeHtml(template.platform)} template</strong>
        <code>${escapeHtml(template.sample)}</code>
      </div>
    `).join("")}
  `;
}

async function calculateEv(event) {
  event.preventDefault();
  const payload = { odds: Number($("ev-odds").value), probability: Number($("ev-prob").value) };
  const data = await api("/api/analysis/ev", { method: "POST", body: JSON.stringify(payload) });
  $("ev-result").classList.remove("muted-card");
  $("ev-result").innerHTML = `
    <div class="grade">${data.recommendation.grade}</div>
    <h2>${data.recommendation.action}</h2>
    <p>${data.recommendation.summary}</p>
    <p>Sportsbook: ${pct(data.sportsbook_probability)} · Edge: ${pct(data.edge)} · EV: ${pct(data.expected_value)}</p>
    <p>Break-even: ${pct(data.break_even)} · Half Kelly: ${pct(data.half_kelly)} · Wager: ${money(data.suggested_wager)}</p>
  `;
}

async function loadLineMovement(event) {
  event.preventDefault();
  const player = $("movement-player").value.trim();
  const stat = $("movement-stat").value.trim();
  const platform = $("movement-platform").value;
  if (!player || !stat) return;
  const data = await api(`/api/players/${encodeURIComponent(player)}/line-movement?stat=${encodeURIComponent(stat)}&platform=${encodeURIComponent(platform)}`);
  $("movement-result").classList.remove("muted-card");
  $("movement-result").innerHTML = `
    <h2>${data.player} · ${data.stat}</h2>
    <p>${data.platform} · ${formatMovement(data)} · Current ${data.current ?? "-"} · Previous ${data.previous ?? "-"}</p>
    <p>${data.snapshots.length} line snapshots recorded.</p>
  `;
}

async function estimateHitRate(event) {
  event.preventDefault();
  const player = $("hit-player").value.trim();
  const stat = $("hit-stat").value.trim();
  const line = Number($("hit-line").value);
  const projection = $("hit-projection").value;
  if (!player || !stat || Number.isNaN(line)) return;
  const projectionParam = projection === "" ? "" : `&projection=${encodeURIComponent(projection)}`;
  const data = await api(`/api/players/${encodeURIComponent(player)}/hit-rate?stat=${encodeURIComponent(stat)}&line=${encodeURIComponent(line)}${projectionParam}`);
  $("hit-rate-result").classList.remove("muted-card");
  $("hit-rate-result").innerHTML = `
    <h2>${pct(data.estimated_hit_rate)}</h2>
    <p>${data.player} ${data.stat} ${data.line} · Projection ${data.projection} · Edge ${Number(data.edge).toFixed(2)}</p>
    <div class="stats-grid" style="margin-top:14px">
      <div class="stat-card"><div class="stat-value">${pct(data.last_5)}</div><div class="stat-label">Last 5</div></div>
      <div class="stat-card"><div class="stat-value">${pct(data.last_10)}</div><div class="stat-label">Last 10</div></div>
      <div class="stat-card"><div class="stat-value">${pct(data.season)}</div><div class="stat-label">Season</div></div>
      <div class="stat-card"><div class="stat-value">${data.source}</div><div class="stat-label">Source</div></div>
    </div>
    <p class="subtle">${data.note}</p>
  `;
}

async function assistProjection(event) {
  event.preventDefault();
  const payload = {
    player: $("assist-player").value.trim(),
    sport: $("assist-sport").value,
    stat: $("assist-stat").value.trim(),
    line: Number($("assist-line").value),
    projection: $("assist-projection").value === "" ? null : Number($("assist-projection").value),
    trending_count: Number($("assist-trending").value || 0),
  };
  if (!payload.player || !payload.stat || Number.isNaN(payload.line)) return;
  const data = await api("/api/analysis/projection-assist", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  $("projection-assist-result").classList.remove("muted-card");
  $("projection-assist-result").innerHTML = `
    <div class="grade">${data.grade}</div>
    <h2>${data.recommendation}</h2>
    <p>${data.player} ${data.stat} ${data.line} · Projection ${data.projection} · Edge ${Number(data.edge).toFixed(2)}</p>
    <p>Confidence ${pct(data.confidence)} · Hit rate ${pct(data.estimated_hit_rate)} · ${data.source}</p>
    <p>${data.reason}</p>
  `;
}

async function importFinalStats(event) {
  event.preventDefault();
  const payload = $("final-stats-payload").value;
  const source = $("final-stats-source").value || "manual";
  const data = await api("/api/final-stats/import", {
    method: "POST",
    body: JSON.stringify({ payload, source }),
  });
  $("final-stats-result").classList.remove("muted-card");
  $("final-stats-result").innerHTML = `<h2>${data.imported}</h2><p>Final stat rows imported from ${data.source}.</p>`;
}

async function importBetHistory(event) {
  event.preventDefault();
  const data = await api("/api/bets/import-history", {
    method: "POST",
    body: JSON.stringify({
      payload: $("bet-history-payload").value,
      source: $("bet-history-source").value || "imported",
    }),
  });
  $("bet-history-result").classList.remove("muted-card");
  $("bet-history-result").innerHTML = `<h2>${data.imported}</h2><p>Imported bets · ${data.skipped} skipped. Performance and calibration are refreshed.</p>`;
  await loadBets();
  await loadDashboard();
  await loadPerformance();
}

async function analyzeUpload(event) {
  event.preventDefault();
  const file = $("upload-file").files[0];
  if (!file) {
    $("upload-result").textContent = "Choose a screenshot or file first.";
    return;
  }
  $("upload-result").classList.add("muted-card");
  const targetLabel = $("upload-target").value === "bet_history" ? "bet history screenshot or file" : "screenshot or file";
  $("upload-result").textContent = `Analyzing ${targetLabel}...`;
  const contentBase64 = await fileToBase64(file);
  const data = await api("/api/uploads/analyze", {
    method: "POST",
    body: JSON.stringify({
      file_name: file.name,
      mime_type: file.type,
      content_base64: contentBase64,
      target: $("upload-target").value,
      source: $("upload-source").value || "upload",
    }),
  });
  renderUploadResult(data);
  await loadDashboard();
  await loadPerformance();
}

function renderUploadResult(data) {
  const props = data.props || [];
  const rows = props.map((prop, index) => `
    <tr>
      <td><input type="checkbox" data-upload-prop-index="${index}" checked aria-label="Load ${escapeHtml(prop.player)}"></td>
      <td>${escapeHtml(prop.player)}</td>
      <td>${escapeHtml(prop.sport)}</td>
      <td>${directionBadge(prop.direction)} ${escapeHtml(prop.stat)}</td>
      <td>${escapeHtml(prop.line)}</td>
      <td>${escapeHtml(prop.platform || "")}</td>
    </tr>
  `).join("");
  $("upload-result").classList.remove("muted-card");
  $("upload-result").innerHTML = `
    <h2>${data.prop_count ?? data.imported ?? 0}</h2>
    <p>${data.message}</p>
    ${Number(data.duplicates_removed || 0) ? `<p class="subtle">${Number(data.duplicates_removed)} duplicate ${Number(data.duplicates_removed) === 1 ? "pick was" : "picks were"} removed.</p>` : ""}
    ${Number(data.rejected_unverified || 0) ? `<p class="warning">${Number(data.rejected_unverified)} ${Number(data.rejected_unverified) === 1 ? "row was" : "rows were"} not loaded because the pick could not be verified against the live provider board.</p>` : ""}
    ${data.local_ocr ? `<p class="positive">Processed privately on this Mac with on-device text recognition.</p>` : ""}
    ${data.ai_enabled === false && !data.local_ocr ? `<p class="warning">A clearer crop may work locally. OpenAI is optional and can improve difficult screenshots.</p>` : ""}
    ${data.ocr_text && !props.length ? `<details class="ocr-preview"><summary>Recognized text</summary><pre>${escapeHtml(data.ocr_text)}</pre></details>` : ""}
    ${props.length ? `
      <div class="table-wrap compact">
        <table>
          <thead><tr><th>Load</th><th>Player</th><th>Sport</th><th>Stat</th><th>Line</th><th>Platform</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <button class="secondary" id="load-upload-props">Load Selected Picks</button>
    ` : ""}
  `;
  if (props.length) {
    $("load-upload-props").addEventListener("click", () => {
      const selected = [...document.querySelectorAll("[data-upload-prop-index]:checked")]
        .map((input) => props[Number(input.dataset.uploadPropIndex)])
        .filter(Boolean);
      if (!selected.length) {
        $("upload-result").querySelector("p").textContent = "Select at least one verified pick to load.";
        return;
      }
      renderEntryPropsFromAnalyzed(selected);
      setView("entries", { showBuilder: true });
      $("entry-status").textContent = `Loaded ${selected.length} verified uploaded picks. Analyze before placing.`;
    });
  }
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      resolve(result.includes(",") ? result.split(",", 2)[1] : result);
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function saveBet(event) {
  event.preventDefault();
  const payload = {
    sport: $("bet-sport").value,
    game: $("bet-game").value,
    description: $("bet-description").value,
    odds: Number($("bet-odds").value),
    wager: Number($("bet-wager").value),
    result: $("bet-result").value,
    platform: $("bet-platform").value,
    stat_type: $("bet-stat").value,
  };
  await api("/api/bets", { method: "POST", body: JSON.stringify(payload) });
  $("bet-form").reset();
  await loadBets();
  await loadDashboard();
}

const ledgerPageSize = 20;
let ledgerOffset = 0;
let ledgerFilters = new URLSearchParams();
let ledgerRequest = 0;

function renderLedgerPage(entries, total) {
  renderCompletedEntryHistory(entries);
  $("ledger-prev").disabled = ledgerOffset === 0;
  $("ledger-next").disabled = ledgerOffset + entries.length >= total || !entries.length;
  $("ledger-page").textContent = total && entries.length
    ? `${ledgerOffset + 1}–${ledgerOffset + entries.length} of ${total}`
    : "No matching settled entries";
}

async function loadLedgerPage(offset = 0) {
  const request = ++ledgerRequest;
  const params = new URLSearchParams(ledgerFilters);
  params.set("limit", ledgerPageSize);
  params.set("offset", offset);
  $("ledger-prev").disabled = $("ledger-next").disabled = true;
  $("ledger-page").textContent = "Loading entries...";
  try {
    const data = await api(`/api/ledger/settled?${params}`);
    if (request !== ledgerRequest) return;
    ledgerOffset = offset;
    renderLedgerPage(data.entries || [], data.summary.completed_entries);
  } catch (error) {
    if (request !== ledgerRequest) return;
    $("entry-history-list").replaceChildren();
    $("ledger-page").textContent = error.message || "Could not load settled entries.";
  }
}

async function loadBets() {
  const request = ledgerRequest;
  const data = await api("/api/bets?limit=100&entry_limit=20");
  const entries = data.entries || [];
  const summary = data.summary || {};
  const savedCount = summary.saved_bets ?? data.bets.length;
  const completedCount = summary.completed_entries ?? entries.length;
  const displayNote = (summary.displayed_bets < savedCount || summary.displayed_entries < completedCount)
    ? ` · showing newest ${summary.displayed_bets || 0} bets and ${summary.displayed_entries || 0} entries`
    : "";
  $("bets-status").textContent = `${savedCount} saved bets · ${completedCount} completed entries${displayNote}`;
  $("bets-table").innerHTML = data.bets.map((bet) => `
    <tr>
      <td>${escapeHtml(bet.sport)}</td>
      <td>${escapeHtml(bet.game)}</td>
      <td>${escapeHtml(bet.description)}</td>
      <td>${escapeHtml(bet.source || "Manual")}</td>
      <td>${escapeHtml(bet.result)}</td>
      <td class="${bet.profit < 0 ? "danger-text" : ""}">${money(bet.profit)}</td>
    </tr>
  `).join("");
  if (request !== ledgerRequest) return;
  if (ledgerOffset || ledgerFilters.size) await loadLedgerPage(ledgerOffset);
  else renderLedgerPage(entries, completedCount);
}

function completedEntryNeedsReview(entry) {
  const props = entry.props || [];
  if (!props.length) return false;
  const resolved = (prop) => ["played", "dnp"].includes(String(prop.status || "").toLowerCase())
    && (prop.actual != null || String(prop.status || "").toLowerCase() === "dnp");
  if (props.some((prop) => !resolved(prop) || !["Win", "Loss", "Push", "DNP"].includes(prop.result))) return true;
  if (entry.result === "Loss" && props.every((prop) => prop.result === "Win")) return true;
  return entry.result === "Win" && entry.payout_type !== "flex" && props.some((prop) => prop.result === "Loss");
}

function renderLegacyPowerQuote(entry) {
  if (entry.platform !== "PrizePicks" || entry.entry_mode !== "real" || entry.payout_type !== "standard"
      || !entry.placed_at || Number(entry.wager) <= 0 || Number(entry.multiplier) <= 1
      || ![2, 3, 4, 5, 6].includes(entry.props?.length)) return "";
  if (entry.payout_quote_recorded) return '<p class="subtle">User-reported payout quote saved.</p>';
  const multiplier = Number(entry.multiplier);
  return `<details class="ledger-entry-details">
    <summary>Confirm displayed payout</summary>
    <form data-confirm-power-quote="${Number(entry.id)}" data-multiplier="${multiplier}">
      <label><input type="checkbox" name="receipt" required> My PrizePicks receipt shows ${multiplier}× for this exact card.</label>
      <label class="field-label">Promotion
        <select name="promotion">
          <option value="unknown">Not recorded</option>
          <option value="none">No promotion</option>
          <option value="applied">Promotion applied</option>
        </select>
      </label>
      <button class="secondary" type="submit">Save quote</button>
      <p class="subtle" role="status"></p>
    </form>
  </details>`;
}

function renderCompletedEntryHistory(entries) {
  const target = $("entry-history-list");
  if (!target) return;
  $("entry-history-status").textContent = entries.length
    ? `${entries.length} completed entries · ${entries.reduce((sum, entry) => sum + Number(entry.calibration_legs || 0), 0)} provider-backed calibration legs`
    : "No completed entries with leg details yet.";
  target.innerHTML = entries.map((entry) => `
    <div class="suggestion entry-history-card ${entry.result === "Win" && !completedEntryNeedsReview(entry) ? "winning-entry-card" : ""}">
      ${completedEntryNeedsReview(entry) ? `<div class="settlement-integrity-inline">Result needs review · stored leg evidence and card result do not fully agree.</div>` : entry.result === "Win" ? `<div class="winning-entry-banner">WIN · Entry settled</div>` : ""}
      <div class="suggestion-top">
        <div>
          <span class="pill">#${entry.id}</span>
          <strong>${escapeHtml(entry.platform)} · ${escapeHtml(entry.result)}</strong>
          ${entry.entry_mode === "paper" ? `<span class="pill paper-pill">Paper</span>` : ""}
        </div>
        <span class="subtle">${entry.settled_at ? `Settled ${formatDateTime(entry.settled_at)}` : `Placed ${formatDateTime(entry.placed_at)}`}</span>
      </div>
      <div class="metric-strip">
        <span><strong>${money(entry.wager)}</strong><small>Wager</small></span>
        <span><strong>${Number(entry.multiplier || 1).toFixed(1)}x</strong><small>Multiplier</small></span>
        <span><strong class="${entry.profit < 0 ? "danger-text" : ""}">${money(entry.profit)}</strong><small>Profit</small></span>
        <span><strong>${Number(entry.calibration_legs || 0)}</strong><small>Calibration Legs</small></span>
      </div>
      ${renderLegacyPowerQuote(entry)}
      <details class="ledger-entry-details">
        <summary>Forecast &amp; results · ${(entry.props || []).length} legs</summary>
        <p class="subtle">Saved all-legs hit estimate: <strong>${entry.saved_forecast?.all_hit_probability == null ? "Unavailable" : pct(entry.saved_forecast.all_hit_probability)}</strong>${entry.saved_forecast?.model_version ? ` · Model ${escapeHtml(entry.saved_forecast.model_version)}` : ""}</p>
        <div class="entry-leg-history">
        ${(entry.props || []).map(renderCompletedEntryLeg).join("")}
        </div>
      </details>
    </div>
  `).join("") || `<div class="suggestion">No completed entries yet. Settled entries will appear here with final stat details.</div>`;
  target.querySelectorAll("form[data-confirm-power-quote]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button");
      const status = form.querySelector('[role="status"]');
      if (button.disabled || !form.elements.receipt.checked) return;
      button.disabled = true;
      try {
        await api(`/api/entries/${Number(form.dataset.confirmPowerQuote)}/confirm-prizepicks-quote`, {
          method: "POST",
          body: JSON.stringify({
            multiplier: form.dataset.multiplier,
            promotion: form.elements.promotion.value,
            receipt_confirmed: true,
          }),
        });
        status.textContent = "User-reported payout quote saved.";
        form.elements.receipt.disabled = true;
        form.elements.promotion.disabled = true;
      } catch (error) {
        status.textContent = error.message || "Could not save the payout quote. Try again.";
        button.disabled = false;
      }
    });
  });
}

function renderCompletedEntryLeg(prop) {
  const resultClass = prop.result === "Loss" ? "danger-text" : "";
  const actual = prop.actual === null || prop.actual === undefined || prop.actual === "" ? "No final stat" : Number(prop.actual).toLocaleString();
  const needsDetail = prop.actual === null || prop.actual === undefined || prop.actual === "";
  const source = prop.source === "projection_estimate"
    ? "Projection estimate"
    : prop.source === "unmatched"
      ? "No source matched"
      : friendlyStatus(prop.source);
  return `
    <div class="entry-leg-row">
      <div>
        <strong>${escapeHtml(prop.player)}</strong>
        <span>${escapeHtml(prop.team || prop.game || prop.sport || "")}</span>
      </div>
      <div>
        <span>${directionBadge(prop.direction || "Over")} ${escapeHtml(prop.stat)}</span>
        <strong>${escapeHtml(prop.line)}</strong>
      </div>
      <div>
        <span>Saved projection</span>
        <strong>${prop.projection == null ? "Unavailable" : Number(prop.projection).toLocaleString()}</strong>
        <small>Saved estimate: ${prop.confidence == null ? "Unavailable" : pct(prop.confidence)}</small>
      </div>
      <div>
        <span>Final Stat</span>
        <strong>${actual}</strong>
      </div>
      <div>
        <span>${escapeHtml(source)}</span>
        <strong class="${resultClass}">${escapeHtml(prop.result || "Pending")}</strong>
      </div>
      <div>
        <span>CLV</span>
        <strong class="${prop.clv?.clv < 0 ? "danger-text" : ""}">${prop.clv && prop.clv.clv !== null ? Number(prop.clv.clv).toFixed(1) : "-"}</strong>
      </div>
      ${renderSettlementEvidence(prop.settlement_evidence || {})}
      ${needsDetail ? `<p class="subtle entry-leg-detail">${escapeHtml(prop.match_detail || "No matching final stat row found.")}</p>` : ""}
    </div>
  `;
}

function renderSettlementEvidence(evidence) {
  const matchedPlayer = evidence.matched_player || "No confirmed player match";
  const matchedGame = evidence.matched_game || "No confirmed matchup";
  const matchedDate = evidence.matched_game_date || "No confirmed final date";
  return `
    <details class="settlement-evidence-drawer">
      <summary>Settlement Evidence</summary>
      <div class="settlement-evidence-grid">
        <span><small>Status</small><strong>${escapeHtml(friendlyStatus(evidence.verification_status || "unknown"))}</strong></span>
        <span><small>Final-stat source</small><strong>${escapeHtml(friendlyStatus(evidence.provider || "unmatched"))}</strong></span>
        <span><small>Requested player</small><strong>${escapeHtml(evidence.requested_player || "Unknown")}</strong></span>
        <span><small>Matched player</small><strong>${escapeHtml(matchedPlayer)}</strong></span>
        <span><small>Requested matchup</small><strong>${escapeHtml(evidence.requested_game || "Unavailable")}</strong></span>
        <span><small>Matched matchup</small><strong>${escapeHtml(matchedGame)}</strong></span>
        <span><small>Requested start</small><strong>${escapeHtml(evidence.requested_game_time ? formatDateTime(evidence.requested_game_time) : "Unavailable")}</strong></span>
        <span><small>Matched final date</small><strong>${escapeHtml(matchedDate)}</strong></span>
        <span><small>Player identity</small><strong>${escapeHtml(evidence.player_identity_id || "Not linked")}</strong></span>
        <span><small>Last checked</small><strong>${escapeHtml(evidence.last_checked_at ? formatDateTime(evidence.last_checked_at) : "No audit attempt")}</strong></span>
      </div>
      <p>${escapeHtml(evidence.message || "No settlement audit explanation is available.")}</p>
    </details>
  `;
}

function renderGroup(target, group) {
  const rows = Object.entries(group || {}).map(([name, stats]) => `
    <div class="suggestion">
      <strong>${name}</strong>
      <p>${Number(stats.tracked ?? ((stats.bets || 0) + (stats.entries || 0))).toLocaleString()} tracked · ${pct(stats.win_pct)} win · ${money(stats.profit)} profit · ${pct(stats.roi)} ROI</p>
    </div>
  `).join("");
  $(target).innerHTML = rows || `<p>No data yet.</p>`;
}

const PIE_COLORS = ["#39ff88", "#19e6ff", "#7c3cff", "#f8c14a", "#ff4d6d", "#9aa6ff", "#27d69b", "#f27dd4"];

function renderSportSuccessPie(group) {
  const rows = Object.entries(group || {})
    .map(([sport, stats]) => ({
      sport,
      wins: Number(stats.wins || 0),
      losses: Number(stats.losses || 0),
      pushes: Number(stats.pushes || 0),
      profit: Number(stats.profit || 0),
      roi: Number(stats.roi || 0),
      decisions: Number(stats.wins || 0) + Number(stats.losses || 0),
      winPct: Number(stats.win_pct || 0),
    }))
    .filter((row) => row.decisions > 0)
    .sort((a, b) => b.decisions - a.decisions || b.winPct - a.winPct)
    .slice(0, 8);

  const pie = $("sport-success-pie");
  const legend = $("sport-success-legend");
  if (!rows.length) {
    pie.style.background = "rgba(16, 21, 34, .92)";
    pie.innerHTML = `<span>No Data</span>`;
    legend.innerHTML = `<div class="suggestion">Settle tracked results to build the sport success chart.</div>`;
    return;
  }

  const total = rows.reduce((sum, row) => sum + row.decisions, 0);
  let cursor = 0;
  const stops = rows.map((row, index) => {
    const start = cursor;
    cursor += (row.decisions / total) * 100;
    const color = PIE_COLORS[index % PIE_COLORS.length];
    return `${color} ${start.toFixed(2)}% ${cursor.toFixed(2)}%`;
  });
  pie.style.background = `conic-gradient(${stops.join(", ")})`;
  pie.innerHTML = `<span>${rows[0].sport}<small>${pct(rows[0].winPct)}</small></span>`;
  legend.innerHTML = rows.map((row, index) => `
    <div class="pie-legend-row">
      <span class="pie-swatch" style="background:${PIE_COLORS[index % PIE_COLORS.length]}"></span>
      <strong>${row.sport}</strong>
      <span>${row.wins}-${row.losses}${row.pushes ? `-${row.pushes}` : ""}</span>
      <span>${pct(row.winPct)}</span>
      <span class="${row.profit < 0 ? "danger-text" : ""}">${money(row.profit)}</span>
    </div>
  `).join("");
}

function renderPerformanceInsights(insights) {
  $("performance-insights").innerHTML = (insights || []).map((insight) => `
    <div class="suggestion insight-${insight.tone || "neutral"}">
      <div class="suggestion-top">
        <strong>${insight.title}</strong>
        <span class="subtle">${insight.tone || "neutral"}</span>
      </div>
      <p>${insight.summary}</p>
    </div>
  `).join("") || `<div class="suggestion">No insights available yet.</div>`;
}

async function loadBankrollTransactions() {
  const data = await api("/api/bankroll/transactions");
  const summary = data.summary || {};
  $("bankroll-ledger-status").textContent = `Deposits ${money(summary.deposits)} · Withdrawals ${money(summary.withdrawals)} · Net ${money(summary.net)}`;
  $("bankroll-transaction-list").innerHTML = (data.transactions || []).slice(0, 8).map((transaction) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${transaction.transaction_type}</strong>
        <span class="subtle">${formatDateTime(transaction.created_at)}</span>
      </div>
      <p>${money(transaction.amount)}${transaction.note ? ` · ${transaction.note}` : ""}</p>
    </div>
  `).join("") || `<div class="suggestion">No bankroll transactions yet.</div>`;
}

async function saveBankrollTransaction(event) {
  event.preventDefault();
  const payload = {
    transaction_type: $("bankroll-transaction-type").value,
    amount: Number($("bankroll-transaction-amount").value),
    note: $("bankroll-transaction-note").value.trim(),
  };
  if (!payload.amount || payload.amount <= 0) return;
  await api("/api/bankroll/transactions", { method: "POST", body: JSON.stringify(payload) });
  $("bankroll-transaction-form").reset();
  await loadBankrollTransactions();
  await loadDashboard();
  await loadPerformance();
}

async function showOnboardingIfNeeded() {
  let stored = localStorage.getItem("edgeiq.onboardingComplete");
  try {
    const profile = await api("/api/experience/onboarding");
    if (profile.complete) {
      localStorage.setItem("edgeiq.onboarding", JSON.stringify({ bankroll: profile.bankroll, platform: profile.platform, sport: profile.sport, risk: profile.risk, defaultWager: profile.default_wager }));
      localStorage.setItem("edgeiq.onboardingComplete", "true");
      stored = "true";
    }
  } catch (_error) {}
  syncDefaultInputs();
  if (!stored) {
    $("onboarding-modal").hidden = false;
    $("onboarding-bankroll").focus();
  }
}

async function saveOnboarding(event) {
  event.preventDefault();
  const setup = {
    bankroll: Number($("onboarding-bankroll").value || 0),
    platform: $("onboarding-platform").value,
    sport: $("onboarding-sport").value,
    risk: $("onboarding-risk").value,
    defaultWager: Number($("onboarding-default-wager").value || 0),
  };
  localStorage.setItem("edgeiq.onboarding", JSON.stringify(setup));
  localStorage.setItem("edgeiq.onboardingComplete", "true");
  await api("/api/experience/onboarding", { method: "POST", body: JSON.stringify({ bankroll: setup.bankroll, platform: setup.platform, sport: setup.sport, risk: setup.risk, default_wager: setup.defaultWager, complete: true }) });
  if (setup.bankroll > 0) {
    await api("/api/settings/bankroll", {
      method: "POST",
      body: JSON.stringify({ amount: setup.bankroll }),
    });
  }
  $("onboarding-modal").hidden = true;
  syncDefaultInputs();
  await loadDashboard();
  await loadCommandCenter();
}

async function skipOnboarding() {
  localStorage.setItem("edgeiq.onboardingComplete", "true");
  await api("/api/experience/onboarding", { method: "POST", body: JSON.stringify({ complete: true }) });
  $("onboarding-modal").hidden = true;
}

function openHistoryUploadFromOnboarding() {
  localStorage.setItem("edgeiq.onboardingComplete", "true");
  $("onboarding-modal").hidden = true;
  setView("analysis");
  activateWorkspace(document.querySelector('[data-workspace="research-workspace"]'), "imports");
  $("upload-target").value = "bet_history";
  $("upload-file").focus();
}

function openScreenshotImport() {
  setView("analysis");
  activateWorkspace(document.querySelector('[data-workspace="research-workspace"]'), "imports");
  $("upload-target").value = "bet_history";
  $("upload-source").value = "screenshot";
  $("upload-result").classList.add("muted-card");
  $("upload-result").textContent = "Choose a phone screenshot of a previous bet, then click Analyze Screenshot / File.";
  $("upload-file").focus();
}

function toggleMobileSlip() {
  const panel = $("mobile-slip-panel");
  panel.hidden = !panel.hidden;
  syncMobileSlip();
}

async function mobileAnalyzeEntry() {
  if ($("mobile-slip-wager").value) $("entry-wager").value = $("mobile-slip-wager").value;
  if ($("mobile-slip-multiplier").value) $("entry-multiplier").value = $("mobile-slip-multiplier").value;
  await analyzeEntry();
  $("mobile-slip-panel").hidden = true;
}

async function mobilePlaceEntry() {
  if ($("mobile-slip-wager").value) $("entry-wager").value = $("mobile-slip-wager").value;
  if ($("mobile-slip-multiplier").value) $("entry-multiplier").value = $("mobile-slip-multiplier").value;
  if (!entryReviewState.lastEntryPayload && state.entryProps.length >= 2) {
    await analyzeEntry();
  }
  const placed = await placeEntryFromButton($("mobile-place-entry"));
  if (placed) $("mobile-slip-panel").hidden = true;
}

async function loadPerformance(options = {}) {
  const status = $("performance-load-status");
  const retry = $("retry-performance");
  if (status) status.textContent = "Loading performance results...";
  if (retry) retry.hidden = true;
  try {
    const data = await api(options.refresh ? "/api/performance?refresh=true" : "/api/performance");
    renderPerformance(data);
    if (status) status.textContent = "";
  } catch (error) {
    const summary = $("performance-summary");
    const hasResults = Boolean(summary?.querySelector(".stat-value"));
    if (!hasResults && summary) summary.replaceChildren();
    if (status) status.textContent = hasResults
      ? "Could not update performance. Showing the previous results."
      : "Performance results could not load.";
    if (retry) retry.hidden = false;
    throw error;
  }
}

function renderPerformance(data) {
  const monthly = data.monthly_profit || data.summary.monthly_profit || {};
  const currentMonth = monthly.current_month || {};
  const hasCurrentMonth = Boolean(monthly.current_month);
  const summaryItems = [
    ["This month profit", hasCurrentMonth ? money(currentMonth.profit || 0) : "Unavailable"],
    ["This month record", hasCurrentMonth ? `${currentMonth.wins || 0}-${currentMonth.losses || 0}-${currentMonth.pushes || 0}` : "Unavailable"],
    ["This month ROI", hasCurrentMonth ? pct(currentMonth.roi || 0) : "Unavailable"],
    ["All-time net profit", money(data.summary.profit)],
    ["All-time record", data.summary.record],
    ["All-time ROI", pct(data.summary.roi)],
    ["Current bankroll", money(data.summary.bankroll)],
    ["Settled entry profit", money(data.entries.profit)],
    ["Pending entry exposure", money(data.entries.pending_exposure)],
  ];
  const renderSummaryItem = ([label, value]) => `
    <div class="stat-card"><div class="stat-value">${value}</div><div class="stat-label">${label}</div></div>
  `;
  $("performance-summary").innerHTML = summaryItems.slice(0, 4).map(renderSummaryItem).join("");
  if ($("performance-summary-detail")) $("performance-summary-detail").innerHTML = summaryItems.slice(4).map(renderSummaryItem).join("");
  const recordParts = String(data.summary.record || "0-0").split("-").map((value) => Number(value || 0));
  const settledEntries = recordParts.slice(0, 3).reduce((total, value) => total + value, 0);
  const sportRows = Array.isArray(data.by_sport) ? data.by_sport : [];
  const weakSports = sportRows.filter((row) => Number(row.roi || 0) < 0 || Number(row.win_rate || row.win_pct || 0) < 50).slice(0, 2);
  if ($("performance-recovery-summary")) {
    const performanceStatus = !settledEntries
      ? "No settled entries yet"
      : Number(data.summary.roi || 0) >= 0 ? "Performance is above break-even" : "Recovery mode is active";
    const performanceDetail = !settledEntries
      ? "Settle paper entries to begin measuring performance and calibration."
      : `<ul>
          <li>${settledEntries} settled entries currently support the all-time view.</li>
          <li>${weakSports.length ? `${weakSports.map((row) => escapeHtml(row.group || row.name || row.label || "Weak segment")).join(" and ")} remain under review.` : "No sport-level pause is currently identified in this report."}</li>
          <li>Negative or thin-evidence segments stay paper-first while fresh outcomes accumulate.</li>
          <li>Next evidence milestone: 300 fresh, independently settled props before broader paid release.</li>
        </ul>`;
    $("performance-recovery-summary").innerHTML = `
      <div><span class="status-dot ${settledEntries && Number(data.summary.roi || 0) >= 0 ? "status-dot-ready" : "status-dot-warning"}"></span><strong>${performanceStatus}</strong></div>
      ${performanceDetail}`;
  }
  renderGroup("perf-sport", data.by_sport);
  renderGroup("perf-stat", data.by_stat);
  renderGroup("perf-platform", data.by_platform);
  renderSportSuccessPie(data.by_sport);
  renderMonthlyProfit(monthly);
  renderMonthlyEntryOutcomes(data.monthly_entry_outcomes || {});
  renderPerformanceInsights(data.summary.performance_insights);
  renderEntryPerformance(data.entries);
  renderEntryPlatformProfitability(data.summary.entry_platform_profitability || data.entries.platform_profitability || []);
}

function renderMonthlyEntryOutcomes(report) {
  const select = $("monthly-outcomes-month");
  const target = $("monthly-outcomes");
  if (!select || !target) return;
  const months = report.months || [];
  const previous = select.value;
  select.innerHTML = months.map((row) => `<option value="${escapeHtml(row.month)}">${escapeHtml(row.label)}</option>`).join("");
  select.disabled = !months.length;
  if (months.some((row) => row.month === previous)) select.value = previous;
  select.onchange = () => {
    const row = months.find((item) => item.month === select.value);
    if (!row) {
      target.textContent = "No saved entries to compare yet.";
      return;
    }
    target.innerHTML = ["Paper", "Paid"].map((mode) => {
      const cohort = row[mode.toLowerCase()];
      if (!cohort) return `<p>${mode}: No saved cards</p>`;
      return `<h3>${mode}</h3>` + ["Cards", "Legs"].map((kind) => {
        const { wins, losses, neutral, unresolved } = cohort[kind.toLowerCase()];
        const sample = wins + losses;
        const rate = sample ? wins / sample * 100 : null;
        const reference = kind === "Legs" && rate != null && Number.isFinite(report.leg_reference_pct)
          ? ` · ${(rate - report.leg_reference_pct).toFixed(1)} pts vs 50% reference` : "";
        return `<p><strong>${kind}:</strong> ${wins} W · ${losses} L · ${neutral} neutral · ${unresolved} unresolved<br><span class="subtle">${rate == null ? "No verified win/loss decisions" : `${pct(rate)} across ${sample} decisions${reference}`}</span></p>`;
      }).join("");
    }).join("") + '<p class="subtle">Legs are counted each time they appear on a card. The 50% leg reference is illustrative, not a market or break-even benchmark.</p>';
  };
  select.onchange();
}

function renderMonthlyProfit(monthly) {
  const current = monthly.current_month || {};
  const months = monthly.months || [];
  $("monthly-profit-current").innerHTML = `
    <div class="suggestion ${Number(current.profit || 0) < 0 ? "insight-warning" : "insight-positive"}">
      <div class="suggestion-top">
        <strong>${escapeHtml(current.label || "Current Month")}</strong>
        <span class="subtle">${Number(current.tracked || 0)} tracked</span>
      </div>
      <div class="metric-strip">
        <span><strong class="${Number(current.profit || 0) < 0 ? "danger-text" : ""}">${money(current.profit)}</strong><small>${escapeHtml(current.label || "Current month")} settled profit</small></span>
        <span><strong>${current.wins || 0}-${current.losses || 0}-${current.pushes || 0}</strong><small>Record</small></span>
        <span><strong>${pct(current.roi || 0)}</strong><small>ROI</small></span>
        <span><strong>${money(current.cumulative_profit || 0)}</strong><small>YTD/Running</small></span>
      </div>
    </div>
  `;
  $("monthly-profit-log").innerHTML = months.map((month) => `
    <div class="suggestion compact-suggestion">
      <div class="suggestion-top">
        <strong>${escapeHtml(month.label || month.month)}</strong>
        <span class="${Number(month.profit || 0) < 0 ? "danger-text" : "subtle"}">${money(month.profit)}</span>
      </div>
      <p>${month.wins || 0}-${month.losses || 0}-${month.pushes || 0} · ${Number(month.tracked || 0)} tracked · ${pct(month.roi || 0)} ROI · ${money(month.cumulative_profit || 0)} running</p>
    </div>
  `).join("") || `<div class="suggestion">No settled monthly profit yet.</div>`;
  if ($("monthly-profit-chart")) {
    const chronological = [...months].reverse().slice(-12);
    const maxMagnitude = Math.max(1, ...chronological.map((month) => Math.abs(Number(month.profit || 0))));
    $("monthly-profit-chart").innerHTML = `
      <div class="monthly-profit-chart-heading"><strong>Settled profit trend</strong><span>Monthly outcomes only; bankroll deposits and withdrawals are excluded.</span></div>
      <div class="monthly-profit-bars">
        ${chronological.map((month) => {
          const profit = Number(month.profit || 0);
          const width = Math.max(4, Math.abs(profit) / maxMagnitude * 100);
          return `<div class="monthly-profit-bar-row"><span>${escapeHtml(month.label || month.month)}</span><div><i class="${profit < 0 ? "bar-negative" : "bar-positive"}" style="width:${width.toFixed(1)}%"></i></div><strong class="${profit < 0 ? "danger-text" : "positive"}">${money(profit)}</strong></div>`;
        }).join("") || `<p class="subtle">The monthly trend appears after the first settled month.</p>`}
      </div>`;
  }
}

function renderEntryPlatformProfitability(platforms) {
  $("entry-platform-profitability").innerHTML = platforms.map((platform) => `
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>#${platform.rank} ${platform.platform}</strong>
        <span class="subtle">${platform.entries} tracked results</span>
      </div>
      <p>${money(platform.profit)} profit · ${money(platform.wagered)} wagered · ${pct(platform.roi)} ROI · ${pct(platform.win_pct)} win</p>
    </div>
  `).join("") || `<div class="suggestion">No settled platform results yet.</div>`;
}

function renderEntryPerformance(entries) {
  const resultRows = Object.entries(entries.by_result || {}).map(([result, stats]) => `
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>${result} Results</strong>
        <span class="subtle">${stats.entries} tracked</span>
      </div>
      <p>${money(stats.profit)} profit · ${money(stats.wagered)} wagered · ${pct(stats.roi)} ROI</p>
    </div>
  `).join("");
  $("entry-result-performance").innerHTML = resultRows || `<div class="suggestion">No settled tracked results yet.</div>`;
}

async function loadBacktest() {
  const status = $("backtest-load-status");
  if (status) status.textContent = "Loading the model scorecard. This can take a moment.";
  try {
    const data = await api("/api/analytics/backtest", { timeoutMs: 60000 });
    renderBacktest(data);
    if (status) status.textContent = "";
  } catch (error) {
    const summary = $("backtest-summary");
    const hasReport = Boolean(summary?.querySelector(".suggestion"));
    if (!hasReport) summary?.replaceChildren();
    if (status) status.textContent = hasReport
      ? "Could not update the scorecard. Showing the previous report."
      : "The scorecard could not load. Select Refresh Scorecard to try again.";
    throw error;
  }
}

function renderBacktest(data) {
  state.modelVersionEvaluation = data.model_version_evaluation || data.prediction_ledger?.model_version_evaluation || {};
  const scorecard = data.scorecard || {};
  const sources = data.calibration_sources || {};
  const holdout = data.holdout_validation || {};
  const walkForward = data.walk_forward_validation || {};
  const grouped = data.grouped_validation || {};
  const ledger = data.prediction_ledger || {};
  const shadow = data.shadow_evaluation || {};
  const projectionAccuracy = ledger.projection_accuracy || {};
  const modelVersionEvaluation = data.model_version_evaluation || ledger.model_version_evaluation || {};
  const completeBoardEvidence = data.complete_board_evidence || null;
  const readiness = data.validation_readiness || {};
  $("backtest-summary").innerHTML = `
    <div class="suggestion ${readiness.status === "validated" ? "insight-positive" : "insight-warning"}">
      <div class="suggestion-top">
        <strong>${escapeHtml(readiness.release || "Release Validation")}</strong>
        <span class="score-pill">${Number(readiness.progress_pct || 0).toFixed(0)}%</span>
      </div>
      <p>${readiness.status === "validated"
        ? "The required validation evidence is complete."
        : `${readiness.passed_gates || 0} of ${readiness.total_gates || 0} reliability gates passed.`}</p>
      <div class="validation-gates">
        ${(readiness.gates || []).map((gate) => `
          <div class="validation-gate">
            <div class="suggestion-top">
              <strong>${escapeHtml(gate.label)}</strong>
              <span class="status-pill ${gate.passed ? "status-connected" : "status-degraded"}">${gate.passed ? "Passed" : "Collecting"}</span>
            </div>
            <progress value="${Number(gate.progress_pct || 0)}" max="100"></progress>
            <p class="subtle">${escapeHtml(gate.detail || "")}</p>
          </div>
        `).join("")}
      </div>
      ${(readiness.next_actions || []).length ? `
        <div class="scorecard-next-actions">
          <strong>How to reach v2.2</strong>
          ${(readiness.next_actions || []).map((action) => `<p>${escapeHtml(action)}</p>`).join("")}
        </div>
      ` : ""}
    </div>
    <div class="suggestion ${grouped.passed ? "insight-positive" : "insight-warning"}">
      <div class="suggestion-top">
        <strong>Versioned Out-of-Sample Validation</strong>
        <span class="status-pill ${grouped.passed ? "status-connected" : "status-degraded"}">${grouped.passed ? "Proven" : "Paper Mode"}</span>
      </div>
      <div class="metric-strip">
        <span><strong>${grouped.unique_predictions || 0}</strong><small>Independent</small></span>
        <span><strong>${grouped.evaluated_predictions || 0}</strong><small>Rolling Tests</small></span>
        <span><strong>${Number(grouped.brier_score || 0).toFixed(3)}</strong><small>Brier</small></span>
        <span><strong>${Number(grouped.expected_calibration_error || 0).toFixed(1)}%</strong><small>Calibration Error</small></span>
      </div>
      <p class="subtle">${escapeHtml(grouped.message || "New versioned predictions will be evaluated after their verified results arrive.")}</p>
      <p class="subtle">${ledger.versioned_records || 0} versioned records · ${ledger.legacy_quarantined || 0} legacy records quarantined</p>
    </div>
    <div id="model-version-evidence">${window.EdgeIQModelVersionEvaluation?.render(modelVersionEvaluation, marketState.boardEvidence || completeBoardEvidence, { escapeHtml }) || ""}</div>
    <div class="suggestion ${shadow.release_ready ? "insight-positive" : "insight-warning"}">
      <div class="suggestion-top">
        <strong>v2.2 Shadow Evaluation</strong>
        <span class="status-pill ${shadow.release_ready ? "status-connected" : "status-degraded"}">${shadow.release_ready ? "Release Review" : "Shadow Mode"}</span>
      </div>
      <div class="metric-strip">
        <span><strong>${Number(shadow.queued || 0)}</strong><small>Queued</small></span>
        <span><strong>${Number(shadow.settled || 0)}</strong><small>Verified Finals</small></span>
        <span><strong>${pct(shadow.accuracy || 0)}</strong><small>Accuracy</small></span>
      </div>
      <p class="subtle">Shadow predictions cannot affect paid recommendations until 100 verified decisions settle at 55% accuracy or better.</p>
    </div>
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>Projection Accuracy</strong>
        <span class="status-pill ${Number(projectionAccuracy.verified_predictions || 0) >= 100 ? "status-connected" : "status-degraded"}">${projectionAccuracy.verified_predictions || 0} verified</span>
      </div>
      <div class="metric-strip">
        <span><strong>${projectionAccuracy.mae == null ? "-" : Number(projectionAccuracy.mae).toFixed(2)}</strong><small>Historical MAE</small></span>
        <span><strong>${projectionAccuracy.market_line_mae == null ? "-" : Number(projectionAccuracy.market_line_mae).toFixed(2)}</strong><small>Market MAE</small></span>
        <span><strong>${projectionAccuracy.regularized_mae == null ? "-" : Number(projectionAccuracy.regularized_mae).toFixed(2)}</strong><small>Blended MAE</small></span>
        <span><strong>${projectionAccuracy.regularization_improvement_pct == null ? "-" : pct(projectionAccuracy.regularization_improvement_pct)}</strong><small>Improvement</small></span>
      </div>
      <p class="subtle">EdgeIQ v2.2 blends verified player history with the provider's standard market line and tracks its error only after official finals arrive.</p>
    </div>
    <div class="suggestion accuracy-scorecard">
      <div>
        <div class="suggestion-top">
          <strong>${scorecard.verdict || "Collect more samples"}</strong>
          <span class="score-pill">${Number(scorecard.score || 0).toFixed(1)} / 100</span>
        </div>
        <p>${scorecard.recommendation || "Log more results to unlock model guidance."}</p>
      </div>
      <div class="accuracy-grid">
        <div><strong>${scorecard.sample_size || 0}</strong><span>Samples</span></div>
        <div><strong>${pct(scorecard.win_rate || 0)}</strong><span>Win Rate</span></div>
        <div><strong>${pct(scorecard.roi || 0)}</strong><span>ROI</span></div>
        <div><strong>${pct(scorecard.calibration_gap || 0)}</strong><span>Cal Gap</span></div>
      </div>
    </div>
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>All Tracked Results</strong>
        <span class="subtle">${data.tracked.count} records</span>
      </div>
      <div class="metric-strip">
        <span><strong>${data.tracked.wins}-${data.tracked.losses}-${data.tracked.pushes}</strong><small>Record</small></span>
        <span><strong>${pct(data.tracked.win_rate)}</strong><small>Win Rate</small></span>
        <span><strong>${money(data.tracked.profit)}</strong><small>Profit</small></span>
        <span><strong>${pct(data.tracked.roi)}</strong><small>ROI</small></span>
      </div>
    </div>
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>EdgeIQ Confidence Check</strong>
        <span class="subtle">${data.entries.count} records</span>
      </div>
      <div class="metric-strip">
        <span><strong>${pct(data.entries.confidence.actual_win_rate)}</strong><small>Actual</small></span>
        <span><strong>${pct(data.entries.confidence.average_confidence)}</strong><small>Avg Confidence</small></span>
        <span><strong>${pct(data.entries.confidence.edge)}</strong><small>Gap</small></span>
      </div>
      <p class="subtle">Shows whether EdgeIQ has been under-rating or over-rating placed entries.</p>
    </div>
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>Calibration Inputs</strong>
        <span class="subtle">${sources.total_rows || 0} samples</span>
      </div>
      <div class="metric-strip">
        <span><strong>${sources.entry_rows || 0}</strong><small>Entries</small></span>
        <span><strong>${sources.prop_rows || 0}</strong><small>Legs</small></span>
        <span><strong>${sources.provider_rows || 0}</strong><small>Provider Truth</small></span>
        <span><strong>${sources.bet_rows || 0}</strong><small>Imported Bets</small></span>
      </div>
      <p class="subtle">Official ESPN final stats provide the verified leg-level outcomes used for calibration.</p>
    </div>
    <div class="suggestion ${holdout.passed ? "insight-positive" : "insight-warning"}">
      <div class="suggestion-top">
        <strong>Time-Based Holdout</strong>
        <span class="subtle">${holdout.ready ? `${holdout.holdout_count || 0} unseen results` : "Building sample"}</span>
      </div>
      <div class="metric-strip">
        <span><strong>${pct(holdout.predicted_win_rate || 0)}</strong><small>Predicted</small></span>
        <span><strong>${pct(holdout.actual_win_rate || 0)}</strong><small>Actual</small></span>
        <span><strong>${pct(holdout.calibration_gap || 0)}</strong><small>Gap</small></span>
      </div>
      <p class="subtle">${escapeHtml(holdout.message || "More settled entries are needed before paid release validation.")}</p>
    </div>
    <div class="suggestion ${walkForward.passed ? "insight-positive" : "insight-warning"}">
      <div class="suggestion-top">
        <strong>Walk-Forward Validation</strong>
        <span class="subtle">${walkForward.ready ? `${walkForward.folds || 0} historical folds` : "Building sample"}</span>
      </div>
      <div class="metric-strip">
        <span><strong>${Number(walkForward.brier_score || 0).toFixed(3)}</strong><small>Brier Score</small></span>
        <span><strong>${pct(walkForward.predicted_win_rate || 0)}</strong><small>Predicted</small></span>
        <span><strong>${pct(walkForward.actual_win_rate || 0)}</strong><small>Actual</small></span>
        <span><strong>${walkForward.leakage_free ? "Yes" : "No"}</strong><small>No Future Data</small></span>
      </div>
      <p class="subtle">${escapeHtml(walkForward.message || "Only outcomes available before each historical pick are used for training.")}</p>
    </div>
    ${Object.entries(data.entries.by_grade).map(([grade, stats]) => `
      <div class="suggestion">
        <div class="suggestion-top">
          <strong>Grade ${grade}</strong>
          <span class="subtle">${stats.entries} entries</span>
        </div>
        <div class="metric-strip">
          <span><strong>${pct(stats.win_rate)}</strong><small>Win Rate</small></span>
          <span><strong>${stats.wins}-${stats.losses}-${stats.pushes}</strong><small>Record</small></span>
        </div>
      </div>
    `).join("")}
  `;
  $("calibration-list").innerHTML = `
    ${(data.calibration_rules || []).map((rule) => `
      <div class="suggestion insight-${rule.severity || "neutral"} rule-card">
        <div class="suggestion-top">
          <strong>${rule.segment}</strong>
          <span class="subtle">${rule.sample_size} samples</span>
        </div>
        <div class="rule-action">${rule.action}</div>
        <p class="subtle">${rule.reason}</p>
      </div>
    `).join("") || `<div class="suggestion">No calibration rules yet. Add more settled or paper entries.</div>`}
    ${data.calibration.map((bucket) => `
      <div class="suggestion compact-suggestion">
        <div class="suggestion-top">
          <strong>${bucket.label}</strong>
          <span class="subtle">${bucket.bets} picks</span>
        </div>
        <div class="metric-strip">
          <span><strong>${pct(bucket.predicted_mid)}</strong><small>Predicted</small></span>
          <span><strong>${pct(bucket.actual_pct)}</strong><small>Actual</small></span>
          <span><strong>${pct(bucket.error)}</strong><small>Error</small></span>
        </div>
      </div>
    `).join("")}
  `;
  $("backtest-works").innerHTML = renderSegmentList(data.what_works, "No proven winning segments yet.");
  $("backtest-fails").innerHTML = renderSegmentList(data.what_fails, "No failing segments detected yet.");
}

async function loadCompleteBoardEvidence() {
  const status = $("board-evidence-status");
  status.textContent = "Scanning captured provider offers. The scorecard remains available while this runs.";
  try {
    const evidence = await api("/api/analytics/complete-board-evidence", { timeoutMs: 120000 });
    marketState.boardEvidence = evidence;
    const panel = $("model-version-evidence");
    if (panel) panel.innerHTML = window.EdgeIQModelVersionEvaluation?.render(
      state.modelVersionEvaluation || {}, evidence, { escapeHtml }
    ) || "";
    status.textContent = `Board comparison loaded: ${Number(evidence.coverage?.independent_offers || 0).toLocaleString()} independent offers.`;
  } catch (error) {
    status.textContent = `Board comparison could not finish: ${error.message}`;
  }
}

async function refreshCalibrationData() {
  $("entry-status").textContent = "Checking unresolved final stats for calibration...";
  const data = await api("/api/analytics/refresh-calibration-data", { method: "POST" });
  $("entry-status").textContent = `Calibration refresh checked ${data.entries_targeted || 0} relevant entries: ${data.provider_refresh.imported || 0} stat rows saved, ${data.backfill.provider_rows || 0} provider leg results linked.`;
  await Promise.allSettled([loadBacktest(), loadPerformance(), loadAccuracyLab(), loadDataHealth(), loadNotifications()]);
}

async function repairDataIntegrity() {
  const status = $("data-integrity-repair-status");
  status.textContent = "Scanning historical entries without changing records...";
  const preview = await api("/api/analytics/data-integrity-repair?dry_run=true", { method: "POST" });
  if (!preview.candidate_entries) {
    status.textContent = "Integrity scan complete. No unquarantined invalid markets were found.";
    return;
  }
  const confirmed = window.confirm(
    `EdgeIQ found ${preview.candidate_entries} entries containing ${preview.invalid_props} implausible markets. `
    + "A database backup will be created, affected cards will be excluded from results, and calibration will be rebuilt. Continue?",
  );
  if (!confirmed) {
    status.textContent = `Preview complete: ${preview.candidate_entries} entries need repair. No records changed.`;
    return;
  }
  status.textContent = "Backing up data and repairing invalid markets...";
  const result = await api("/api/analytics/data-integrity-repair?dry_run=false", { method: "POST" });
  status.textContent = `${result.message} Backup: ${result.backup?.path || "created"}.`;
  await Promise.allSettled([loadBacktest(), loadPerformance(), loadAccuracyLab(), loadDataHealth(), loadPending()]);
}

async function previewFinalStatsRepair() {
  const preview = await api("/api/entries/recheck-final-stats/preview");
  const target = $("settlement-repair-preview");
  if (target) {
    target.hidden = false;
    target.innerHTML = `
      <div class="suggestion compact-suggestion ${preview.local_changes ? "insight-positive" : "insight-neutral"}">
        <div class="suggestion-top">
          <strong>Read-only repair preview</strong>
          <span class="pill">No records changed</span>
        </div>
        <p>${escapeHtml(preview.message || "Repair preview complete.")}</p>
        <div class="metric-strip">
          <span><strong>${Number(preview.entries_reviewed || 0)}</strong><small>Entries Reviewed</small></span>
          <span><strong>${Number(preview.local_changes || 0)}</strong><small>Local Updates</small></span>
          <span><strong>${Number(preview.provider_refresh_needed || 0)}</strong><small>Provider Checks</small></span>
        </div>
      </div>
      ${(preview.items || []).filter((item) => item.will_change).slice(0, 12).map((item) => `
        <div class="suggestion compact-suggestion">
          <div class="suggestion-top">
            <strong>Entry #${Number(item.entry_id || 0)} · ${escapeHtml(item.player || "Unknown player")}</strong>
            <span class="status-pill status-connected">Update available</span>
          </div>
          <p>${escapeHtml(item.direction || "Over")} ${escapeHtml(item.line)} ${escapeHtml(item.stat || "Stat")} · ${escapeHtml(item.current?.result || "Pending")} to ${escapeHtml(item.proposed?.result || "Pending")}</p>
          <p class="subtle">${escapeHtml(item.reason || "Confirmed local evidence matched.")}</p>
        </div>
      `).join("")}
    `;
  }
  return preview;
}

async function recheckFinalStats() {
  const meters = document.querySelectorAll("[data-results-refresh-progress]");
  meters.forEach((meter) => { meter.hidden = true; });
  $("entry-history-status").textContent = "Preparing a read-only final stat preview...";
  const preview = await previewFinalStatsRepair();
  const confirmed = window.confirm(
    `${preview.message || "Preview complete."}\n\nContinue with the provider refresh and apply verified settlement updates?`,
  );
  if (!confirmed) {
    $("entry-history-status").textContent = "Final stat recheck canceled. No records were changed.";
    return;
  }
  $("entry-history-status").textContent = "Starting the final-stat worker...";
  let job = await api("/api/entries/recheck-final-stats/jobs", { method: "POST" });
  const renderProgress = () => {
    const markup = `<p>${escapeHtml(job.phase || "Checking official final stats…")}</p>${refreshProgressMarkup(job, "Final stat refresh progress")}`;
    meters.forEach((meter) => {
      meter.hidden = false;
      if (meter.innerHTML !== markup) meter.innerHTML = markup;
    });
  };
  for (let attempt = 0; attempt < 120 && ["queued", "running", "waiting"].includes(job.status); attempt += 1) {
    renderProgress();
    $("entry-history-status").textContent = `${job.phase || "Checking official final stats..."} ${Number(job.progress || 0)}%`;
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    job = await api("/api/entries/recheck-final-stats/jobs/current");
    if (job.status === "waiting" && attempt >= 4) break;
  }
  renderProgress();
  if (job.status === "failed") {
    throw new Error(job.error || "The final-stat refresh failed. Review Settlement Health for details.");
  }
  if (job.status !== "complete") {
    $("entry-history-status").textContent = job.phase || "The final-stat refresh is continuing in the background.";
    await loadSettlementHealth();
    return;
  }
  const data = job.result || {};
  if (data.skipped) {
    $("entry-history-status").textContent = data.message || "A final stat refresh is already running.";
    return;
  }
  const imported = data.provider_refresh?.imported || 0;
  const linked = data.backfill?.provider_rows || 0;
  const settled = data.auto_check?.settled || 0;
  const corrected = data.result_review?.corrected || 0;
  const reviewed = data.result_review?.reviewed || 0;
  $("entry-history-status").textContent = `Final stat recheck complete: ${data.cleared_unknowns || 0} unknown legs cleared, ${data.unknown_after || 0} still unknown. ${imported} provider rows imported, ${linked} leg results linked, ${settled} pending settled, ${corrected}/${reviewed} previous results corrected.`;
  await Promise.allSettled([loadBets(), loadEntryProgress({ autoCheck: false, refreshProviders: false }), loadPerformance(), loadBacktest(), loadSettlementAudit(), loadAccuracyLab(), loadNotifications(), loadSettlementHealth()]);
}

async function createAutoPaperCalibrationEntries() {
  const sport = $("auto-paper-sport")?.value || "All Sports";
  const platform = $("auto-paper-platform")?.value || "Both";
  $("auto-paper-calibration-status").textContent = sport === "All Sports"
    ? "Building five $0-risk calibration cards for every sport with verified offers..."
    : `Building five $0-risk ${sport} calibration cards from weak confidence buckets...`;
  const started = await api("/api/entries/auto-paper-calibration/jobs", {
    method: "POST",
    body: JSON.stringify({
      platform,
      sport,
      leg_count: 2,
      max_entries: 5,
      standard_batch: true,
      prefer_confirmed: true,
      pregame_only: $("auto-paper-pregame-only")?.checked === true,
      dry_run: false,
    }),
  });
  const job = await waitForBackgroundJob(started, (current) => {
    const phase = current.phase || "Building calibration cards...";
    const waiting = current.status === "queued" || phase.startsWith("Waiting for ");
    $("auto-paper-calibration-status").textContent = waiting ? phase : `${phase} ${Number(current.progress || 0)}%`;
  });
  const data = job.result || {};
  const skippedText = (data.skipped || []).slice(0, 2).map((row) => escapeHtml(row.reason || "")).filter(Boolean).join(" ");
  const plan = (data.created_plan || []).map((legs) => `${Number(legs)}-leg`).join(", ");
  const diagnostics = data.board_diagnostics || {};
  const sportResults = (data.sport_results || []).map((row) => `
    <span class="status-pill ${Number(row.shortfall || 0) ? "status-warning" : "status-connected"}">${escapeHtml(row.sport)} ${Number(row.created_count || 0)}/5${(row.providers || []).length ? ` · ${(row.providers || []).map((provider) => `${escapeHtml(provider.platform)} ${Number(provider.created_count || 0)}`).join(" / ")}` : ""}</span>
  `).join("");
  $("auto-paper-calibration-status").innerHTML = `
    <strong>Created ${data.created_count} of ${data.requested_count || 5} $0-risk paper entries.</strong>${plan ? ` ${escapeHtml(plan)}.` : ""}
    <span class="subtle">Kelly shadow forecasts saved: ${Number(data.shadow_forecasts_saved || 0)}.</span>
    ${sportResults}
    ${(data.created || []).map((row) => `
      <span class="status-pill status-paper">${escapeHtml(row.target?.name || row.target?.type || "Target")}</span>
    `).join("") || (skippedText ? `<span class="subtle">${skippedText}</span>` : "")}
    ${data.shortfall ? `<span class="subtle">${Number(data.shortfall)} card${Number(data.shortfall) === 1 ? "" : "s"} could not be built. EdgeIQ found ${Number(diagnostics.eligible_same_day_props || 0)} unique same-day verified props across ${escapeHtml((diagnostics.sports || []).join(", ") || "no available sports")}; ${Number(diagnostics.pending_paper_cards || 0)} paper cards are already pending.</span>` : ""}
  `;
  $("entry-status").textContent = data.created_count
    ? `Created ${data.created_count} pending paper calibration entries.`
    : "No new paper entries created; current targets may already be covered.";
  await Promise.allSettled([loadPending(), loadBacktest(), loadDashboard(), loadAccuracyLab(), loadPaperCalibrationStatus()]);
}

function paperCalibrationCountdown(nextRunAt) {
  if (!nextRunAt) return "Automation is paused";
  const remaining = new Date(nextRunAt).getTime() - Date.now();
  if (remaining <= 0) return "Due now";
  const totalMinutes = Math.ceil(remaining / 60000);
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  if (days) return `${days}d ${hours}h`;
  return hours ? `${hours}h ${minutes}m` : `${minutes}m`;
}

async function loadPaperCalibrationStatus() {
  if (!$("paper-calibration-dashboard")) return;
  const data = await api("/api/entries/paper-calibration-status");
  const totals = data.totals || {};
  const sportRows = (data.sports || []).map((row) => `
    <article class="calibration-sport-progress">
      <div class="calibration-ring" style="--coverage:${Math.max(0, Math.min(100, Number(row.coverage || 0))) * 3.6}deg" aria-label="${escapeHtml(row.sport)} ${Number(row.created || 0)} of ${Number(row.target || 6)} cards">
        <span><strong>${Number(row.created || 0)}</strong><small>/ ${Number(row.target || 6)}</small></span>
      </div>
      <div class="calibration-sport-copy">
        <div class="suggestion-top"><strong>${escapeHtml(row.sport)}</strong><span class="status-pill ${Number(row.shortfall || 0) ? "status-warning" : "status-connected"}">${Number(row.shortfall || 0) ? `${Number(row.shortfall)} open` : "Complete"}</span></div>
        <p>${Number(row.waiting || 0)} waiting · ${Number(row.settled || 0)} settled · ${Number(row.blocked || 0)} blocked</p>
        ${Object.entries(row.line_coverage || {}).map(([kind, slot]) => `<p class="subtle"><strong>${escapeHtml(({standard:"Standard", goblin:"All Goblin", demon:"All Demon"})[kind])}</strong> · ${Number(slot.created)} recorded${slot.reason ? ` · ${escapeHtml(slot.reason)}` : ""}</p>`).join("")}
        <p class="subtle">60%+ model-rated card: ${Number(row.high_probability?.created || 0)
          ? `${Number(row.high_probability.best_card_probability || 0).toFixed(1)}% recorded`
          : "Not available today"}</p>
        <p class="subtle">High EdgeIQ score 90+ card: ${Number(row.high_score?.created || 0)
          ? `${Number(row.high_score.best_card_score || 0).toFixed(0)} score recorded`
          : "Not available today"}</p>
        <span class="subtle">${(row.providers || []).map((provider) => `${escapeHtml(provider.platform)} ${Number(provider.created_count || 0)}`).join(" · ") || "Provider mix appears after today's run."}</span>
      </div>
    </article>
  `).join("") || `<div class="calibration-empty"><strong>Ready for today's first calibration run</strong><span>Coverage appears here after verified sportsbook offers are available.</span></div>`;
  const alerts = (data.alerts || []).map((message) => `<div class="calibration-shortfall"><strong>Coverage notice</strong><span>${escapeHtml(message)}</span></div>`).join("");
  $("paper-calibration-dashboard").innerHTML = `
    <div class="calibration-dashboard-head">
      <div><p class="eyebrow">Daily Calibration</p><h3>Paper progress by sport</h3></div>
      <div class="calibration-next-run"><span>Next automatic run</span><strong id="paper-calibration-countdown">${paperCalibrationCountdown(data.next_run_at)}</strong><small>${data.scheduler_enabled ? formatDateTime(data.next_run_at) : "Scheduler disabled"}</small></div>
    </div>
    <div class="calibration-state-strip">
      <span><strong>${Number(totals.waiting || 0)}</strong><small>Waiting</small></span>
      <span><strong>${Number(totals.settled || 0)}</strong><small>Settled</small></span>
      <span class="${Number(totals.blocked || 0) ? "status-negative-text" : ""}"><strong>${Number(totals.blocked || 0)}</strong><small>Blocked</small></span>
    </div>
    <p class="calibration-explanation">${escapeHtml(data.explanation || "Paper results improve calibration without affecting bankroll.")}</p>
    <div class="calibration-sport-grid">${sportRows}</div>
    ${alerts}
  `;
  if (state.paperCalibrationCountdownTimer) window.clearInterval(state.paperCalibrationCountdownTimer);
  state.paperCalibrationCountdownTimer = window.setInterval(() => {
    const countdown = $("paper-calibration-countdown");
    if (countdown) countdown.textContent = paperCalibrationCountdown(data.next_run_at);
  }, 60000);
}

function renderSegmentList(segments, emptyText) {
  return (segments || []).map((segment) => `
    <div class="suggestion segment-card">
      <div class="suggestion-top">
        <strong>${segment.type}: ${segment.name}</strong>
        <span class="subtle">${segment.tracked} tracked</span>
      </div>
      <div class="metric-strip">
        <span><strong>${segment.wins}-${segment.losses}-${segment.pushes}</strong><small>Record</small></span>
        <span><strong>${pct(segment.win_rate)}</strong><small>${segment.basis === "leg_outcomes" ? "Verified Hit Rate" : "Win Rate"}</small></span>
        ${segment.basis === "leg_outcomes"
          ? `<span><strong>${segment.tracked}</strong><small>Verified Legs</small></span>`
          : `<span><strong>${money(segment.profit)}</strong><small>Profit</small></span><span><strong>${pct(segment.roi)}</strong><small>ROI</small></span>`}
      </div>
      <div class="card-action">${segment.action}</div>
    </div>
  `).join("") || `<div class="suggestion">${emptyText}</div>`;
}

async function loadPreferences() {
  const data = await api("/api/settings/preferences");
  const prefs = data.preferences || data;
  if ($("pref-display-name")) $("pref-display-name").value = prefs.display_name || "Joshua";
  $("pref-risk-style").value = prefs.risk_style || "balanced";
  $("pref-legs").value = prefs.preferred_legs || "2-3";
  $("pref-max-wager-pct").value = prefs.max_wager_pct || 5;
  $("pref-high-risk").checked = prefs.allow_high_risk !== false;
  $("pref-avoid-same-game").checked = prefs.avoid_same_game !== false;
  const audio = window.EdgeIQAudio?.settings() || { enabled: true, volume: 0.42 };
  $("pref-sound-effects").checked = audio.enabled;
  $("pref-sound-volume").value = Math.round(audio.volume * 100);
  $("preview-sound").disabled = !audio.enabled;
}

async function savePreferences(event) {
  event.preventDefault();
  const payload = {
    risk_style: $("pref-risk-style").value,
    preferred_legs: $("pref-legs").value,
    allow_high_risk: $("pref-high-risk").checked,
    avoid_same_game: $("pref-avoid-same-game").checked,
    max_wager_pct: Number($("pref-max-wager-pct").value || 5),
    default_platform: $("entry-platform").value,
    default_sport: $("props-sport").value,
    display_name: $("pref-display-name")?.value || "Joshua",
  };
  await api("/api/settings/preferences", { method: "POST", body: JSON.stringify(payload) });
  window.EdgeIQAudio?.save({
    enabled: $("pref-sound-effects").checked,
    volume: Number($("pref-sound-volume").value || 0) / 100,
  });
  $("preferences-status").textContent = "Preferences saved. Recommendations and guardrails now use this profile.";
  await loadCommandCenter();
}

async function loadAccuracyLab() {
  const data = await api("/api/analytics/accuracy-lab");
  $("accuracy-lab").innerHTML = `
    <div class="suggestion">
      <div class="suggestion-top">
        <strong>Audit Coverage</strong>
        <span class="subtle">${data.summary.audit_snapshots} snapshots</span>
      </div>
      <p>${data.summary.settled_entries} settled entries · ${data.summary.recommended_settled} recommended settled entries.</p>
    </div>
    ${data.confidence_buckets.map((bucket) => `
      <div class="suggestion compact-suggestion">
        <strong>Confidence ${bucket.label}</strong>
        <p>${bucket.entries} entries · ${bucket.wins}-${bucket.losses} · ${pct(bucket.win_pct)} win · avg confidence ${pct(bucket.avg_confidence)}</p>
      </div>
    `).join("")}
    ${(data.audit_trail || []).slice(0, 8).map((row) => `
      <div class="suggestion compact-suggestion">
        <div class="suggestion-top">
          <strong>Entry #${row.entry_id} · ${row.grade || "Ungraded"}</strong>
          <span class="subtle">${formatDateTime(row.placed_at)}</span>
        </div>
        <p>${row.result || "Pending"} · locked ${row.line_snapshot_count} legs · ${row.recommendation.action || "No action saved"}</p>
      </div>
    `).join("")}
  `;
}

function bindEvents() {
  setupDisplayModes();
  setupWorkspaces();
  setupEntryModes();
  window.EdgeIQStreaks?.setup({
    api, escapeHtml,
    draft: () => state.entryProps.map((prop) => ({
      player: prop.player, sport: prop.sport, stat: prop.stat, line: prop.line,
      direction: prop.direction, game: prop.game || "", game_time: prop.game_time || "",
      platform: prop.platform || $("entry-platform").value,
    })),
  });
  setupProviderGeneratorTabs();
  setupProviderGeneratorFilters();
  setupEntryOptions();
  setupEntryBuilderSteps();
  updateEntryStatSuggestions();
  setupPerformanceDetails();
  setupButtonSounds();
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const more = document.querySelector(".consumer-more[open]");
    if (more) {
      more.open = false;
      more.querySelector("summary")?.focus();
    }
  });
  document.addEventListener("click", (event) => {
    const more = document.querySelector(".consumer-more");
    if (more && !more.contains(event.target)) more.open = false;
    const systemButton = event.target.closest("[data-more-target]");
    if (systemButton) {
      const target = $(systemButton.dataset.moreTarget);
      if (target) {
        setView(target.closest(".view").id);
        if (target.id === "data-health-list") loadDataHealth().catch(() => {
          target.textContent = "Provider health could not load. Try Refresh.";
        });
        for (let parent = target.parentElement; parent; parent = parent.parentElement) {
          if (parent.tagName === "DETAILS") parent.open = true;
        }
        more.open = false;
        target.setAttribute("tabindex", "-1");
        target.focus({ preventScroll: true });
        target.scrollIntoView({ block: "center" });
      }
    }
    const button = event.target.closest("[data-workspace-jump]");
    if (button) jumpToWorkspace(button);
    const opportunityButton = event.target.closest("[data-focus-opportunity-board]");
    if (opportunityButton) focusOpportunityBoard();
  });
  document.querySelectorAll(".nav-item").forEach((button) => {
    button.addEventListener("click", () => setView(button.dataset.view));
  });
  document.querySelectorAll("[data-view-shortcut]").forEach((button) => {
    button.addEventListener("click", () => {
      setView(button.dataset.viewShortcut);
      const more = button.closest(".consumer-more");
      if (more) more.open = false;
    });
  });
  document.querySelectorAll("[data-phone-scan]").forEach((button) => {
    button.addEventListener("click", () => withButtonBusy(button, "Scanning...", startDailyBriefingScan));
  });
  document.querySelectorAll("[data-phone-install]").forEach((button) => {
    button.addEventListener("click", () => {
      button.closest(".consumer-more")?.removeAttribute("open");
      return installPwa();
    });
  });
  $("refresh-all").addEventListener("click", () => withButtonBusy("refresh-all", "Refreshing...", () => loadAll({ refresh: true })));
  $("install-app").addEventListener("click", installPwa);
  $("dismiss-install-hint").addEventListener("click", () => {
    window.localStorage.setItem("edgeiq-install-dismissed", "1");
    $("install-hint").hidden = true;
  });
  $("refresh-daily-briefing").addEventListener("click", () => withButtonBusy("refresh-daily-briefing", "Scanning...", () => startDailyBriefingScan({ refreshProviders: true })).catch(() => {}));
  $("briefing-schedule")?.addEventListener("toggle", (event) => {
    if (event.target.open) loadBriefingSchedule();
  });
  $("save-briefing-schedule")?.addEventListener("click", () => withButtonBusy("save-briefing-schedule", "Saving...", saveBriefingSchedule));
  $("refresh-today-providers")?.addEventListener("click", () => withButtonBusy("refresh-today-providers", "Refreshing...", refreshTodayProviders));
  $("today-sport")?.addEventListener("change", () => {
    const sport = $("today-sport").value;
    if ($("props-sport")) $("props-sport").value = sport;
    state.dailyScanAutoStartedFor = "";
    $("daily-briefing-status").textContent = `Loading ${sport} for Today...`;
    loadDailyBriefing();
    loadDailyScanStatus();
  });
  $("props-sport")?.addEventListener("change", () => {
    if ($("today-sport")) $("today-sport").value = $("props-sport").value;
  });
  $("refresh-command-center").addEventListener("click", () => withButtonBusy("refresh-command-center", "Checking...", loadCommandCenter));
  $("refresh-advantage-center").addEventListener("click", () => withButtonBusy("refresh-advantage-center", "Checking...", loadAdvantageCenter));
  $("refresh-data-health").addEventListener("click", () => withButtonBusy("refresh-data-health", "Checking...", loadDataHealth));
  $("refresh-runtime-status")?.addEventListener("click", () => withButtonBusy("refresh-runtime-status", "Checking...", loadRuntimeStatus));
  $("backup-database").addEventListener("click", () => withButtonBusy("backup-database", "Backing up...", () => manageDatabase("backup")));
  $("export-database").addEventListener("click", () => withButtonBusy("export-database", "Exporting...", () => manageDatabase("export")));
  $("compact-board-history").addEventListener("click", () => withButtonBusy("compact-board-history", "Checking...", optimizeBoardHistory));
  $("refresh-notifications").addEventListener("click", () => withButtonBusy("refresh-notifications", "Checking...", loadNotifications));
  $("notification-center-toggle")?.addEventListener("click", () => {
    const drawer = $("notification-center-drawer");
    drawer.hidden = !drawer.hidden;
    $("notification-center-toggle").setAttribute("aria-expanded", drawer.hidden ? "false" : "true");
    if (!drawer.hidden) loadNotifications();
  });
  $("notification-center-close")?.addEventListener("click", () => {
    $("notification-center-drawer").hidden = true;
    $("notification-center-toggle").setAttribute("aria-expanded", "false");
  });
  $("refresh-research-history")?.addEventListener("click", () => withButtonBusy("refresh-research-history", "Loading...", loadResearchHistory));
  $("sync-season-history")?.addEventListener("click", () => withButtonBusy("sync-season-history", "Starting...", syncSeasonHistory));
  $("refresh-product-analytics")?.addEventListener("click", () => withButtonBusy("refresh-product-analytics", "Loading...", loadProductAnalytics));
  $("refresh-deploy-readiness").addEventListener("click", () => withButtonBusy("refresh-deploy-readiness", "Checking...", loadDeployReadiness));
  $("run-daily-refresh").addEventListener("click", () => withButtonBusy("run-daily-refresh", "Running...", runDailyRefresh));
  $("refresh-timing-alerts").addEventListener("click", () => withButtonBusy("refresh-timing-alerts", "Checking...", loadTimingAlerts));
  ["timing-min-confidence", "timing-min-ev", "timing-alert-type", "timing-hide-outliers"].forEach((id) => {
    $(id).addEventListener("change", loadTimingAlerts);
  });
  $("refresh-progress").addEventListener("click", () => withButtonBusy("refresh-progress", "Checking...", () => loadEntryProgress({ autoCheck: true, refreshProviders: true })));
  $("track-refresh").addEventListener("click", () => withButtonBusy("track-refresh", "Checking...", refreshTrackProgress));
  $("sync-now").addEventListener("click", () => withButtonBusy("sync-now", "Syncing...", runSync));
  $("refresh-games").addEventListener("click", () => withButtonBusy("refresh-games", "Loading...", () => loadTrendingGames()));
  $("ask-ai-parlay").addEventListener("click", () => withButtonBusy("ask-ai-parlay", "Building…", askAiParlay));
  $("ai-parlay-load-games").addEventListener("click", () => withButtonBusy("ai-parlay-load-games", "Loading…", loadAskParlayGames));
  const resetAskGames = () => {
    $("ai-parlay-games").replaceChildren();
    $("ai-parlay-game-filter").hidden = true;
  };
  $("ai-parlay-platform").addEventListener("change", resetAskGames);
  $("ai-parlay-ev").addEventListener("change", () => {
    if (!$("ai-parlay-ev").checked) return;
    $("ai-parlay-standard").checked = true;
    if ($("ai-parlay-platform").value !== "PrizePicks") {
      $("ai-parlay-platform").value = "PrizePicks";
      resetAskGames();
    }
  });
  $("props-platform").addEventListener("change", () => {
    if (!$("ai-parlay-platform").value) resetAskGames();
  });
  $("ai-parlay-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) $("ask-ai-parlay").click();
  });
  document.querySelectorAll("[data-ai-prompt]").forEach((button) => {
    button.addEventListener("click", () => {
      $("ai-parlay-input").value = button.dataset.aiPrompt;
      $("ask-ai-parlay").click();
    });
  });
  $("load-props").addEventListener("click", () => withButtonBusy("load-props", "Loading...", loadProps));
  $("prop-sport").addEventListener("change", () => {
    resetEntryPostedOffers();
    $("prop-player").value = "";
    $("prop-team").value = "";
    entryState.invalidatePlayerLookup();
    entryState.clearPlayerSelection();
    entryState.playerDirectory = [];
    $("entry-player-options").innerHTML = "";
    updateEntryStatSuggestions();
    loadEntryPlayerDirectory().catch((error) => {
      $("entry-player-lookup-status").textContent = humanizeErrorText(error.message);
    });
  });
  $("prop-player").addEventListener("input", () => {
    resetEntryPostedOffers();
    entryState.invalidatePlayerLookup();
    entryState.clearPlayerSelection();
    applyEntryPlayerSelection();
    window.clearTimeout(entryPlayerLookupTimer);
    const query = $("prop-player").value.trim();
    entryPlayerLookupTimer = window.setTimeout(() => {
      if (query.length >= 2) {
        loadEntryPlayerDirectory(query).catch((error) => {
          $("entry-player-lookup-status").textContent = humanizeErrorText(error.message);
        });
      }
    }, 220);
  });
  $("prop-player").addEventListener("change", applyEntryPlayerSelection);
  $("entry-find-offers")?.addEventListener("click", () => withButtonBusy("entry-find-offers", "Checking...", loadEntryPostedOffers).catch((error) => {
    $("entry-offer-status").textContent = `Posted offers could not be loaded: ${humanizeErrorText(error.message)}`;
  }));
  $("entry-use-offer")?.addEventListener("click", () => {
    const offer = entryPostedOffers[Number($("entry-posted-offers").value)];
    if (offer) addFeedProp(offer);
  });
  $("prop-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const prop = propFromForm();
    if (!prop.sport) {
      $("entry-status").textContent = "Choose a sport before selecting a player.";
      return;
    }
    if (!prop.player || $("prop-line").value.trim() === "" || !Number.isFinite(prop.line)) {
      $("entry-status").textContent = "Enter a player name and a numeric line before adding this prop.";
      playCircuitSound("warning");
      return;
    }
    if (prop.game_time === null) {
      $("entry-status").textContent = "Enter a valid game start time, or leave it blank for EdgeIQ to match the schedule.";
      return;
    }
    if (state.entryProps.some((existing) => sameEntryMarket(existing, prop))) {
      $("entry-status").textContent = "This player, stat, and line are already on the entry. Edit the existing leg instead.";
      playCircuitSound("warning");
      return;
    }
    const maximumLegs = providerMaximumLegs(prop.platform);
    if (state.entryProps.length >= maximumLegs) {
      $("entry-status").textContent = `${prop.platform} entries support at most ${maximumLegs} legs.`;
      playCircuitSound("warning");
      return;
    }
    const entryDefaults = {
      platform: $("entry-platform").value,
      mode: $("entry-mode").value,
      wager: $("entry-wager").value,
      multiplier: $("entry-multiplier").value,
      payoutType: $("entry-payout-type").value,
      sport: $("prop-sport").value,
    };
    invalidateEntryReview();
    state.recommendationOrigin = false;
    state.entryProps.push(prop);
    $("prop-form").reset();
    $("entry-platform").value = entryDefaults.platform;
    $("entry-mode").value = entryDefaults.mode;
    $("entry-wager").value = entryDefaults.wager;
    $("entry-multiplier").value = entryDefaults.multiplier || "3";
    $("entry-payout-type").value = entryDefaults.payoutType || "standard";
    $("prop-sport").value = entryDefaults.sport;
    $("prop-player").disabled = false;
    $("prop-player").placeholder = `Search ${entryDefaults.sport} players`;
    entryState.invalidatePlayerLookup();
    entryState.clearPlayerSelection();
    renderEntryProps();
  });
  $("entry-platform").addEventListener("change", () => {
    resetEntryPostedOffers();
    const platform = $("entry-platform").value;
    const sourcePlatforms = entrySourcePlatforms();
    if (sourcePlatforms.length === 1 && sourcePlatforms[0] !== platform) {
      $("entry-platform").value = sourcePlatforms[0];
      $("entry-status").textContent = `These legs came from ${sourcePlatforms[0]}. Clear them before building a ${platform} entry.`;
      playCircuitSound("warning");
      return;
    }
    invalidateEntryReview();
    syncEntryActionLabels();
    state.recommendationOrigin = false;
    renderEntryProps();
    $("entry-status").textContent = `New props will be validated against ${platform}.`;
  });
  $("entry-mode").addEventListener("change", () => {
    invalidateEntryReview();
    syncEntryActionLabels();
    renderEntryReviewOverview();
    $("entry-status").textContent = $("entry-mode").value === "paper"
      ? "Paper mode selected. Analyze, then save a zero-wager calibration entry."
      : "Paid mode selected. Analyze again to run provider EV and release checks.";
  });
  ["entry-wager", "entry-multiplier", "entry-payout-tiers", "entry-payout-blanks", "entry-payout-promotion"].forEach((id) => {
    $(id)?.addEventListener("input", () => {
      invalidateEntryReview();
      renderEntryReviewOverview();
      $("entry-status").textContent = "Entry terms changed. Analyze again before saving.";
    });
  });
  $("entry-provider-balance")?.addEventListener("input", () => {
    clearPreparedHandoff();
    $("entry-status").textContent = "PrizePicks balance changed. Prepare the handoff again.";
  });
  $("entry-payout-type")?.addEventListener("change", () => {
    syncEntryPayoutTiers();
    invalidateEntryReview();
    renderEntryReviewOverview();
    $("entry-status").textContent = "Payout type changed. Analyze again before saving.";
  });
  $("analyze-entry").addEventListener("click", () => withButtonBusy("analyze-entry", "Analyzing...", analyzeEntry));
  $("ai-review-entry").addEventListener("click", reviewEntryWithAi);
  $("prepare-handoff").addEventListener("click", () => withButtonBusy("prepare-handoff", "Preparing...", prepareEntryHandoff));
  $("place-entry").addEventListener("click", (event) => placeEntryFromButton(event.currentTarget));
  syncEntryActionLabels();
  $("clear-entry").addEventListener("click", () => {
    invalidateEntryReview();
    state.entryProps = [];
    state.recommendationOrigin = false;
    $("entry-handoff").classList.add("muted-card");
    $("entry-handoff").textContent = "No handoff prepared yet.";
    renderEmptyEntryAnalysis();
    renderEntryProps();
  });
  $("generate-confirmed-entries").addEventListener("click", () => withButtonBusy("generate-confirmed-entries", "Building...", loadConfirmedEntries));
  $("generate-prizepicks").addEventListener("click", () => withButtonBusy(
    "generate-prizepicks",
    "Building...",
    () => loadProviderSuggestions("PrizePicks", "prizepicks-generator-sport", "prizepicks-generator-legs", "prizepicks-suggestions-list"),
  ));
  $("generate-underdog").addEventListener("click", () => withButtonBusy(
    "generate-underdog",
    "Building...",
    () => loadProviderSuggestions("Underdog", "underdog-generator-sport", "underdog-generator-legs", "underdog-suggestions-list"),
  ));
  $("generate-draftkings").addEventListener("click", () => withButtonBusy(
    "generate-draftkings",
    "Building...",
    () => loadProviderSuggestions("DraftKings Pick6", "draftkings-generator-sport", "draftkings-generator-legs", "draftkings-suggestions-list"),
  ));
  $("generate-sleeper").addEventListener("click", () => withButtonBusy(
    "generate-sleeper",
    "Building...",
    () => loadProviderSuggestions("Sleeper", "sleeper-generator-sport", "sleeper-generator-legs", "sleeper-suggestions-list"),
  ));
  $("run-optimizer").addEventListener("click", () => withButtonBusy("run-optimizer", "Optimizing...", () => runOptimizer(false)));
  $("run-portfolio-batch").addEventListener("click", () => withButtonBusy("run-portfolio-batch", "Diversifying...", () => runOptimizer(true)));
  $("refresh-portfolio-lines").addEventListener("click", () => withButtonBusy("refresh-portfolio-lines", "Refreshing...", refreshPortfolioLines));
  $("ask-copilot").addEventListener("click", () => withButtonBusy("ask-copilot", "Researching...", askCopilot));
  document.querySelectorAll("[data-copilot-mode]").forEach((button) => button.addEventListener("click", () => {
    copilotResponseMode = button.dataset.copilotMode;
    document.querySelectorAll("[data-copilot-mode]").forEach((option) => {
      option.setAttribute("aria-pressed", String(option === button));
    });
    if (lastCopilotResponse) renderCopilotResponse(lastCopilotResponse);
  }));
  $("evaluate-copilot-model").addEventListener("click", () => withButtonBusy("evaluate-copilot-model", "Checking...", evaluateCopilotModel));
  document.querySelectorAll("[data-copilot-prompt]").forEach((button) => {
    button.addEventListener("click", () => {
      $("copilot-question").value = button.dataset.copilotPrompt;
      askCopilot();
    });
  });
  $("refresh-sportsbook-sync").addEventListener("click", () => withButtonBusy("refresh-sportsbook-sync", "Checking...", loadSportsbookSync));
  $("refresh-trending-props").addEventListener("click", () => withButtonBusy("refresh-trending-props", "Loading...", loadTrendingProps));
  $("trending-props-sport").addEventListener("change", (event) => { event.target.dataset.userSelected = "true"; });
  $("send-selected-trending").addEventListener("click", () => sendSelectedTrendingProps());
  $("generate-past-hits")?.addEventListener("click", () => withButtonBusy("generate-past-hits", "Checking...", loadPastHitsCard));
  $("replace-with-trending").addEventListener("click", () => sendSelectedTrendingProps(true));
  $("clear-selected-trending").addEventListener("click", clearTrendingPropSelection);
  $("refresh-pending").addEventListener("click", () => withButtonBusy("refresh-pending", "Checking...", loadPending));
  $("classify-default-wagers").addEventListener("click", () => withButtonBusy("classify-default-wagers", "Classifying...", classifyDefaultWagers));
  $("save-dnp-handling").addEventListener("click", saveDnpSetting);
  $("auto-check-entries").addEventListener("click", () => withButtonBusy("auto-check-entries", "Checking...", autoCheckEntries));
  $("expedite-entries").addEventListener("click", () => withButtonBusy("expedite-entries", "Clearing...", expediteEntries));
  $("line-shop-form").addEventListener("submit", shopLines);
  $("research-context-form").addEventListener("submit", runFullResearch);
  $("research-context-player")?.addEventListener("input", refreshResearchSuggestions);
  $("research-context-player")?.addEventListener("change", refreshResearchSuggestions);
  $("research-context-stat")?.addEventListener("input", refreshResearchSuggestions);
  $("research-context-sport")?.addEventListener("change", () => {
    clearResearchMatchup();
    refreshResearchSuggestions();
  });
  $("clear-research-matchup")?.addEventListener("click", clearResearchMatchup);
  $("retry-research-matchup")?.addEventListener("click", () => {
    if (researchMatchup) loadResearchMatchup(researchMatchup.sport, researchMatchup.game, researchMatchup.start);
  });
  $("research-matchup-player")?.addEventListener("change", (event) => {
    $("research-context-player").value = event.target.value;
    $("research-context-stat").value = "";
    $("research-context-line").value = "";
    refreshResearchSuggestions();
  });
  $("research-context-platform")?.addEventListener("change", refreshResearchSuggestions);
  ["props-platform", "entry-platform", "research-context-platform"].forEach((id) => {
    $(id)?.addEventListener("change", () => {
      if (state.providerHealth) renderGlobalHealthStrip(state.providerHealth.providers, state.providerHealth.summary, state.providerHealth.operations);
    });
  });
  $("sharp-consensus-form").addEventListener("submit", loadSharpConsensus);
  $("hedge-form").addEventListener("submit", calculateHedge);
  $("middle-form").addEventListener("submit", calculateMiddle);
  $("ev-scanner-form").addEventListener("submit", runEvScanner);
  $("load-clv").addEventListener("click", loadClvReport);
  $("alert-delivery-form").addEventListener("submit", saveAlertDeliverySettings);
  $("test-alert-delivery").addEventListener("click", () => withButtonBusy("test-alert-delivery", "Testing...", testAlertDelivery));
  $("load-import-wizard").addEventListener("click", loadImportWizard);
  $("ev-form").addEventListener("submit", calculateEv);
  $("line-movement-form").addEventListener("submit", loadLineMovement);
  $("hit-rate-form").addEventListener("submit", estimateHitRate);
  $("projection-assist-form").addEventListener("submit", assistProjection);
  $("final-stats-form").addEventListener("submit", importFinalStats);
  $("upload-analyzer-form").addEventListener("submit", analyzeUpload);
  $("bet-history-form").addEventListener("submit", importBetHistory);
  $("refresh-grading-report").addEventListener("click", () => withButtonBusy("refresh-grading-report", "Checking...", loadGradingReport));
  $("refresh-settlement-audit").addEventListener("click", () => withButtonBusy("refresh-settlement-audit", "Refreshing...", loadSettlementAudit));
  $("preview-settlement-repair").addEventListener("click", () => withButtonBusy("preview-settlement-repair", "Previewing...", previewFinalStatsRepair));
  $("refresh-loss-review").addEventListener("click", () => withButtonBusy("refresh-loss-review", "Reviewing...", loadLossReview));
  $("open-screenshot-import").addEventListener("click", openScreenshotImport);
  $("bet-form").addEventListener("submit", saveBet);
  $("bankroll-transaction-form").addEventListener("submit", saveBankrollTransaction);
  $("refresh-bets").addEventListener("click", () => withButtonBusy("refresh-bets", "Checking...", loadBets));
  $("ledger-filters")?.addEventListener("submit", (event) => {
    event.preventDefault();
    ledgerFilters = new URLSearchParams([...new FormData(event.currentTarget)].filter(([, value]) => value));
    loadLedgerPage();
  });
  $("ledger-filters")?.addEventListener("reset", () => {
    ledgerFilters = new URLSearchParams();
    loadLedgerPage();
  });
  $("ledger-prev")?.addEventListener("click", () => loadLedgerPage(Math.max(0, ledgerOffset - ledgerPageSize)));
  $("ledger-next")?.addEventListener("click", () => loadLedgerPage(ledgerOffset + ledgerPageSize));
  document.querySelectorAll(".recheck-final-stats").forEach((button) => {
    button.addEventListener("click", () => withButtonBusy(button, "Checking...", recheckFinalStats));
  });
  $("refresh-backtest").addEventListener("click", () => {
    void withButtonBusy("refresh-backtest", "Refreshing...", loadBacktest).catch(() => {});
  });
  $("refresh-performance").addEventListener("click", () => withButtonBusy("refresh-performance", "Refreshing...", () => loadPerformance({ refresh: true })));
  $("retry-performance")?.addEventListener("click", () => {
    void loadPerformance().catch(() => {});
  });
  $("refresh-yesterday-hits")?.addEventListener("click", () => withButtonBusy("refresh-yesterday-hits", "Refreshing...", loadYesterdayHits));
  $("load-board-evidence").addEventListener("click", () => withButtonBusy("load-board-evidence", "Loading...", loadCompleteBoardEvidence));
  $("refresh-calibration-data").addEventListener("click", () => withButtonBusy("refresh-calibration-data", "Refreshing...", refreshCalibrationData));
  $("repair-data-integrity").addEventListener("click", () => withButtonBusy("repair-data-integrity", "Scanning...", repairDataIntegrity));
  $("auto-paper-calibration").addEventListener("click", () => withButtonBusy("auto-paper-calibration", "Creating...", createAutoPaperCalibrationEntries));
  $("refresh-accuracy-lab").addEventListener("click", () => withButtonBusy("refresh-accuracy-lab", "Checking...", loadAccuracyLab));
  $("preferences-form").addEventListener("submit", savePreferences);
  $("preview-sound").addEventListener("click", () => {
    window.EdgeIQAudio?.save({
      enabled: $("pref-sound-effects").checked,
      volume: Number($("pref-sound-volume").value || 0) / 100,
    });
    playCircuitSound("success");
  });
  $("pref-sound-effects").addEventListener("change", (event) => {
    $("preview-sound").disabled = !event.target.checked;
  });
  $("watchlist-form").addEventListener("submit", saveWatchlistItem);
  $("boost-form").addEventListener("submit", analyzeBoost);
  $("bankroll-strategy-form").addEventListener("submit", saveBankrollStrategy);
  document.querySelectorAll("[data-close-drawer]").forEach((button) => {
    button.addEventListener("click", closeExplanationDrawer);
  });
  $("mobile-slip-toggle").addEventListener("click", toggleMobileSlip);
  $("mobile-analyze-entry").addEventListener("click", () => withButtonBusy("mobile-analyze-entry", "Analyzing...", mobileAnalyzeEntry));
  $("mobile-place-entry").addEventListener("click", mobilePlaceEntry);
  $("mobile-slip-wager").addEventListener("input", () => {
    $("entry-wager").value = $("mobile-slip-wager").value;
    invalidateEntryReview();
  });
  $("mobile-slip-multiplier").addEventListener("input", () => {
    $("entry-multiplier").value = $("mobile-slip-multiplier").value;
    invalidateEntryReview();
  });
  $("onboarding-form").addEventListener("submit", saveOnboarding);
  $("onboarding-skip").addEventListener("click", skipOnboarding);
  $("onboarding-upload-history").addEventListener("click", openHistoryUploadFromOnboarding);
}

function startLiveEntryPolling() {
  window.setInterval(() => {
    if (document.hidden) return;
    loadEntryProgress({ autoCheck: false, refreshProviders: false, marketDetail: false }).catch((error) => {
      console.warn("Live entry progress polling failed", error);
    });
  }, 60000);
}

async function loadDeferredSignals() {
  const root = document.querySelector('[data-workspace="decision-desk"]');
  if (!root?.closest(".view")?.classList.contains("active")) return;
  const activeTab = root?.querySelector("[data-workspace-tab].active");
  if (root && activeTab) loadWorkspacePaneData(root, activeTab.dataset.workspaceTab);
}

async function loadAll(options = {}) {
  syncDefaultInputs();
  loadDailyBriefing().catch((error) => {
    $("daily-briefing-status").textContent = `Today's briefing could not load: ${error.message}`;
  });
  const essentials = await Promise.allSettled([loadDashboard()]);
  const failure = essentials.find((result) => result.status === "rejected");
  if (failure) {
    handleLoadError(failure.reason);
    return;
  }
  hideRuntimeNotice();

  const runBackgroundLoads = () => {
    if (state.backgroundLoadPromise) return;
    const backgroundTasks = options.refresh
      ? [loadDailyScanStatus(), loadRuntimeStatus(), loadDataHealth(), loadNotifications(), loadProductAnalytics(), loadPerformance(), loadSettlementAudit()]
      : [
          loadModelHealth(), loadDailyScanStatus(), loadRuntimeStatus(), loadProviderStatus(), loadNotifications(), loadProductAnalytics(),
        ];
    state.backgroundLoadPromise = Promise.allSettled(backgroundTasks).then((results) => {
      const backgroundFailure = results.find((result) => result.status === "rejected");
      if (backgroundFailure) console.warn("Background EdgeIQ panel refresh failed", backgroundFailure.reason);
    }).finally(() => { state.backgroundLoadPromise = null; });
  };
  if (options.refresh) {
    runBackgroundLoads();
  } else if (!state.backgroundLoadScheduled) {
    state.backgroundLoadScheduled = true;
    window.setTimeout(() => {
      state.backgroundLoadScheduled = false;
      if ($("dashboard")?.classList.contains("active")) runBackgroundLoads();
    }, 1800);
  }

  if (!state.ledgerLoadScheduled) {
    state.ledgerLoadScheduled = true;
    deferWork(() => {
      Promise.allSettled([
        loadEntryProgress({ autoCheck: false, refreshProviders: false, marketDetail: false }),
      ]).then((results) => {
        const backgroundFailure = results.find((result) => result.status === "rejected");
        if (backgroundFailure) console.warn("Deferred EdgeIQ ledger refresh failed", backgroundFailure.reason);
      });
    }, 2500);
  }

  if (!state.deferredSignalsScheduled) {
    state.deferredSignalsScheduled = true;
    deferWork(() => { loadDeferredSignals(); }, 5000);
  }
}

ensureEsportsOptions();
registerPwa();
bindEvents();
applyViewFromUrl();
showOnboardingIfNeeded();
showInitialSkeletons();
loadAll();
startLiveEntryPolling();
