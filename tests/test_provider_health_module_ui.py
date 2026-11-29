import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the browser-module test")
def test_provider_health_module_renders_compact_and_runtime_status():
    script = r"""
const assert = require('node:assert/strict');
global.window = global;
require('./web/static/js/provider-health.js');
const elements = new Map();
const $ = (id) => {
  if (!elements.has(id)) elements.set(id, {innerHTML:'',textContent:'',value:'',classList:{toggle(){return true}},addEventListener(){},setAttribute(){}});
  return elements.get(id);
};
const calls = [];
const api = async (path) => {
  calls.push(path);
  if (path === '/api/runtime/status') return {items:[{label:'Model release',value:'Ready',status:'ready'},{label:'Settlement worker',value:'Running',status:'ready'}]};
  return {providers:[{name:'PrizePicks',status:'stale',configured:true,message:'Refresh needed'},
    {name:'<NewsAPI>',status:'stale',configured:true,message:'Refresh needed'}],summary:{connected:0,total:2},operations:{
      nba_points_board_cohort:{ran_at:'2026-10-24T13:00:00Z',complete:true,status:'captured',qualified_forecasts:0,qualified_forecasts_total:2,pregame_verified_locks_total:3,qualified_pregame_locks_total:2,captured_total:4,candidates:1,market_prior_verified_game_counts_total:{2:1,3:1},challenger_statuses_total:{minutes:{awaiting_holdout:1,insufficient_verified_minutes:3},shot_volume:{shadow_evaluation:1,insufficient_verified_shot_volume:3}},qualification_note:'Market-prior captures remain shadow-only.'},
      nba_points_shadow_settlement:{ran_at:'2026-10-24T15:00:00Z',settled:2,pending:1,deferred_future:3},
      nba_points_market_quotes:{captured_24h:3,last_captured_at:'2026-10-24T14:00:00Z'}
    }};
};
const state = {};
const module = global.EdgeIQProviderHealth.create({$,api,state,document:{querySelector:()=>({id:'dashboard'})},
  escapeHtml:x=>String(x ?? '').replaceAll('<','&lt;').replaceAll('>','&gt;'),friendlyStatus:x=>x,formatDateTime:x=>x,humanizeText:x=>x,sortProviderHealth:x=>x});
(async () => {
  await module.loadProviderStatus();
  assert.deepEqual(calls,['/api/data-health?compact=true']);
  assert.equal(state.providerHealth.providers.length,2);
  assert.match($('today-provider-status').textContent,/0\/1 sportsbook feeds fresh · 1 needs a refresh/);
  assert.match($('global-health-strip').innerHTML,/PrizePicks/);
  await module.loadRuntimeStatus();
  assert.match($('runtime-status-list').innerHTML,/Settlement worker/);
  assert.match($('global-model-status').textContent,/Ready/);
  await module.loadDataHealth();
  assert.equal(calls.at(-1),'/api/data-health');
  assert.match($('data-health-list').innerHTML,/Evidence collection/);
  assert.match($('data-health-list').innerHTML,/NBA Points board cohort: 2 qualified pregame forecasts from 4 captured player-games/);
  assert.match($('data-health-list').innerHTML,/2 of 4 NBA Points forecasts have qualified history and a verified pregame lock/);
  assert.match($('data-health-list').innerHTML,/NBA Points final-stat check: 2 settled, 1 still awaiting verified finals, 3 not yet due/);
  assert.match($('data-health-list').innerHTML,/Market-prior captures remain shadow-only/);
  assert.match($('data-health-list').innerHTML,/Most history-rich market-prior capture: 3\/5 verified regular-season games/);
  assert.match($('data-health-list').innerHTML,/1 forecasts with verified minutes · 1 with verified shot attempts/);
  assert.match($('data-health-list').innerHTML,/NBA Points market quotes: 3 captured in the past 24 hours/);
  assert.match($('data-health-list').innerHTML,/App response times/);
  assert.match($('data-health-list').innerHTML,/&lt;NewsAPI&gt;/);
  assert.doesNotMatch($('data-health-list').innerHTML,/<NewsAPI>/);
})().catch(error => { console.error(error); process.exitCode=1; });
"""
    subprocess.run(["node", "-e", script], check=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the browser-module test")
def test_today_provider_freshness_requires_producing_sportsbook_feed():
    script = r"""
const assert = require('node:assert/strict');
global.window = global;
require('./web/static/js/provider-health.js');
const elements = new Map();
const $ = (id) => {
  if (!elements.has(id)) elements.set(id, {textContent:'',innerHTML:'',classList:{toggle(){}},addEventListener(){},setAttribute(){}});
  return elements.get(id);
};
let providers = [
  {name:'PrizePicks',status:'available',configured:true,producing_data:false},
  {name:'Sleeper',status:'fresh',configured:true,producing_data:true},
  {name:'ESPN public',status:'stale',configured:true,producing_data:false},
];
const state = {providerRefreshInProgress:false};
const module = global.EdgeIQProviderHealth.create({$,api:async()=>({providers,summary:{},operations:{}}),state,
  document:{querySelector:()=>({id:'dashboard'})},escapeHtml:x=>x,friendlyStatus:x=>x,
  formatDateTime:x=>x,humanizeText:x=>x,sortProviderHealth:x=>x});
(async () => {
  await module.loadProviderStatus();
  assert.match($('today-provider-status').textContent,/1\/2 sportsbook feeds fresh · 1 needs a refresh/);
  state.providerRefreshInProgress = true;
  $('today-provider-status').textContent = 'Refreshing current provider offers...';
  await module.loadProviderStatus();
  assert.equal($('today-provider-status').textContent,'Refreshing current provider offers...');
  state.providerRefreshInProgress = false;
  providers = [{name:'PrizePicks',status:'fresh',configured:true,producing_data:true}];
  await module.loadProviderStatus();
  assert.equal($('today-provider-status').textContent,'Offers: 1 sportsbook feed fresh');
  providers = [{name:'ESPN public',status:'fresh',configured:true,producing_data:true}];
  await module.loadProviderStatus();
  assert.equal($('today-provider-status').textContent,'Offers: No sportsbook prop feed connected');
})().catch(error => {console.error(error);process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script], check=True)


def test_provider_health_module_loads_before_app():
    html = Path("web/static/index.html").read_text(encoding="utf-8")
    app = Path("web/static/app.js").read_text(encoding="utf-8")
    assert html.index('src="/static/js/provider-health.js') < html.index('src="/static/app.js')
    assert "window.EdgeIQProviderHealth.create" in app
    assert "async function loadProviderStatus()" not in app
    assert "async function loadDataHealth()" not in app
