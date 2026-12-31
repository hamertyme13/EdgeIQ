import shutil
import subprocess
from pathlib import Path

import pytest


def test_today_renders_monthly_metrics_and_polls_briefing_once():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required")
    script = r'''
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
const elements = {};
global.$ = id => elements[id] ||= {innerHTML:'',textContent:'',value:id==='props-platform'?'PrizePicks':'WNBA'};
global.pct = value => `${Number(value).toFixed(1)}%`;
global.money = value => `$${Number(value || 0).toFixed(2)}`;
global.escapeHtml = value => String(value);
eval(source.slice(source.indexOf('function renderStats('),source.indexOf('async function loadDashboard(')));
renderStats({record:'7-2',wins:7,losses:2,profit:120,bankroll:220,pending_entry_exposure:10,
  bankroll_transactions:{deposits:100,withdrawals:0},monthly_performance:{label:'October 2026',record:'0-1',
  wins:0,losses:1,profit:-10,roi:-100,wagered:10,current_streak:-1,max_drawdown:10,
  paper:{accuracy:100,decisions:1},recommendation_accuracy:{wins:0,losses:1,accuracy:0,tracked:1,decisions:1,pending:0,pushes:0,calibration_only:2,probability_unavailable:1,
  all_evaluated:{wins:2,losses:1,accuracy:66.7,tracked:3,decisions:3,pending:0,pushes:0},
  standard_lines:{paper:{props:{wins:235,losses:257},cards:{wins:34,losses:265}},paid:{}},
  high_score_by_version:{v1:{wins:0,losses:1,accuracy:0,decisions:1}},
  high_score_out_of_scale:{tracked:2},
  outcome_audit:{verified_legs:{wins:3,losses:2}, decisions_with_unresolved_legs:1,
    card_results:[{mode:'paper',legs:6,wins:0,losses:1}],
    all_hit_calibration:[{mode:'paper',legs:6,samples:1,predicted_pct:8,observed_pct:0,brier:0.0064}]}}}});
assert.match($('dashboard-stats').innerHTML,/0-1/);
assert.doesNotMatch($('dashboard-stats').innerHTML,/7-2/);
assert.match($('today-performance-period').textContent,/October 2026/);
assert.match($('recommendation-accuracy').innerHTML,/v1: 0–1/);
assert.match($('recommendation-accuracy').innerHTML,/EdgeIQ Standard Lines/);
assert.match($('recommendation-accuracy').innerHTML,/47.8%.*\s*<span>Verified prop hits · 235 \/ 492/);
assert.match($('recommendation-accuracy').innerHTML,/11.4%.*\s*<span>Full-card wins · 34 \/ 299/);
assert.match($('recommendation-accuracy').innerHTML,/Paid<\/h3>[\s\S]*No decisions/);
assert.match($('recommendation-accuracy').innerHTML,/60.0%/);
assert.match($('recommendation-accuracy').innerHTML,/2 cards scored above 100/);
assert.match($('recommendation-accuracy').innerHTML,/8.0% estimated, 0.0% all hit/);
assert.match($('recommendation-accuracy').innerHTML,/All evaluated/);
assert.match($('recommendation-accuracy').innerHTML,/66.7%/);
assert.match($('recommendation-accuracy').innerHTML,/2-1/);
assert.match($('recommendation-accuracy').innerHTML,/High EdgeIQ score 90\+/);
assert.match($('recommendation-accuracy').innerHTML,/Historical generator ranks are not reviewed scores/);
assert.match($('recommendation-accuracy').innerHTML,/All confidence buckets remain in calibration/);

const queued=[];
eval(source.slice(source.indexOf('function refreshProgressEstimate('),source.indexOf('function refreshProgressMarkup(')));
const started = Date.parse('2026-11-20T12:00:00Z');
const job = {status:'running', progress:40, started_at:new Date(started).toISOString(),
  progress_updated_at:new Date(started + 20000).toISOString()};
assert.deepEqual(refreshProgressEstimate(job, started + 25000), {progress:40,timer:'About 0:25 remaining'});
assert.equal(refreshProgressEstimate(job, started + 26000).timer, 'About 0:24 remaining');
assert.match(refreshProgressEstimate(job, started + 51000).timer, /Still working/);
assert.equal(refreshProgressEstimate({...job,status:'complete'}, started + 55000).progress, 100);
assert.equal(refreshProgressEstimate({...job,status:'failed'}, started + 55000).timer, 'Refresh failed');
global.window={clearTimeout:()=>{},setTimeout:fn=>(queued.push(fn),queued.length)};
global.document={querySelector:()=>({dataset:{dailyScanStatus:'scanning_props'}})};
global.state={dailyScanPoll:null,dailyScanPollStartedAt:Date.now()};
global.api=async()=>({current:{status:'scanning_props'},runs:[]});
global.renderDailyScanStatus=()=>{};
eval(source.slice(source.indexOf('async function loadDailyScanStatus('),source.indexOf('function renderDailyScanStatus(')));
pollDailyScanStatus(true);
assert.equal(queued.length,1);
Promise.resolve(queued.shift()()).then(async()=>{
  assert.equal(queued.length,1);
  pollDailyScanStatus(true);
  assert.equal(queued.length,2);
  await queued.shift()();
  assert.equal(queued.length,1);
  await queued.shift()();
  assert.equal(queued.length,1);
}).catch(error=>{throw error});
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
