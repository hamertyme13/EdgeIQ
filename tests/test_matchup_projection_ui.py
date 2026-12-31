import shutil
import subprocess
from pathlib import Path

import pytest


def test_research_and_entry_review_display_the_same_research_only_matchup_evidence():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r"""
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync("web/static/app.js", "utf8");
const section = (name, next) => source.slice(source.indexOf("function " + name + "("),
  source.indexOf("function " + next + "("));
const escapeHtml = value => String(value).replaceAll("<", "&lt;").replaceAll(">", "&gt;");
const pct = value => Number(value).toFixed(1) + "%";
const dataStrengthBadges = () => "";
const window = {};
const document = {querySelectorAll: () => []};
const panel = {innerHTML: "", classList: {remove() {}}};
const $ = () => panel;
eval(section("researchMatchupProjection", "researchWorkloadEvidence") +
  section("analysisBulletList", "renderAnalysis") +
  source.slice(source.indexOf("function renderAnalysis("), source.indexOf('  document.querySelectorAll("[data-correction-action]")')) +
  "}\n" + `
const forecast = {source: "verified_history_distribution", features: {matchup_projection_shadow: {
  base_projection: 8, adjusted_projection: 7.25, opponent: "<MIN>", games: 1, weight: 0.1,
  applied_to_projection: false,
}}};
const shadow = forecast.features.matchup_projection_shadow;
const input = {recommendation: {score: 71}, risk: {average_confidence: 54},
  entry: {props: [{player: "Example", stat: "Rebounds", projection: 8.5, forecast_snapshot: forecast}]}};
const original = JSON.stringify(input);
const research = researchMatchupProjection(forecast);
assert.match(research, /8.00.*Selected model estimate/);
assert.match(research, /7.25.*Matchup-adjusted estimate/);
assert.match(research, /-0.75/);
assert.match(research, /&lt;MIN&gt;: 1 verified game, 10.0% weight/);
assert.match(research, /Research only/);
assert.doesNotMatch(research, /This card uses/);
renderAnalysis(input);
assert.match(panel.innerHTML, /Matchup projections/);
assert.match(panel.innerHTML, /Example · Rebounds/);
assert.match(panel.innerHTML, /This card uses a different projection/);
assert.equal(JSON.stringify(input), original);
shadow.adjusted_projection = 9;
assert.ok(researchMatchupProjection(forecast).includes("+1.00"));
shadow.adjusted_projection = 0;
assert.ok(researchMatchupProjection(forecast).includes("0.00"));
shadow.adjusted_projection = null;
assert.match(researchMatchupProjection(forecast), /Not enough eligible prior games/);
shadow.opponent = "";
assert.match(researchMatchupProjection(forecast), /Opponent identity is unavailable/);
shadow.applied_to_projection = true;
assert.equal(researchMatchupProjection(forecast), "");
renderAnalysis(input);
assert.match(panel.innerHTML, /No model matchup comparison/);
assert.equal(researchMatchupProjection({source: "market_prior"}), "");
`);
"""
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
