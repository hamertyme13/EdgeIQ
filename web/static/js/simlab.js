"use strict";

const form = document.querySelector("#simulation-form");
const statusText = document.querySelector("#simulation-status");
const metrics = document.querySelector("#simulation-results");
const defaults = {
  empirical: ["Observed values", "15, 18, 20, 21, 24"],
  normal: ["Mean, standard deviation", "20, 4"],
  poisson: ["Mean count", "20"],
};
const percent = value => new Intl.NumberFormat(undefined, {
  style: "percent", maximumFractionDigits: 1,
}).format(value);
const number = value => Number(value).toFixed(3);

function comparePowerPayout(multiplier, standardMultiplier, standardRate, rate) {
  if (!Number.isFinite(multiplier) || multiplier < 1) return null;
  const result = { breakEven: 100 / multiplier, required: null, difference: null };
  if (Number.isFinite(standardMultiplier) && standardMultiplier >= 1 && Number.isFinite(standardRate)) {
    result.required = standardRate * standardMultiplier / multiplier;
    if (Number.isFinite(rate)) result.difference = rate - result.required;
  }
  return result;
}

function addScreenshotPreview(block, input, row, standard) {
  const picker = document.createElement("label");
  const file = document.createElement("input");
  const review = document.createElement("div");
  const status = document.createElement("p");
  const preview = document.createElement("img");
  const choice = document.createElement("select");
  const confirm = document.createElement("button");
  const target = `${row === standard ? "Standard" : "Goblin"} ${row.line}`;
  picker.textContent = "Import payout screenshot";
  file.type = "file";
  file.accept = "image/png,image/jpeg,image/webp";
  file.setAttribute("aria-label", `Import Power screenshot for ${target}`);
  picker.append(file);
  status.setAttribute("role", "status");
  preview.alt = `Uploaded screenshot for ${target}`;
  choice.setAttribute("aria-label", `Detected payout for ${target}`);
  confirm.type = "button";
  confirm.textContent = `Confirm ${target} payout`;
  confirm.disabled = true;
  review.hidden = true;
  review.append(preview, choice, confirm);
  block.append(picker, status, review);
  let current = 0;
  let url = "";
  const clear = () => {
    current++;
    review.hidden = true;
    confirm.disabled = true;
    file.value = "";
    choice.replaceChildren();
    preview.removeAttribute("src");
    if (url) URL.revokeObjectURL(url);
    url = "";
  };
  file.addEventListener("change", async () => {
    const image = file.files[0];
    clear();
    if (!image) return;
    if (!["image/png", "image/jpeg", "image/webp"].includes(image.type) || image.size > 8 * 1024 * 1024) {
      status.textContent = "Choose a PNG, JPEG or WebP screenshot up to 8 MB.";
      return;
    }
    const pending = current;
    status.textContent = "Reading screenshot locally…";
    try {
      const response = await fetch("/api/simlab/power-quote-preview", {
        method: "POST", headers: {"Content-Type": image.type}, body: image, signal: AbortSignal.timeout(30000),
      });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (pending !== current) return;
      if (data.status !== "review" || !data.candidates?.length) {
        status.textContent = data.status === "flex" ? "Flex text detected. Crop to the Power payout or enter it manually."
          : "No clear Power multiplier found. Include the Power label and total payout, or enter it manually.";
        return;
      }
      url = URL.createObjectURL(image);
      preview.src = url;
      choice.append(new Option("Choose the total payout", ""), ...data.candidates.map(n => new Option(`${n}×`, n)));
      if (data.candidates.length === 1) choice.selectedIndex = 1;
      confirm.disabled = !choice.value;
      review.hidden = false;
      status.textContent = `Check the screenshot against ${target}. Confirm only the total Power payout for the same card.`;
    } catch {
      if (pending === current) status.textContent = "Local screenshot reading unavailable. Enter the multiplier manually.";
    }
  });
  choice.addEventListener("change", () => { confirm.disabled = !choice.value; });
  input.addEventListener("input", () => { clear(); status.textContent = ""; });
  confirm.addEventListener("click", () => {
    const value = Number(choice.value);
    if (review.hidden || !Number.isFinite(value) || value < 1) return;
    input.value = String(value);
    input.dispatchEvent(new Event("input"));
    status.textContent = `Confirmed for this comparison: ${value}×.`;
  });
}

function addPowerComparison(cards, standard) {
  const inputs = cards.map(({block, row}) => {
    const label = document.createElement("label");
    label.textContent = "Power card payout (×)";
    const input = document.createElement("input");
    input.type = "number";
    input.min = "1";
    input.step = "any";
    input.inputMode = "decimal";
    input.placeholder = "Enter quoted multiplier";
    input.setAttribute("aria-label", `Power card payout for ${row === standard ? "standard" : "discounted"} line ${row.line}`);
    label.append(input);
    const result = document.createElement("p");
    result.setAttribute("role", "status");
    block.append(label, result);
    addScreenshotPreview(block, input, row, standard);
    return {input, result, row};
  });
  function update() {
    const base = inputs[0].input.valueAsNumber;
    for (const {input, result, row} of inputs) {
      const quote = comparePowerPayout(input.valueAsNumber, base, standard.forecast?.probability, row.forecast?.probability);
      if (!quote) {
        result.textContent = input.validity.badInput || input.value ? "Enter a multiplier of at least 1×." : "Break-even unavailable without a quote.";
        continue;
      }
      const parts = [`Full-card break-even: ${quote.breakEven.toFixed(2)}%.`];
      if (row !== standard) {
        if (!Number.isFinite(base) || base < 1) parts.push("Enter the standard card payout to compare.");
        else if (quote.required == null) parts.push("No verified standard forecast for comparison.");
        else {
          parts.push(`Prop forecast needed to match standard: ${quote.required.toFixed(2)}%.`);
          if (quote.required > 100) parts.push("That exceeds 100%.");
          else if (quote.difference != null) {
            const gap = Number(quote.difference.toFixed(2));
            parts.push(gap === 0 ? "Forecast matches that threshold." :
              `Forecast is ${Math.abs(gap).toFixed(2)} points ${gap > 0 ? "above" : "below"} that threshold.`);
          }
        }
        const history = comparePowerPayout(input.valueAsNumber, base, standard.hit_rate, row.hit_rate);
        if (history.difference != null) {
          const gap = Number(history.difference.toFixed(2));
          parts.push(`Historical rate needed to match standard: ${history.required.toFixed(2)}%.`);
          parts.push(gap === 0 ? "History matches that threshold." :
            `History is ${Math.abs(gap).toFixed(2)} points ${gap > 0 ? "above" : "below"} that threshold.`);
        }
      }
      result.textContent = parts.join(" ");
    }
  }
  inputs.forEach(({input}) => input.addEventListener("input", update));
  update();
}

function showLineComparison() {
  const panel = document.querySelector("#line-comparison");
  panel.hidden = false;
  document.querySelector("#return-research").onclick = () => history.back();
  const note = document.querySelector("#line-note");
  let comparison;
  try {
    comparison = JSON.parse(sessionStorage.getItem("edgeiq.simlab.line"));
  } catch {
    comparison = null;
  }
  if (!comparison?.standard || !Array.isArray(comparison.games)) {
    note.textContent = "This comparison is unavailable. Return to Research and select a line.";
    return;
  }
  const {player, stat, sport, platform, game, direction, games, standard} = comparison;
  const discounts = comparison.discounted_lines || (comparison.discounted ? [comparison.discounted] : []);
  document.querySelector("#line-heading").textContent = `${player} · ${stat}`;
  document.querySelector("#line-context").textContent = `${sport} · ${game} · ${platform} · ${games.length} of 15 verified games`;
  const signed = n => `${n > 0 ? "+" : ""}${n.toFixed(2)}`;
  const cards = [];
  for (const [label, row] of [["Standard", standard], ...(discounts.length ? discounts : [null]).map(row => ["Discounted", row])]) {
    const block = document.createElement("div");
    const title = document.createElement("h3");
    title.textContent = row ? `${label} · ${direction} ${row.line}` : label;
    const rate = document.createElement("strong");
    rate.textContent = !row ? "No matching discount" : row.hit_rate == null ? "No decisions" : `${row.hit_rate}% hit rate`;
    const detail = document.createElement("p");
    detail.textContent = row ? `${row.hits} hits / ${row.decisions} decisions · ${row.pushes} pushes`
      : "No favorable alternate for this game and side in the saved offers.";
    block.append(title, rate, detail);
    if (row && row !== standard && games.length) {
      const change = document.createElement("p");
      const extra = row.hits - standard.hits;
      change.textContent = `Vs. standard: ${extra} extra hit${extra === 1 ? "" : "s"}`
        + (row.forecast && standard.forecast ? ` · ${signed(row.forecast.probability - standard.forecast.probability)} forecast points` : "");
      block.append(change);
    }
    if (row) {
      cards.push({block, row});
      const forecast = row.forecast;
      const model = document.createElement("strong");
      model.className = "line-forecast";
      model.textContent = forecast ? `EdgeIQ forecast: ${forecast.probability}%` : "Verified forecast unavailable";
      block.append(model);
      if (forecast) {
        const explanation = document.createElement("p");
        const gap = row.hit_rate == null ? null : Number((forecast.probability - row.hit_rate).toFixed(1));
        const difference = gap == null ? "" : gap === 0 ? "Matches the historical rate. "
          : `${Math.abs(gap)} percentage point${Math.abs(gap) === 1 ? "" : "s"} ${gap > 0 ? "above" : "below"} the historical rate. `;
        const evidence = forecast.peers ? `calibrated against ${forecast.peers} similar outcomes`
          : "too few comparable outcomes for calibration";
        explanation.textContent = `${difference}Before calibration: ${forecast.before_calibration}% · ${evidence}${forecast.cap != null ? ` · cap ${forecast.cap}%` : ""}.`;
        block.append(explanation);
      }
    }
    document.querySelector("#line-results").append(block);
  }
  const model = standard.forecast;
  const historyNote = games.length ? "The historical rate counts games that cleared each line, excluding pushes."
    : "No verified games available for this player and stat.";
  const forecastNote = model ? ` EdgeIQ estimates the chance of clearing each threshold from the same projected distribution (${model.model_games} model games, projection ${Number(model.projection).toFixed(1)}, standard deviation ${Number(model.spread).toFixed(1)}). It can assign a chance to results absent from the last 15 games.`
    : " EdgeIQ needs a verified player-history forecast to compare probabilities.";
  const sameHits = discounts.length && games.length && discounts.every(row => standard.hits === row.hits && standard.pushes === row.pushes)
    ? " No discount changed the number of hits or pushes in this sample." : "";
  note.textContent = historyNote + forecastNote + sameHits + " Research only. Neither rate estimates a payout.";
  if (platform === "PrizePicks") {
    document.querySelector("#power-quote-note").hidden = false;
    addPowerComparison(cards, standard);
  }
  for (const row of games) {
    const item = document.createElement("li");
    item.textContent = `${row.date} · ${row.game} · ${row.actual}`;
    document.querySelector("#line-games").append(item);
  }
  if (games.length) {
    form.elements.parameters.value = games.map(row => row.actual).join(", ");
    form.elements.line.value = standard.line;
  }
}

if (new URLSearchParams(location.search).get("line") === "research") showLineComparison();

form.elements.distribution.addEventListener("change", () => {
  const [label, value] = defaults[form.elements.distribution.value];
  document.querySelector("#parameter-label").textContent = label;
  form.elements.parameters.value = value;
});

async function request(path, options) {
  const response = await fetch(path, {...options, signal: AbortSignal.timeout(12000)});
  if (response.status === 401 || response.status === 403) throw new Error("Sign in to EdgeIQ first.");
  if (response.status === 422) throw new Error("Check the distribution parameters, line, and draw count.");
  if (!response.ok) throw new Error("SimLab could not complete the request.");
  return response.json();
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = form.querySelector("button");
  submit.disabled = true;
  metrics.replaceChildren();
  statusText.textContent = "Submitting simulation...";
  try {
    const values = Object.fromEntries(new FormData(form));
    const parts = values.parameters.split(",").map(value => value.trim());
    if (parts.some(value => !value || !Number.isFinite(Number(value)))) {
      throw new Error("Enter valid numbers separated by commas.");
    }
    const {job_id: id} = await request("/api/simlab/runs", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        distribution: values.distribution, parameters: parts.map(Number),
        line: Number(values.line), iterations: Number(values.iterations), seed: Number(values.seed),
      }),
    });
    for (let attempt = 0; attempt < 60; attempt++) {
      const job = await request("/api/jobs/" + encodeURIComponent(id));
      statusText.textContent = job.phase || "Simulation queued...";
      if (job.status === "complete") {
        const {result} = await request("/api/simlab/runs/" + encodeURIComponent(id));
        const entries = [
          ["Over", percent(result.probabilities.over)], ["Under", percent(result.probabilities.under)],
          ["Push", percent(result.probabilities.push)], ["Mean", number(result.mean)],
          ["Median", number(result.median)], ["10th to 90th percentile",
            number(result.quantiles["0.1"]) + " to " + number(result.quantiles["0.9"])],
        ];
        for (const [label, value] of entries) {
          const group = document.createElement("div");
          const term = document.createElement("dt");
          const detail = document.createElement("dd");
          term.textContent = label;
          detail.textContent = value;
          group.append(term, detail);
          metrics.append(group);
        }
        statusText.textContent = "Completed " + result.iterations.toLocaleString() + " draws.";
        return;
      }
      if (!["queued", "running"].includes(job.status)) throw new Error(job.error || "Simulation did not complete.");
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    throw new Error("The simulation is still queued or running. Check again later.");
  } catch (error) {
    statusText.textContent = error.name === "TimeoutError" ? "SimLab did not respond in time." : error.message;
  } finally {
    submit.disabled = false;
  }
});

document.querySelector("#report-file").addEventListener("change", async event => {
  const [file] = event.target.files;
  const output = document.querySelector("#report-results");
  const status = document.querySelector("#report-status");
  output.replaceChildren();
  status.textContent = "";
  if (!file) return;
  try {
    if (file.size > 10_000_000) throw new Error("The score report exceeds 10 MB.");
    const report = JSON.parse(await file.text());
    if (report.schema_version !== 1 || report.research_only !== true || !Array.isArray(report.scores)) {
      throw new Error("Select a SimLab NBA score report.");
    }
    const rows = report.scores;
    const progress = report.game_progress || [];
    status.textContent = (report.forecast_results || []).length + " forecasts scored"
      + (progress.length ? " · " + progress.filter(game => game.has_final_evidence).length
        + " of " + progress.length + " games with finals" : "");
    const table = document.createElement("table");
    const headings = table.createTHead().insertRow();
    for (const label of ["Stat", "Model", "Forecasts", "Brier", "Log loss"]) {
      const heading = document.createElement("th");
      heading.scope = "col";
      heading.textContent = label;
      headings.append(heading);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      for (const value of [row.market, row.model, row.samples, number(row.brier), number(row.log_loss)]) {
        tr.insertCell().textContent = value;
      }
    }
    if (rows.length) output.append(table);
  } catch (error) {
    status.textContent = error instanceof SyntaxError ? "This file is not valid JSON." : error.message;
  }
});
