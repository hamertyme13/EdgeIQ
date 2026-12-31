import shutil
import subprocess
from pathlib import Path

import pytest


def test_analysis_ignores_changed_entries_and_preserves_completed_review():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {disabled:true, textContent:''};
global.window = global;
require('./web/static/js/state.js');
global.state = window.EdgeIQState;
global.entryReviewState = state.entry.review;
global.clearPreparedHandoff = () => {};
state.entryProps = [{line:1},{line:2}];
state.recommendationSnapshotId = 'snapshot-123';
global.entryPayload = () => ({props:state.entryProps, entry_mode:'paper'});
global.entrySourcePlatforms = () => ['Sleeper'];
global.entryAnalysisValidationMessage = () => '';
global.trackProductEvent = global.renderEntryProps = global.syncEntryActionLabels = () => {};
let rendered = null;
global.renderAnalysis = data => rendered = data;
global.reviewEntryIdentity = async () => [];
global.recordComparison = () => {};
global.renderEntryPropsFromAnalyzed = (props, invalidateReview) => {
  assert.equal(invalidateReview, false);
  entryReviewState.lastAnalysis=null;
  state.entryProps=props;
};
eval(source.slice(source.indexOf('async function analyzeEntry('), source.indexOf('async function reviewEntryWithAi(')));
(async () => {
  let finish;
  global.api = () => new Promise(resolve => finish=resolve);
  const data = {entry:{props:[{line:3},{line:4}]}};
  const first = analyzeEntry();
  state.entryProps = [{line:5},{line:6}];
  finish(data);
  await first;
  assert.equal(rendered,null);
  assert.equal(state.entryProps[0].line,5);
  assert.equal($('place-entry').disabled,true);
  const second = analyzeEntry();
  finish(data);
  await second;
  assert.equal(entryReviewState.lastAnalysis,data);
  assert.equal(rendered,data);
  assert.equal(state.recommendationSnapshotId,'snapshot-123');
  assert.equal($('place-entry').disabled,false);
})().catch(error => {console.error(error); process.exit(1);});
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_failed_reanalysis_cannot_place_using_previous_review():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {disabled:false,textContent:''};
global.window = global;
require('./web/static/js/state.js');
global.state = window.EdgeIQState;
global.entryReviewState = state.entry.review;
global.clearPreparedHandoff = () => {};
state.entryProps = [{line:1},{line:2}];
entryReviewState.lastAnalysis = {score:90};
entryReviewState.lastEntryPayload = {props:[]};
global.entryPayload = () => ({props:state.entryProps,entry_mode:'real'});
global.entrySourcePlatforms = () => ['PrizePicks'];
global.entryAnalysisValidationMessage = () => '';
global.renderEntryProps = global.playCircuitSound = () => {};
global.humanizeErrorText = value => value;
global.api = () => Promise.reject(new Error('provider unavailable'));
eval(source.slice(source.indexOf('async function analyzeEntry('), source.indexOf('async function reviewEntryWithAi(')));
(async () => {
  await analyzeEntry();
  assert.equal(entryReviewState.lastAnalysis,null);
  assert.equal(entryReviewState.lastEntryPayload,null);
  assert.equal($('place-entry').disabled,true);
  assert.match($('entry-status').textContent,/provider unavailable/);
})().catch(error => {console.error(error); process.exit(1)});
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
