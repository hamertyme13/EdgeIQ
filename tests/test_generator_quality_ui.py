import shutil
import subprocess
from pathlib import Path

import pytest


def test_line_feedback_shows_each_leg_including_zero_and_shared():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r"""
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.escapeHtml = value => String(value).replaceAll('<', '&lt;');
eval(source.slice(source.indexOf('function confidenceMoveNotes('),source.indexOf('function skeletonCards(')));
global.confidenceMovementText = () => '';
const props = [2.5,-5,0,1,-1,0].map((adjustment,i) => ({
  player:'Player '+i, stat:'Points', line:10.5, forecast_snapshot:{line_feedback:{
    before:60, after:60+adjustment, adjustment, shared:i===5,
    line_type:['standard','discounted','premium'][i%3]
  }}
}));
const notes = confidenceMoveNotes(props);
assert.match(notes,/raised confidence.*from 60.00% to 62.50%, a change of 2.50 percentage points/);
assert.match(notes,/lowered confidence.*from 60.00% to 55.00%, a change of 5.00 percentage points/);
assert.match(notes,/unchanged at 60.00%/);
assert.match(notes,/from Today without adjusting it again/);
"""
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_pass_card_loads_to_paper_and_is_not_presented_as_cleared():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const loadButton = {dataset:{loadProviderSuggestion:'0'}, addEventListener(_name, callback){this.click = callback;}};
const list = {
  innerHTML:'',
  querySelectorAll(selector){return selector === '[data-load-provider-suggestion]' ? [loadButton] : [];},
};
const elements = {
  'prizepicks-suggestions-list':list,
  'prizepicks-generator-sport':{value:'NBA'},
  'prizepicks-generator-legs':{value:'3'},
  'entry-mode':{value:'real'},
  'entry-multiplier':{value:'3'},
  'entry-payout-type':{value:'standard'},
  'entry-status':{textContent:''},
};
global.$ = id => elements[id];
global.marketState = {generatorRecentProps:{}};
global.state = {recommendationOrigin:false};
global.escapeHtml = value => String(value);
global.gradeClass = () => '';
global.recordComparison = global.propPickText = global.confidenceLabel = () => '';
global.suggestionMetaRow = global.propPickList = global.confidenceMoveNotes = global.releaseStatusBlock = () => '';
global.providerBaseMultiplier = () => 5;
global.renderEntryPropsFromAnalyzed = () => {};
global.setView = () => {};
let labelSyncs = 0;
global.syncEntryActionLabels = () => {labelSyncs++;};
global.syncEntryPayoutTiers = global.clearEntryPayoutQuote = () => {};
global.api = async () => ({suggestions:[{
  rank:1, grade:'F', action:'Pass', leg_count:3, score:20, warnings:[],
  entry:{props:[{player:'A'}]}, diversification:{prop_keys:[]},
}], diversification:{unique_props:1,reused_props:0}});
eval(source.slice(source.indexOf('async function loadProviderSuggestions('), source.indexOf('async function loadConfirmedEntries(')));
(async () => {
  await loadProviderSuggestions('PrizePicks','prizepicks-generator-sport','prizepicks-generator-legs','prizepicks-suggestions-list');
  assert.match(list.innerHTML, /No cleared entry today/);
  assert.match(list.innerHTML, /Load as Paper/);
  loadButton.click();
  assert.equal(elements['entry-mode'].value, 'paper');
  assert.equal(labelSyncs, 1);
  assert.match(elements['entry-status'].textContent, /graded it Pass/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_preliminary_card_without_release_clearance_loads_to_paper():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const loadButton = {dataset:{loadProviderSuggestion:'0'}, addEventListener(_name, callback){this.click = callback;}};
const list = {
  innerHTML:'',
  querySelectorAll(selector){return selector === '[data-load-provider-suggestion]' ? [loadButton] : [];},
};
const elements = {
  'prizepicks-suggestions-list':list,
  'prizepicks-generator-sport':{value:'NBA'},
  'prizepicks-generator-legs':{value:'2'},
  'entry-mode':{value:'real'},
  'entry-multiplier':{value:'3'},
  'entry-payout-type':{value:'standard'},
  'entry-status':{textContent:''},
};
global.$ = id => elements[id];
global.marketState = {generatorRecentProps:{}};
global.state = {recommendationOrigin:false};
global.escapeHtml = value => String(value);
global.gradeClass = () => '';
global.recordComparison = global.propPickText = global.confidenceLabel = () => '';
global.suggestionMetaRow = global.propPickList = global.confidenceMoveNotes = global.releaseStatusBlock = () => '';
global.providerBaseMultiplier = () => 3;
global.renderEntryPropsFromAnalyzed = () => {};
global.setView = () => {};
global.syncEntryActionLabels = () => {};
global.syncEntryPayoutTiers = global.clearEntryPayoutQuote = () => {};
global.api = async () => ({suggestions:[{
  rank:1, grade:'B', action:'Track on Paper', leg_count:2, score:72.4, warnings:[],
  release_status:{ok:false}, entry:{props:[{player:'A'}]}, diversification:{prop_keys:[]},
}], diversification:{unique_props:1,reused_props:0}});
eval(source.slice(source.indexOf('async function loadProviderSuggestions('), source.indexOf('async function loadConfirmedEntries(')));
(async () => {
  await loadProviderSuggestions('PrizePicks','prizepicks-generator-sport','prizepicks-generator-legs','prizepicks-suggestions-list');
  assert.match(list.innerHTML, /Preliminary B/);
  assert.match(list.innerHTML, /No cleared entry today/);
  assert.match(list.innerHTML, /Load as Paper/);
  loadButton.click();
  assert.equal(elements['entry-mode'].value, 'paper');
  assert.match(elements['entry-status'].textContent, /grade is preliminary/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_reviewed_card_shows_final_grade_and_full_card_probability():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const list = {innerHTML:'', querySelectorAll(){return [];}};
const elements = {
  'prizepicks-suggestions-list':list,
  'prizepicks-generator-sport':{value:'NBA'},
  'prizepicks-generator-legs':{value:'2'},
};
global.$ = id => elements[id];
global.marketState = {generatorRecentProps:{}};
global.escapeHtml = value => String(value);
global.gradeClass = () => '';
global.state = {};
global.recordComparison = global.propPickText = global.confidenceLabel = () => '';
global.suggestionMetaRow = global.propPickList = global.confidenceMoveNotes = global.releaseStatusBlock = () => '';
global.api = async () => ({suggestions:[{
  rank:1, grade:'F', ranking_grade:'B', review_status:'complete', action:'Pass',
  leg_count:2, score:50.3, card_probability:24.06, warnings:[],
  release_status:{ok:false}, entry:{props:[{player:'A'}]}, diversification:{prop_keys:[]},
}], diversification:{unique_props:1,reused_props:0}});
eval(source.slice(source.indexOf('async function loadProviderSuggestions('), source.indexOf('async function loadConfirmedEntries(')));
(async () => {
  await loadProviderSuggestions('PrizePicks','prizepicks-generator-sport','prizepicks-generator-legs','prizepicks-suggestions-list');
  assert.match(list.innerHTML, /Reviewed F/);
  assert.match(list.innerHTML, /EdgeIQ score 50.3/);
  assert.match(list.innerHTML, /Full-card probability 24.1%/);
  assert.doesNotMatch(list.innerHTML, /Preliminary B/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_generator_shows_zero_reviewed_qualifiers_at_the_selected_floor():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const list = {innerHTML: '', querySelectorAll() { return []; }};
const elements = {
  'prizepicks-suggestions-list': list,
  'prizepicks-generator-sport': {value: 'NBA'},
  'prizepicks-generator-legs': {value: '2'},
  'prizepicks-generator-min-confidence': {value: '50'},
};
global.$ = id => elements[id];
global.marketState = {generatorRecentProps: {}};
global.escapeHtml = value => String(value);
global.state = {};
global.recordComparison = () => {};
global.humanizeErrorText = value => value;
global.api = async url => {
  assert.match(url, /min_leg_confidence=50/);
  return {suggestions: [], qualifying_players: 4, reviewed_qualifying_players: 0};
};
eval(source.slice(source.indexOf('async function loadProviderSuggestions('), source.indexOf('async function loadConfirmedEntries(')));
(async () => {
  await loadProviderSuggestions('PrizePicks','prizepicks-generator-sport','prizepicks-generator-legs','prizepicks-suggestions-list');
  assert.match(list.innerHTML, /0 after review · 4 before review/);
  assert.match(list.innerHTML, /Unique players at 50%\+/);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
