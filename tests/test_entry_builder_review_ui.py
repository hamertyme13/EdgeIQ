import shutil
import subprocess
from pathlib import Path

import pytest


def test_entry_builder_has_three_gated_steps_and_one_primary_review_action() -> None:
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    css = Path("web/static/styles.css").read_text(encoding="utf-8")
    assert html.index('data-entry-step="settings"') < html.index('data-entry-step="props"') < html.index('data-entry-step="review"')
    assert 'data-entry-step="review" disabled' in html
    assert 'id="entry-props-next"' in html
    assert 'id="entry-review-overview"' in html
    assert 'id="entry-find-offers"' in html
    assert 'id="entry-posted-offers"' in html
    assert '.entry-builder-table tr[data-entry-leg]' in css
    assert '.entry-review-overview[hidden]' in css
    assert 'role="region" aria-label="Entry props" tabindex="0"' in html
    assert '.entry-builder-table { max-height: min(55dvh, 32rem); overflow: auto; }' in css
    assert html.index('aria-label="Entry props"') < html.index('id="entry-props-next"')


def test_pre_save_identity_check() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const formatDateTime = String;
eval(source.slice(source.indexOf('function checkLegIdentity('), source.indexOf('let identityReview =')) + `
const offer = {player:"Nikola Jokić", sport:"NBA", team:"DEN", game:"PHX @ DEN",
  game_time:"2026-12-29T01:00:00Z", player_id:"42", provider_event_id:"100"};
const leg = {...offer, player:"Nikola Jokic", game:"DEN vs PHO", provider_player_id:"42"};
assert.ok(checkLegIdentity(leg,[offer]).matched);
for (const change of [{team:"BOS"}, {game:"BOS @ DEN"}, {provider_player_id:"43"},
  {provider_event_id:"101"}, {game_time:"2026-12-30T01:00:00Z"}]) {
  assert.ok(checkLegIdentity({...leg,...change},[offer]).conflict);
}
for (const result of [checkLegIdentity(leg,[]),checkLegIdentity({...leg,game:""},[offer])]) {
  assert.ok(!result.conflict && !result.matched);
}
`);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_review_step_switches_primary_action_only_after_current_analysis() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {
  'prop-form': {dataset:{activeStep:'review'}},
  'entry-mode': {value:'paper'}, 'entry-platform': {value:'PrizePicks'},
  'entry-wager': {value:'10'}, 'entry-payout-type': {value:'flex'},
  'entry-review-overview': {hidden:true, innerHTML:''},
  'analyze-entry': {hidden:true}, 'place-entry': {hidden:true},
};
global.$ = id => elements[id];
global.escapeHtml = value => String(value);
global.entrySourcePlatforms = () => [];
global.state = {entryProps:[{provider_backed:true,end_to_end_confirmed:true},{provider_backed:false,end_to_end_confirmed:false}]};
global.entryReviewState = {lastAnalysis:null,lastEntryPayload:null};
eval(source.slice(source.indexOf('function renderEntryReviewOverview()'), source.indexOf('function setupPerformanceDetails()')));
renderEntryReviewOverview();
assert.equal($('entry-review-overview').hidden,false);
assert.equal($('analyze-entry').hidden,false);
assert.equal($('place-entry').hidden,true);
assert.match($('entry-review-overview').innerHTML,/1\/2 legs/);
entryReviewState.lastAnalysis = {model_payout_analysis:{all_hit_probability:62.3},recommendation:{score:71},release_verdict:{verdict:'Paper first'}};
entryReviewState.lastEntryPayload = {props:[{},{}]};
renderEntryReviewOverview();
assert.equal($('analyze-entry').hidden,true);
assert.equal($('place-entry').hidden,false);
assert.match($('entry-review-overview').innerHTML,/62.3% estimate/);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_trending_replacement_preserves_draft_until_confirmed() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require("node:assert/strict");
const source = require("fs").readFileSync("web/static/app.js", "utf8");
const original = Array.from({length: 6}, (_, i) => ({player: `Old ${i}`}));
const selected = Array.from({length: 6}, (_, i) => ({player: `New ${i}`, platform: "PrizePicks"}));
const state = {entryProps: original};
const marketState = {trendingSelections: new Set(selected.keys()), trendingProps: selected};
const fields = new Map();
const $ = id => { if (!fields.has(id)) fields.set(id, {value: "old"}); return fields.get(id); };
const entryPropFromFeed = prop => prop;
const providerMaximumLegs = () => 6;
const providerBaseMultiplier = () => 25;
let quotesCleared = 0;
const clearEntryPayoutQuote = () => { quotesCleared++; };
const syncEntryActionLabels = () => {};
const setView = () => {};
const renderEntryPropsFromAnalyzed = props => { state.entryProps = props; };
let confirmed = false;
const window = {
  confirm: () => confirmed,
  EdgeIQReadyNow: {planTransfer: (draft, props, limit) =>
    draft.length + props.length > limit ? {error: "Draft full"} : {props: [...draft, ...props]}},
};
eval(source.slice(source.indexOf("function sendSelectedTrendingProps("), source.indexOf("function renderSportsbookSync(")) + `
  sendSelectedTrendingProps();
  assert.equal(state.entryProps, original);
  sendSelectedTrendingProps(true);
  assert.equal(state.entryProps, original);
  confirmed = true;
  sendSelectedTrendingProps(true);
  assert.deepEqual(state.entryProps, selected);
  assert.equal($("entry-mode").value, "paper");
  assert.equal(quotesCleared, 1);
`);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
