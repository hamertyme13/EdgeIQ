import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the browser-module test")
def test_games_refresh_keeps_saved_slate_and_releases_button():
    script = r'''
const assert = require("node:assert/strict");
const select = {value: "NBA", dataset: {userSelected: "true"}};
const status = {};
const list = {dataset: {}, querySelectorAll: () => []};
const button = {};
const elements = {
  "game-intelligence-sport": select,
  "game-intelligence-status": status,
  "game-intelligence-list": list,
  "game-intelligence-governance": {},
  "refresh-game-intelligence": button,
};
global.document = {getElementById: id => elements[id], addEventListener() {}};
let clock = 0;
Date.now = () => clock;
let jobState = "running";
let polls = 0;
let failSlate = false;
global.window = {
  setTimeout(resolve, ms) { clock += ms; resolve(); },
  EdgeIQApi: {api: async path => {
    if (path.includes("/refresh?")) return {job_id: "game-job", status: "queued"};
    if (path.includes("/jobs/")) {
      polls++;
      assert.match(list.innerHTML, /Away vs Home/);
      return {job_id: "game-job", status: jobState};
    }
    if (failSlate) throw new Error("Slate unavailable");
    return {schedule: [{
      away_team: "Away", home_team: "Home", game: "Away @ Home",
      game_time: "2026-12-10T23:30:00Z",
    }]};
  }},
};
require("./web/static/js/games.js");
(async () => {
  const {load} = window.EdgeIQGames;
  await load();
  const saved = list.innerHTML;
  assert.match(saved, /Away vs Home/);
  await load(true);
  assert.equal(polls, 15);
  assert.equal(list.innerHTML, saved);
  assert.match(status.textContent, /still running.*saved data/);
  assert.equal(button.disabled, false);
  jobState = "failed";
  await load(true);
  assert.equal(list.innerHTML, saved);
  assert.match(status.textContent, /Could not update Games.*saved data/);
  assert.equal(button.disabled, false);
  select.value = "NHL";
  failSlate = true;
  await load();
  assert.doesNotMatch(list.innerHTML, /Away vs Home/);
  assert.match(list.innerHTML, /temporarily unavailable/);
  assert.equal(button.disabled, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
