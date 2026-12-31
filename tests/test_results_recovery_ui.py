import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the Results UI test")
def test_restored_results_tab_loads_overview_and_recovers_from_errors():
    script = r'''
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync("web/static/app.js", "utf8");
const state = {loadedWorkspacePanes: new Set()};
const workspaceLoading = new Set();
const workspaceLoadedAt = new Map();
const status = {};
const retry = {};
let rendered = 0;
let cleared = 0;
let hits = 0;
let fail = false;
const summary = {querySelector: () => rendered ? {} : null, replaceChildren: () => cleared++};
const $ = id => ({"performance-summary": summary, "performance-load-status": status, "retry-performance": retry})[id];
const api = async () => { if (fail) throw new Error("test timeout"); return {}; };
const renderPerformance = () => rendered++;
const loadYesterdayHits = () => hits++;
const noop = () => {};
const loadSportsbookSync = noop, loadTrendingProps = noop, loadTimingAlerts = noop,
  loadNotifications = noop, loadTrendingGames = noop, loadPending = noop, loadDnpSetting = noop,
  loadPortfolioIntelligence = noop, loadBacktest = noop, loadAccuracyLab = noop,
  loadPaperCalibrationStatus = noop, loadSettlementAudit = noop;
const run = eval(source.slice(source.indexOf("function loadWorkspacePaneData("),
  source.indexOf("function setupWorkspaces(")) + source.slice(source.indexOf("async function loadPerformance("),
  source.indexOf("function renderPerformance(")) + "\n({loadWorkspacePaneData, loadPerformance})");
(async () => {
  fail = true;
  await assert.rejects(run.loadPerformance());
  assert.equal(cleared, 1);
  assert.equal(retry.hidden, false);
  fail = false;
  const root = {dataset: {workspace: "results-workspace"}};
  run.loadWorkspacePaneData(root, "yesterday");
  run.loadWorkspacePaneData(root, "yesterday");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(hits, 1);
  assert.equal(rendered, 1);
  assert.equal(status.textContent, "");
  assert.equal(retry.hidden, true);
  fail = true;
  await assert.rejects(run.loadPerformance());
  assert.equal(cleared, 1);
  assert.match(status.textContent, /Showing the previous results/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
