import shutil
import subprocess
from pathlib import Path

import pytest


def test_entry_builder_streak_panel_loads_and_sends_the_underdog_draft():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const html = fs.readFileSync("web/static/index.html", "utf8");
const elements = new Map([...html.matchAll(/id="(streak-[^"]+|entry-streaks)"/g)]
  .map(([, id]) => [id, {
    callbacks: {}, innerHTML: "", textContent: "", value: "",
    addEventListener(name, callback) { this.callbacks[name] = callback; },
    setAttribute() {}, removeAttribute() {},
  }]));
const find = id => elements.get(id);
global.document = {getElementById: find};
global.window = {};
require("./web/static/js/streaks.js");
const requests = [];
let props = [{platform: "PrizePicks"}, {platform: "PrizePicks"}];
find("streak-mode").value = "paper";
window.EdgeIQStreaks.setup({
  api: async (path, options) => {
    requests.push([path, options?.body ? JSON.parse(options.body) : null]);
    return {automatic_paper_provider: "PrizePicks", streaks: [
      {id: "first", mode: "paper", slot: 1, target: 10, hits: 2, status: "ready",
        legs: [{player: "Paper Player", direction: "Over", stat: "Points", line: 8.5, result: "Win", platform: "PrizePicks"}]},
      {id: "second", mode: "paper", slot: null, target: 10, hits: 0, status: "pending",
        legs: [{player: "Player A", direction: "Over", stat: "Points", line: 8.5, result: "Pending"}]},
    ]};
  },
  escapeHtml: String,
  draft: () => props,
});
(async () => {
  const submit = find("streak-start").callbacks.submit;
  const event = {preventDefault() {}};
  submit(event);
  await new Promise(setImmediate);
  assert.match(find("streak-status").textContent, /Underdog/);
  assert.equal(requests.length, 0);
  props = [{platform: "Underdog", player: "Player A"}, {platform: "Underdog", player: "Player B"}];
  submit(event);
  await new Promise(setImmediate);
  assert.deepEqual(requests[0], ["/api/streaks", {mode: "paper", wager: null, props}]);
  assert.equal(requests[1][0], "/api/streaks");
  assert.match(find("streak-list").innerHTML, /2 of 10 hits/);
  assert.match(find("streak-auto-status").textContent, /1 of 2 active · PrizePicks feed/);
  assert.match(find("streak-list").innerHTML, / · PrizePicks/);
  assert.match(find("streak-list").innerHTML, /<option value="" disabled selected>Select result<\/option>/);
  assert.doesNotMatch(find("streak-list").innerHTML, /Record Cash-Out/);
  find("streak-mode").value = "import";
  find("streak-mode").callbacks.change();
  assert.equal(find("streak-date-field").hidden, false);
  assert.equal(find("streak-submit").textContent, "Import Draft Streak");
  find("streak-date").value = "2026-12-13";
  find("streak-confirm").checked = true;
  find("streak-wager").value = "1";
  props.push({platform: "Underdog", player: "Player C"});
  submit(event);
  await new Promise(setImmediate);
  assert.deepEqual(requests[2], ["/api/streaks/import", {
    opening_day: "2026-12-13", confirmed_opening_wins: true, wager: 1, props,
  }]);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
