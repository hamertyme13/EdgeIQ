(function () {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const escape = (value) => String(value ?? "").replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[character]);
  const percent = (value) => `${(Number(value || 0) * 100).toFixed(1)}%`;
  let activeLoad = 0;
  let briefingProps = [];
  let scorecardRequest = 0;

  async function loadScorecard() {
    const output = byId("game-forecast-scorecard");
    if (!output?.parentElement.open) return;
    const sport = byId("game-intelligence-sport").value;
    const sequence = ++scorecardRequest;
    output.textContent = `Loading ${sport} forecast results...`;
    try {
      const data = await request(`/api/game-intelligence/evaluation?sport=${encodeURIComponent(sport)}`);
      if (sequence !== scorecardRequest || sport !== byId("game-intelligence-sport").value) return;
      const comparisons = data.baseline_comparisons || {};
      const n = Number(data.promotion_evidence?.holdout_games || 0);
      output.innerHTML = n ? `<p>${escape(sport)} · ${n} later settled games. Lower Brier scores are better.</p>
        <dl class="game-team-context">${[
          ["Challenger", data.metrics], ["Market baseline", comparisons.market?.baseline],
          ["Historical baseline", comparisons.historical?.baseline],
        ].map(([label, row]) => `<div><dt>${label}</dt><dd>${metric(row?.brier_score, (score) => score.toFixed(4))}</dd></div>`).join("")}</dl>
        <p class="subtle">Scores use the same holdout games. A lower score alone does not qualify the challenger for promotion.</p>`
        : `<p>No later settled ${escape(sport)} games have all three forecasts available for a fair comparison yet.</p>`;
    } catch {
      if (sequence === scorecardRequest) output.textContent = "Forecast results could not load. Close and reopen the scorecard to retry.";
    }
  }

  function sameGame(prediction, scheduled) {
    const aliases = { laclippers: "losangelesclippers", lalakers: "losangeleslakers", nyknicks: "newyorkknicks" };
    const teams = (row) => [row.away_team, row.home_team]
      .map((team) => {
        const key = String(team || "").toLowerCase().replace(/[^a-z0-9]/g, "");
        return aliases[key] || key;
      })
      .sort().join("|");
    if (!prediction?.away_team || !prediction?.home_team || !scheduled?.away_team || !scheduled?.home_team) return false;
    if (teams(prediction) !== teams(scheduled)) return false;
    const predictedStart = Date.parse(prediction.game_start || prediction.game_time || "");
    const scheduledStart = Date.parse(scheduled.game_time || "");
    return !Number.isFinite(predictedStart) || !Number.isFinite(scheduledStart)
      || Math.abs(predictedStart - scheduledStart) <= 2 * 60 * 60 * 1000;
  }

  function selectSportFromBriefing(briefing) {
    briefingProps = briefing?.top_opportunities || [];
    const select = byId("game-intelligence-sport");
    if (!select || select.dataset.userSelected === "true") return;
    const choices = new Set([...select.options].map((option) => option.value));
    const gameCounts = new Map();
    for (const game of briefing?.games_today || []) {
      const sport = String(game.sport || "").toUpperCase();
      if (choices.has(sport)) gameCounts.set(sport, (gameCounts.get(sport) || 0) + 1);
    }
    const activeGameSport = [...gameCounts].sort((a, b) => b[1] - a[1])[0]?.[0];
    const slateSport = [...(briefing?.summary?.slate || [])]
      .filter((row) => choices.has(row.sport) && Number(row.games || 0) > 0)
      .sort((a, b) => Number(b.games || 0) - Number(a.games || 0))[0]?.sport;
    const todaySport = byId("today-sport")?.value;
    const month = new Date().getMonth();
    const seasonalDefault = month >= 9 || month <= 3 ? "NBA" : "MLB";
    select.value = (choices.has(todaySport) ? todaySport : "") || activeGameSport || slateSport || seasonalDefault;
  }

  async function request(path, options = {}) {
    if (window.EdgeIQApi?.api) return window.EdgeIQApi.api(path, options);
    const { timeoutMs = 5000, ...fetchOptions } = options;
    const response = await fetch(path, { ...fetchOptions, signal: AbortSignal.timeout(timeoutMs) });
    if (!response.ok) throw new Error("Game Intelligence could not load right now.");
    return response.json();
  }

  async function waitForJob(job, isCurrent = () => true) {
    let current = job;
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline && ["queued", "running", "canceling"].includes(current.status)) {
      const status = byId("game-intelligence-status");
      if (status && isCurrent()) status.textContent = `${current.phase || "Refreshing games..."} ${Number(current.progress || 0)}%`;
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
      if (!isCurrent()) return current;
      current = await request(`/api/jobs/${encodeURIComponent(current.job_id)}`, { timeoutMs: 5000 });
      if (!isCurrent()) return current;
    }
    if (current.status === "failed") throw new Error(current.error || "Game predictions could not be refreshed.");
    if (current.status === "canceled") throw new Error("The game refresh was canceled.");
    return current;
  }

  function startLabel(value) {
    const date = new Date(value || "");
    return Number.isNaN(date.getTime()) ? "Start time unavailable" :
      new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit", timeZoneName: "short" }).format(date);
  }

  function metric(value, format = (number) => number.toFixed(1)) {
    return value == null || value === "" || !Number.isFinite(Number(value)) ? "Unavailable" : format(Number(value));
  }

  function researchButton(sport, game) {
    return sport && game ? `<section data-game-prop-panel data-sport="${escape(sport)}" data-game="${escape(game)}">
      <p data-game-prop-summary>Checking player coverage...</p>
      <div class="button-row"><button class="secondary game-to-props" type="button" data-game-to-props data-sport="${escape(sport)}" data-game="${escape(game)}">Explore Props</button>
      <button class="secondary" type="button" data-game-build disabled>Build for This Game</button></div>
      <div data-game-prop-examples></div></section>` : "";
  }

  async function populateCoverage(list, loadId) {
    const panels = [...list.querySelectorAll("[data-game-prop-panel]")];
    const work = panels.map((panel) => ({ panel, start: panel.closest("article")?.dataset.gameStart }));
    const worker = async () => {
      while (work.length && loadId === activeLoad) {
        const { panel, start } = work.shift();
        const summary = panel.querySelector("[data-game-prop-summary]");
        const { sport, game } = panel.dataset;
        try {
          if (!start) throw new Error("Missing game time.");
          const query = new URLSearchParams({ sport, game, start });
          const data = await request(`/api/research/matchup-offers?${query}`, { timeoutMs: 5000 });
          if (loadId !== activeLoad) return;
          const offers = (data.offers || []).filter(offer => offer.player);
          const playerKey = offer => offer.player_key || offer.player.trim().toLowerCase();
          const players = new Set(offers.map(playerKey));
          const books = new Map();
          for (const offer of offers) {
            if (!offer.platform) continue;
            if (!books.has(offer.platform)) books.set(offer.platform, new Set());
            books.get(offer.platform).add(playerKey(offer));
          }
          const observed = Math.max(0, ...offers.map((row) => Date.parse(row.provider_offer_verified_at || row.provider_offer_observed_at || "") || 0));
          const age = observed ? ` · latest offer ${Math.max(0, Math.floor((Date.now() - observed) / 60000))}m ago` : " · offer age unavailable";
          const canBuild = [...books.values()].some(pool => pool.size >= 2);
          summary.textContent = players.size
            ? `${players.size} listed player${players.size === 1 ? "" : "s"} · ${[...books].map(([book, pool]) => `${book}: ${pool.size}`).join(" · ") || "platform unavailable"}${age}`
            : "No saved offers for this matchup. Refresh providers for new lines.";
          const button = panel.querySelector("[data-game-build]");
          button.disabled = !canBuild;
          button.title = canBuild ? "Filters may narrow coverage." : "At least two players on one platform are needed.";
          if (players.size && !canBuild) summary.textContent += " · Need two players on one platform.";
          button.onclick = () => document.dispatchEvent(new CustomEvent("edgeiq:build-for-game", { detail: { sport, offers } }));
          const seen = new Set();
          const examples = [];
          for (const forecast of briefingProps) {
            const offer = offers.find((row) => row.player === forecast.player && row.stat === forecast.stat
              && row.platform === forecast.platform && row.line === forecast.line);
            if (!offer || seen.has(playerKey(offer)) || forecast.projection == null
                || Math.abs(Date.parse(start) - Date.parse(forecast.game_time || "")) > 1800000
                || !Number.isFinite(Date.parse(forecast.game_time || ""))) continue;
            seen.add(playerKey(offer));
            examples.push(`<li><strong>${escape(forecast.player)} · ${escape(forecast.direction)} ${escape(offer.line)} ${escape(offer.stat)}</strong> · saved projection ${metric(forecast.projection)}
              <br><small>${escape(forecast.counterargument?.supporting_factors?.[0] || "Exact line appears in the saved briefing.")} ${escape(forecast.counterargument?.risk_factors?.[0] || "Verify the offer and lineup before relying on this projection.")}</small></li>`);
            if (examples.length === 3) break;
          }
          panel.querySelector("[data-game-prop-examples]").innerHTML = examples.length
            ? `<details><summary>Player prop research</summary><ul>${examples.join("")}</ul><p class="subtle">Team pace and blowout estimates are context, not a verified adjustment to these saved projections.</p></details>`
            : "";
        } catch {
          if (loadId === activeLoad) summary.textContent = "Cached prop coverage unavailable. Explore Props to retry.";
        }
      }
    };
    await Promise.all([worker(), worker(), worker()]);
  }

  function teamContext(features, away, home) {
    const rows = [["Recent games", "recent_sample_size", String], ["Recent win rate", "recent_win_rate", percent],
      ["Points scored per game", "offensive_performance"], ["Points allowed per game", "defensive_performance"],
      ["Average scoring margin", "scoring_differential"], ["Estimated pace", "estimated_pace"], ["Rest days", "rest_days", String]];
    const injuries = features?.injuries;
    const reports = injuries?.verified && Array.isArray(injuries.reports) ? injuries.reports : [];
    return `<details><summary>Team form and availability</summary>
      ${features?.away?.recent_sample_size || features?.home?.recent_sample_size
        ? `<dl class="game-team-context">${rows.map(([label, key, format]) => `<div><dt>${label}</dt><dd>${away}: <strong>${metric(features.away?.[key], format)}</strong><br>${home}: <strong>${metric(features.home?.[key], format)}</strong></dd></div>`).join("")}</dl>`
        : '<p>Recent team form is unavailable in this snapshot.</p>'}
      ${reports.length ? `<p>Verified injury reports · ESPN</p><ul>${reports.map((report) => `<li>${escape(report.player)} · ${escape(report.team)} · ${escape(report.status)}<br><small>Captured ${escape(report.captured_at)}</small></li>`).join("")}</ul>`
        : '<p>No verified injury reports in this snapshot. That does not establish player availability.</p>'}
    </details>`;
  }

  function predictionCard(row) {
    const prediction = row.champion || row.primary || row;
    const challenger = row.challenger || null;
    const shadowOnly = !row.champion;
    const home = escape(prediction.home_team || "Home");
    const away = escape(prediction.away_team || "Away");
    const evidence = prediction.evidence || {};
    const books = evidence.market_snapshot?.bookmakers?.length || 0;
    const marketSpread = metric(evidence.market_home_margin, (margin) => margin === 0 ? "Pick'em" :
      `${margin > 0 ? home : away} −${Math.abs(margin).toFixed(1)}`);
    return `<article class="game-intelligence-card" data-game-start="${escape(prediction.game_start)}">
      <div class="suggestion-top"><div><span class="pill">${escape(prediction.sport)}</span><h3>${away} vs ${home}</h3></div><span class="game-evidence-badge${shadowOnly ? " game-evidence-research" : ""}">${shadowOnly ? "Research only · shadow model" : `${escape(prediction.data_quality)} data`}</span></div>
      <p class="subtle">${escape(startLabel(prediction.game_start))} · ${books ? `${books} paired books` : "No paired moneyline evidence"}</p>
      ${researchButton(prediction.sport, prediction.game)}
      ${books || shadowOnly ? `<div class="game-win-bars" aria-label="Win probabilities"><div><span>${away}</span><strong>${metric(prediction.away_win_probability, percent)}</strong></div><div><span>${home}</span><strong>${metric(prediction.home_win_probability, percent)}</strong></div></div>` : ""}
      <details data-game-evidence><summary>Matchup evidence and game outlook</summary>
      <div class="game-intelligence-metrics">
        <span><small>${evidence.market_total == null ? "Illustrative score · no market total" : "Projected score · away / home"}</small><strong>${metric(prediction.expected_away_points)} – ${metric(prediction.expected_home_points)}</strong></span>
        <span><small>Expected Margin</small><strong>${prediction.expected_margin >= 0 ? home : away} ${Math.abs(Number(prediction.expected_margin)).toFixed(1)}</strong></span>
        <span><small>Market Total</small><strong>${metric(evidence.market_total)}</strong></span>
        <span><small>Blowout Risk</small><strong>${percent(prediction.blowout_probability)}</strong></span>
        <span><small>Game Script</small><strong>${escape(String(prediction.game_script || "neutral").replaceAll("_", " "))}</strong></span>
        <span><small>Market Spread</small><strong>${marketSpread}</strong></span>
      </div>
      <ul>
        <li>Model: ${escape(prediction.model_version || "Unknown")}</li>
        <li>Snapshot captured: ${escape(prediction.generated_at || "Unavailable")}</li>
        <li>Spread and total are saved market snapshots, not live prices.</li>
        <li>Challenger: ${row.comparison ? `${(Number(row.comparison.home_probability_delta || 0) * 100).toFixed(1)} point home-probability residual` : challenger ? "saved without a paired market champion; comparison unavailable" : "not generated in this saved row"}.</li>
        <li>Game context adjusts opportunity assumptions only. It does not directly increase prop confidence.</li>
      </ul>
      ${teamContext(evidence.team_features, away, home)}
      </details>
    </article>`;
  }

  function governance(data) {
    const models = data.registry?.models || [];
    return models.map((model) => `<div class="suggestion"><div class="suggestion-top"><strong>${escape(model.version)}</strong><span class="pill">${escape(model.role)}</span></div><p>${escape(model.reason || (model.paid_eligible ? "Production baseline." : "Not eligible for paid recommendations."))}</p></div>`).join("");
  }

  function scheduleCard(row) {
    const time = startLabel(row.game_time);
    return `<article class="game-intelligence-card" data-game-start="${escape(row.game_time)}">
      <div class="suggestion-top"><h3>${escape(row.away_team && row.home_team ? `${row.away_team} vs ${row.home_team}` : row.game || "Matchup unavailable")}</h3><span class="game-evidence-badge">Schedule only · No verified line</span></div>
      <p class="subtle">${escape(time)} · ESPN schedule</p>
      <p class="subtle">No verified market line is available for a game prediction yet.</p>
      ${researchButton(row.sport, row.game)}
    </article>`;
  }

  function propContextMarkup(context, championProjection, shadowProjection) {
    if (!context) return "";
    const adjustments = context.adjustments || [];
    return `<section class="research-game-context">
      <div class="section-heading compact-heading"><div><p class="eyebrow">Game Context</p><h3>Shadow opportunity check</h3></div><span class="status-pill status-warning">Not used for paid grading</span></div>
      <div class="metric-strip">
        <span><strong>${percent(context.team_win_probability)}</strong><small>Team win chance</small></span>
        <span><strong>${Number(context.expected_margin || 0).toFixed(1)}</strong><small>Team margin</small></span>
        <span><strong>${percent(context.blowout_probability)}</strong><small>Blowout risk</small></span>
        <span><strong>${escape(String(context.game_script || "neutral").replaceAll("_", " "))}</strong><small>Expected script</small></span>
        <span><strong>${championProjection ?? "-"}</strong><small>Current projection</small></span>
        <span><strong>${shadowProjection ?? championProjection ?? "-"}</strong><small>Game-aware shadow</small></span>
      </div>
      ${adjustments.map((row) => `<p class="subtle"><strong>${escape(row.metric)}:</strong> ${escape(row.reason)} (${Number(row.absolute_delta || 0) >= 0 ? "+" : ""}${Number(row.absolute_delta || 0).toFixed(2)} opportunity)</p>`).join("") || '<p class="subtle">Neutral game context produced no opportunity adjustment.</p>'}
      <p class="subtle">${escape(context.anti_double_counting || "Residual opportunity adjustments only.")}</p>
    </section>`;
  }

  async function load(refresh = false) {
    const loadId = ++activeLoad;
    const select = byId("game-intelligence-sport");
    let sport = select?.value || "WNBA";
    const status = byId("game-intelligence-status");
    const list = byId("game-intelligence-list");
    const refreshButton = byId("refresh-game-intelligence");
    if (!status || !list) return;
    const day = byId("game-intelligence-day")?.value || "today";
    const keepSlate = list.dataset.slateKey === `${day}:${sport}`;
    if (refreshButton) refreshButton.disabled = true;
    status.textContent = refresh ? "Refreshing game evidence and predictions..." : "Loading saved game predictions...";
    if (!keepSlate) {
      delete list.dataset.slateKey;
      list.innerHTML = '<div class="loading-skeleton"></div><div class="loading-skeleton"></div>';
    }
    try {
      if (day === "yesterday") {
        const data = await request(`/api/game-intelligence/yesterday?sport=${encodeURIComponent(sport)}`);
        if (loadId !== activeLoad) return;
        const rows = data.games || [];
        const paired = rows.filter(({champion, challenger}) => champion?.actual_home_win != null
          && [0, 1].includes(champion.actual_home_win) && challenger?.actual_home_win === champion.actual_home_win);
        const brier = (key) => (paired.reduce((sum, row) => sum + (row[key].home_win_probability - row.champion.actual_home_win) ** 2, 0) / paired.length).toFixed(3);
        status.textContent = `${data.game_day} ET · ${rows.length} saved pregame matchups.`
          + (paired.length ? ` Paired Brier (n=${paired.length}): market ${brier("champion")}, challenger ${brier("challenger")}. One day is not model validation.` : " No paired verified decisions yet.");
        list.innerHTML = rows.map((row) => {
          const game = row.primary;
          return `<article class="game-intelligence-card"><h3>${escape(game.away_team)} vs ${escape(game.home_team)}</h3>
            <p>Home win estimate: market ${metric(row.champion?.home_win_probability, percent)} · challenger ${metric(row.challenger?.home_win_probability, percent)}</p>
            <p>${game.actual_home_points == null || game.actual_away_points == null ? "Final result unavailable" : `Final (away–home): ${escape(game.actual_away_points)}–${escape(game.actual_home_points)} · ${escape(game.outcome_source || "source unavailable")}`}</p></article>`;
        }).join("") || '<p>No saved pregame predictions for this sport yesterday.</p>';
        list.dataset.slateKey = `${day}:${sport}`;
        return;
      }
      let backgroundRefresh = false;
      if (refresh) {
        const job = await request(`/api/game-intelligence/refresh?sport=${encodeURIComponent(sport)}`, { method: "POST", timeoutMs: 5000 });
        const progress = await waitForJob(job, () => loadId === activeLoad);
        if (loadId !== activeLoad) return;
        backgroundRefresh = ["queued", "running", "canceling"].includes(progress.status);
        if (!backgroundRefresh && progress.status !== "complete") throw new Error("The refresh did not complete.");
      }
      const readSlate = (league) => request(`/api/game-intelligence/slate?sport=${encodeURIComponent(league)}`, { timeoutMs: 5000 });
      const hasGames = (slate) => Boolean(slate?.games?.length || slate?.schedule?.length);
      let data = await readSlate(sport);
      if (loadId !== activeLoad) return;
      const todaySport = byId("today-sport")?.value;
      const explicitTodaySport = [...(select?.options || [])].some((option) => option.value === todaySport);
      if (!refresh && select && select.dataset.userSelected !== "true" && !explicitTodaySport && !hasGames(data)) {
        status.textContent = "Checking other sports for games today...";
        const alternatives = [...select.options].map((option) => option.value).filter((league) => league !== sport);
        const slates = await Promise.all(alternatives.map((league) => readSlate(league).catch(() => null)));
        if (loadId !== activeLoad) return;
        const available = slates.findIndex(hasGames);
        if (available >= 0) {
          select.value = sport = alternatives[available];
          data = slates[available];
        }
      }
      if (loadId !== activeLoad) return;
      const predictions = data.games || [];
      const schedule = (data.schedule || []).filter((game) => !predictions.some((row) =>
        sameGame(row.champion || row.primary || row.challenger || row, game)));
      const cards = [
        ...predictions.map((row) => ({ start: (row.champion || row.primary || row).game_start, html: predictionCard(row) })),
        ...schedule.map((row) => ({ start: row.game_time, html: scheduleCard(row) })),
      ];
      const timeKey = (card) => Date.parse(card.start || "") || Number.MAX_SAFE_INTEGER;
      list.innerHTML = cards.sort((a, b) => timeKey(a) - timeKey(b)).map((card) => card.html).join("") || (
        data.schedule_status === "unavailable"
          ? '<div class="empty-state"><strong>Today\'s schedule is unavailable.</strong><p>EdgeIQ could not confirm games or market lines for this sport. Try again shortly.</p></div>'
          : '<div class="empty-state"><strong>No games confirmed for this sport today.</strong><p>Choose another sport or check again when schedules update.</p></div>'
      );
      list.dataset.slateKey = `${day}:${sport}`;
      void populateCoverage(list, loadId);
      byId("game-intelligence-governance").innerHTML = governance(data);
      status.textContent = predictions.length
        ? `${predictions.length} ${sport} predictions${schedule.length ? ` · ${schedule.length} schedule-only games` : ""} on ${data.game_day || "today"} · challenger remains shadow-only.`
        : schedule.length
          ? `${schedule.length} ${sport} games scheduled today · predictions await verified market lines.`
          : `${sport} schedule checked for ${data.game_day || "today"}.`;
      if (backgroundRefresh) status.textContent += " Refresh still running. Showing saved data.";
      window.trackProductEvent?.("game_prediction_viewed", "game_prediction", sport, { count: predictions.length });
    } catch (error) {
      if (loadId !== activeLoad) return;
      if (!keepSlate) {
        list.innerHTML = `<div class="empty-state"><strong>Game predictions are temporarily unavailable.</strong><p>${escape(error.message)}</p></div>`;
      }
      status.textContent = keepSlate ? "Could not update Games. Showing saved data." : "Game Intelligence needs attention.";
    } finally {
      if (loadId === activeLoad && refreshButton) refreshButton.disabled = byId("game-intelligence-day")?.value === "yesterday";
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    byId("game-forecast-scorecard")?.parentElement.addEventListener("toggle", loadScorecard);
    byId("refresh-game-intelligence")?.addEventListener("click", () => load(true));
    byId("game-intelligence-day")?.addEventListener("change", () => load());
    byId("game-intelligence-sport")?.addEventListener("change", (event) => {
      event.target.dataset.userSelected = "true";
      load(false);
      void loadScorecard();
    });
    document.addEventListener("click", (event) => {
      const button = event.target?.closest?.("[data-game-to-props]");
      if (!button) return;
      const detail = { sport: button.dataset.sport || "", game: button.dataset.game || "",
        start: button.closest("article")?.dataset.gameStart || "" };
      window.trackProductEvent?.("game_prediction_to_prop", "game_prediction", detail.game, { sport: detail.sport });
      document.dispatchEvent(new CustomEvent("edgeiq:game-to-props", { detail }));
    });
    document.addEventListener("toggle", (event) => {
      if (event.target?.matches?.("[data-game-evidence]") && event.target.open) {
        window.trackProductEvent?.("game_evidence_opened", "game_prediction", event.target.closest("article")?.querySelector("h3")?.textContent || "game");
      }
    }, true);
  });

  window.EdgeIQGames = { load, propContextMarkup, selectSportFromBriefing };
})();
