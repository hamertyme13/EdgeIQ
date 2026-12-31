import shutil
import subprocess
from pathlib import Path

import pytest


def test_adding_a_leg_invalidates_previous_analysis_and_save_payload():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {disabled:false, textContent:'', classList:{add(){}}, value:'PrizePicks'};
global.window = global;
require('./web/static/js/state.js');
global.state = window.EdgeIQState;
global.entryReviewState = state.entry.review;
global.entryHandoffRequestId = 0;
state.entryProps = [{player:'A',stat:'Points',game_time:'1',platform:'PrizePicks'}];
entryReviewState.lastAnalysis = {score:90};
entryReviewState.lastEntryPayload = {props:[{player:'A'}]};
entryReviewState.analysisRequestId = 4;
state.recommendationSnapshotId = 'old-id';
global.setView = global.renderEntryProps = global.trackProductEvent = () => {};
eval(source.slice(source.indexOf('function entryDirectionAllowed('), source.indexOf('function loadPaperProps(')));
eval(source.slice(source.indexOf('function clearPreparedHandoff('), source.indexOf('function loadPaperProps(')));
const added = addFeedProp({player:'B', stat:'Points', line:12.5, game_time:'2',
  platform:'PrizePicks', direction:'Over', recommendation_snapshot_id:'new-id'});
assert.equal(added, true);
assert.equal(state.entryProps.length, 2);
assert.equal(entryReviewState.lastAnalysis, null);
assert.equal(entryReviewState.lastEntryPayload, null);
assert.equal(entryReviewState.analysisRequestId, 5);
assert.equal(state.recommendationSnapshotId, 'new-id');
for (const id of ['ai-review-entry','prepare-handoff','place-entry']) assert.equal($(id).disabled,true);
assert.equal($('entry-handoff').textContent, 'No handoff prepared yet.');
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_changed_balance_discards_in_flight_handoff_without_mutating_analysis():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {value:'', textContent:'', classList:{add(){},remove(){}}};
global.entryHandoffRequestId = 0;
global.entryReviewState = {analysisRequestId: 1, lastEntryPayload:{platform:'PrizePicks', props:[{player:'A'},{player:'B'}]}};
global.state = {entryProps:[{player:'A'},{player:'B'}]};
global.renderEntryHandoff = () => { throw Error('stale handoff rendered'); };
$('entry-platform').value='PrizePicks'; $('entry-mode').value='real';
$('entry-wager').value='10'; $('entry-multiplier').value='3';
$('entry-provider-balance').value='50';
let resolveRequest;
global.api = () => new Promise(resolve => { resolveRequest = resolve; });
eval(source.slice(source.indexOf('function clearPreparedHandoff('), source.indexOf('function invalidateEntryReview(')));
eval(source.slice(source.indexOf('async function prepareEntryHandoff('), source.indexOf('function renderEntryHandoff(')));
(async () => {
  const pending = prepareEntryHandoff();
  assert.equal(entryReviewState.lastEntryPayload.provider_available_balance, undefined);
  clearPreparedHandoff();
  resolveRequest({ready_for_handoff:true});
  await pending;
  assert.equal($('entry-handoff').textContent, 'No handoff prepared yet.');
})().catch(error => { console.error(error); process.exitCode=1; });
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_expired_handoff_cannot_be_reused():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {textContent:'', classList:{add(){}}};
global.entryHandoffRequestId = 2;
global.entryHandoffExpiresAt = Date.now() - 1;
eval(source.slice(source.indexOf('function clearPreparedHandoff('), source.indexOf('function invalidateEntryReview(')));
assert.equal(handoffIsCurrent(), false);
assert.equal(entryHandoffRequestId, 3);
assert.equal($('entry-handoff').textContent, 'No handoff prepared yet.');
assert.match($('entry-status').textContent, /Prepare a fresh handoff/);
entryHandoffExpiresAt = Date.now() + 60000;
assert.equal(handoffIsCurrent(), true);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_save_ignores_stale_provider_check_and_preserves_newer_builder_edits():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {value:'', textContent:'', disabled:false};
const button = {textContent:'Place Paid Entry'};
global.window = global;
require('./web/static/js/state.js');
global.state = window.EdgeIQState;
global.entryReviewState = state.entry.review;
state.entryProps = [{player:'A'}];
entryReviewState.lastEntryPayload = {props:[{player:'A'}], entry_mode:'real'};
entryReviewState.analysisRequestId = 1;
global.syncEntryPlatformFromProps = () => ['PrizePicks'];
global.readEntryPayoutSchedule = () => ({});
global.entryPayoutValidationMessage = () => '';
global.renderPlacementAudit = global.trackProductEvent = global.playCircuitSound = global.finishCircuitFeedback = () => {};
global.money = value => `$${value}`;
global.renderEntryProps = global.loadPending = global.loadDashboard = global.loadCommandCenter = () => {};
global.confirm = () => true;
$('entry-mode').value='real'; $('entry-wager').value='10'; $('entry-multiplier').value='3';
global.reviewEntryIdentity = async () => [];
eval(source.slice(source.indexOf('async function placeEntry('), source.indexOf('async function loadProviderSuggestions(')));
(async () => {
  let finishCheck;
  let saves=0;
  global.api = path => path.endsWith('placement-check')
    ? new Promise(resolve => finishCheck=resolve)
    : (saves++, Promise.resolve({id:1,settlement_tracking:'verified'}));
  const first=placeEntry(button);
  await Promise.resolve();
  entryReviewState.lastEntryPayload=null;
  entryReviewState.analysisRequestId++;
  state.entryProps=[{player:'B'}];
  finishCheck({ok:true, blocks:[], warnings:[]});
  assert.equal(await first,false);
  assert.equal(saves,0);
  assert.deepEqual(state.entryProps,[{player:'B'}]);

  entryReviewState.lastEntryPayload={props:[{player:'C'}], entry_mode:'real'};
  state.entryProps=[{player:'C'}];
  let finishSave;
  global.api = path => path.endsWith('placement-check')
    ? Promise.resolve({ok:true, blocks:[], warnings:[]})
    : (saves++, new Promise(resolve => finishSave=resolve));
  const second=placeEntry(button);
  await new Promise(resolve => setImmediate(resolve));
  entryReviewState.lastEntryPayload=null;
  entryReviewState.analysisRequestId++;
  state.entryProps=[{player:'D'}];
  finishSave({id:2,settlement_tracking:'verified'});
  assert.equal(await second,true);
  assert.equal(saves,1);
  assert.deepEqual(state.entryProps,[{player:'D'}]);
})().catch(error => {console.error(error); process.exit(1);});
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_paid_override_still_requires_submitted_entry_confirmation():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {value:'', textContent:'', disabled:false};
global.window = global;
require('./web/static/js/state.js');
global.state = window.EdgeIQState;
global.entryReviewState = state.entry.review;
state.entryProps = [{player:'A'}];
entryReviewState.lastEntryPayload = {props:[{player:'A'}], entry_mode:'real'};
global.syncEntryPlatformFromProps = () => ['PrizePicks'];
global.readEntryPayoutSchedule = () => ({});
global.entryPayoutValidationMessage = () => '';
global.renderPlacementAudit = global.playCircuitSound = global.finishCircuitFeedback = () => {};
global.chooseEntrySaveMode = async () => 'paid';
let confirmations = 0;
global.confirm = () => { confirmations++; return false; };
let saves = 0;
global.api = path => path.endsWith('placement-check')
  ? Promise.resolve({ok:false, blocks:['Weak card'], warnings:[], tracking_override_allowed:true})
  : (saves++, Promise.resolve({id:1}));
$('entry-mode').value='real'; $('entry-wager').value='10'; $('entry-multiplier').value='3';
global.reviewEntryIdentity = async () => [];
eval(source.slice(source.indexOf('async function placeEntry('), source.indexOf('async function loadProviderSuggestions(')));
(async () => {
  assert.equal(await placeEntry({textContent:'Track Paid Entry'}), false);
  assert.equal(confirmations, 1);
  assert.equal(saves, 0);
})().catch(error => {console.error(error); process.exit(1);});
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_analysis_preserves_offer_rules_and_snapshot_identity():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.state = {entryProps:[{player:'A', allowed_directions:['Over'], recommendation_snapshot_id:'snapshot-1', end_to_end_confirmed:true, settlement_provider:'ESPN'}]};
global.entryPropFromFeed = value => value;
global.uniqueUploadedProps = value => value;
global.syncEntryPlatformFromProps = global.renderEntryProps = () => {};
global.invalidateEntryReview = () => {throw Error('review should remain current')};
eval(source.slice(source.indexOf('function renderEntryPropsFromAnalyzed('), source.indexOf('function uniqueUploadedProps(')));
renderEntryPropsFromAnalyzed([{player:'A', confidence:91, projection:12.5}], false, true);
assert.deepEqual(state.entryProps[0].allowed_directions,['Over']);
assert.equal(state.entryProps[0].recommendation_snapshot_id,'snapshot-1');
assert.equal(state.entryProps[0].end_to_end_confirmed,true);
assert.equal(state.entryProps[0].confidence,91);
state.entryProps=[{player:'A'},{player:'A'}];
renderEntryPropsFromAnalyzed([{player:'A',line:12.5},{player:'A',line:12.5}], false, true);
assert.equal(state.entryProps.length,2);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_entry_market_duplicate_check_normalizes_player_and_stat():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.uploadedStatKey = value => String(value).toLowerCase().replace(/[^a-z0-9]/g,'');
eval(source.slice(source.indexOf('function sameEntryMarket('), source.indexOf('function syncEntryPlatformFromProps(')));
const existing = {player:'Azurá Stevens', sport:'WNBA', stat:'Points', line:12.5, game_time:''};
assert.equal(sameEntryMarket(existing,{player:'Azura Stevens',sport:'WNBA',stat:'Points',line:12.5,game_time:''}),true);
assert.equal(sameEntryMarket(existing,{player:'Azura Stevens',sport:'WNBA',stat:'Points',line:13.5,game_time:''}),false);
assert.equal(sameEntryMarket(existing,{player:'Azura Stevens',sport:'WNBA',stat:'Points',line:12.5,game_time:'2026-09-27T20:00:00Z'}),true);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_analysis_rejects_duplicate_markets_before_request():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.entrySourcePlatforms = () => ['PrizePicks'];
global.providerMaximumLegs = () => 6;
global.sameEntryMarket = (left,right) => left.player === right.player && left.stat === right.stat && left.line === right.line;
global.entryPayoutValidationMessage = () => '';
eval(source.slice(source.indexOf('function entryAnalysisValidationMessage('), source.indexOf('function clearEntryPayoutQuote(')));
const prop = {player:'A',sport:'WNBA',stat:'Points',line:12.5,direction:'Over'};
const message = entryAnalysisValidationMessage({platform:'PrizePicks',props:[prop,{...prop,direction:'Under'}]});
assert.match(message,/repeats a player, stat, and line/);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_editing_player_discards_old_provider_and_forecast_identity():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const original = {player:'Old', stat:'Points', line:12.5, projection:14, direction:'Over',
  platform:'PrizePicks', provider_player_id:'old-player', provider_event_id:'old-event',
  provider_offer_id:'old-offer', player_identity_id:8, game:'OLD @ OPP', game_time:'2026-09-27T20:00:00Z',
  team:'OLD', confidence:92, forecast_snapshot:{model:'old'}, recommendation_snapshot_id:'old-snapshot',
  leg_recommendation_snapshot_id:'old-leg', offer_snapshot_id:'old-offer-snapshot',
  end_to_end_confirmed:true, projection_source:'provider', auto_projected:false};
global.state = {entryProps:[original], lastAnalysis:null, recommendationOrigin:true};
global.entryReviewState = {lastAnalysis:null};
const elements = {};
global.$ = id => elements[id] ||= {innerHTML:'', textContent:'', value:'PrizePicks'};
global.escapeHtml = value => String(value);
global.directionBadge = value => value;
global.confidenceLabel = value => value == null ? 'Confidence unavailable' : `${value}% confidence`;
global.pct = value => String(value);
global.entryDirectionAllowed = () => true;
global.plainMatchup = value => value;
global.entrySourcePlatforms = () => ['PrizePicks'];
global.syncMobileSlip = () => {};
global.invalidateEntryReview = () => {};
eval(source.slice(source.indexOf('function gameStartInputValue('), source.indexOf('function entryPropFromFeed(')));
const fields = {player:'New', team:'OLD', game:'OLD @ OPP', game_time:'2026-09-27T16:00', stat:'Points', line:'12.5', projection:'14', direction:'Over'};
const editor = {querySelector: selector => ({value:fields[selector.match(/data-edit-field="([^"]+)/)[1]]})};
let saveHandler;
global.document = {
  querySelector: () => editor,
  querySelectorAll: selector => selector === '[data-save-prop]'
    ? [{dataset:{saveProp:'0'}, addEventListener:(_event, handler) => {saveHandler=handler}}]
    : [],
};
global.syncEntryPayoutTiers = () => {};
eval(source.slice(source.indexOf('function renderEntryProps()'), source.indexOf('function propFromForm()')));
renderEntryProps();
saveHandler();
const updated = state.entryProps[0];
for (const key of ['provider_player_id','provider_event_id','provider_offer_id','game','game_time','team','recommendation_snapshot_id']) assert.equal(updated[key],'');
assert.equal(updated.player_identity_id,null);
assert.equal(updated.projection,null);
assert.equal(updated.confidence,null);
assert.deepEqual(updated.forecast_snapshot,{});
assert.equal(updated.end_to_end_confirmed,false);
assert.equal(state.recommendationOrigin,false);

state.entryProps=[{...original}];
Object.assign(fields,{player:'New',team:'NEW',game:'NEW @ OPP',game_time:'2026-09-28T16:00'});
renderEntryProps(); saveHandler();
assert.equal(state.entryProps[0].team,'NEW');
assert.equal(state.entryProps[0].game,'NEW @ OPP');
assert.equal(state.entryProps[0].game_time,new Date('2026-09-28T16:00').toISOString());

state.entryProps=[{...original}];
Object.assign(fields,{player:'Old',team:'OLD',game:'OLD @ OPP',game_time:gameStartInputValue(original.game_time),direction:'Under'});
renderEntryProps(); saveHandler();
assert.equal(state.entryProps[0].offer_snapshot_id,'old-offer-snapshot');
assert.equal(state.entryProps[0].provider_offer_id,'old-offer');
assert.equal(state.entryProps[0].leg_recommendation_snapshot_id,'');
assert.equal(state.entryProps[0].confidence,null);

state.entryProps=[{...original}];
Object.assign(fields,{direction:'Over',line:'13.5'});
renderEntryProps(); saveHandler();
assert.equal(state.entryProps[0].offer_snapshot_id,'');
assert.equal(state.entryProps[0].provider_offer_id,'');
assert.equal(state.entryProps[0].provider_event_id,'old-event');
assert.equal(state.entryProps[0].standard_line,null);

state.entryProps=[{...original}];
Object.assign(fields,{line:'12.5',projection:'15'});
renderEntryProps(); saveHandler();
assert.equal(state.entryProps[0].offer_snapshot_id,'old-offer-snapshot');
assert.equal(state.entryProps[0].leg_recommendation_snapshot_id,'');
assert.equal(state.entryProps[0].projection_source,'user');

state.entryProps=[{...original},{...original,player:'Other'}];
global.sameEntryMarket=(left,right) => left.player===right.player && left.stat===right.stat && left.line===right.line;
Object.assign(fields,{player:'Other',projection:'14'});
renderEntryProps(); saveHandler();
assert.equal(state.entryProps[0].player,'Old');
assert.match($('entry-status').textContent,/repeats/);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_manual_builder_records_selected_sport_and_local_game_start():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const fields = {
  'prop-player':'Avery Example','prop-team':'SEA','prop-sport':'WNBA',
  'prop-stat':'Points','prop-line':'18.5','prop-projection':'',
  'prop-direction':'Over','entry-platform':'Underdog',
  'prop-game':'SEA vs LV','prop-game-time':'2026-10-01T19:30'
};
global.$ = id => ({value:fields[id]});
global.entryState = {selectedPlayerRecord:null,selectedPlayerIdentityId:null};
eval(source.slice(source.indexOf('function gameStartInputValue('), source.indexOf('function entryPropFromFeed(')));
eval(source.slice(source.indexOf('function propFromForm()'), source.indexOf('let entryPlayerLookupTimer')));
const prop = propFromForm();
assert.equal(prop.sport,'WNBA');
assert.equal(prop.platform,'Underdog');
assert.equal(prop.game,'SEA vs LV');
assert.equal(prop.game_time,new Date('2026-10-01T19:30').toISOString());
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)


def test_clear_entry_renders_empty_state_without_analysis_data():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const element = {className:'',innerHTML:''};
global.$ = () => element;
eval(source.slice(source.indexOf('function renderEmptyEntryAnalysis('), source.indexOf('function setupProviderGeneratorTabs(')));
renderEmptyEntryAnalysis();
assert.match(element.innerHTML,/Ready when your card is/);
assert.ok(!element.innerHTML.includes('Complete-card outlook'));
assert.match(source.slice(source.indexOf('function renderAnalysis('), source.indexOf('async function analyzeEntry(')),/EdgeIQEntrySummary\?\.render\(data/);
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
