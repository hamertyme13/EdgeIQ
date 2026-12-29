import shutil
import subprocess
from pathlib import Path

import pytest


def test_summary_preserves_probabilities_and_payout_uncertainty():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for frontend presentation test")
    script = r'''
global.window = {};
require('./web/static/js/entry-summary.js');
const assert = require('node:assert/strict');
const data = {
 entry: {platform:'PrizePicks', props:[{player:'A',stat:'Points',game:'A-B'},{player:'B',stat:'Points',game:'A-B'},{player:'C',stat:'Assists'}]},
 model_payout_analysis: {all_hit_probability:22, break_even_all_hit_multiplier:4.55, independent_all_hit_probability:20, correlation_matrix:[[1,.3,-.2],[.3,1,0],[-.2,0,1]]},
 payout_analysis: {expected_value:80,displayed_multiplier:5}, platform_value:{payout_verified:false}
};
const render = () => window.EdgeIQEntrySummary.render(data, String);
const html = render();
for (const text of ['22.0%', '20.0%', '2.0 percentage points', '4.55×', 'Unverified payout', '(0.30)', '(-0.20)', 'Game A-B appears on 2 legs.']) assert.ok(html.includes(text),text);
assert.ok(!html.includes('<li>'));
assert.ok(!html.includes('80.0%'));
assert.ok(!html.includes('5× ·'));
data.platform_value={payout_verified:true, authoritative_platform:'Underdog', authoritative_economics:data.payout_analysis};
assert.ok(!render().includes('80.0%'));
data.platform_value.authoritative_platform='PrizePicks';
assert.ok(render().includes('80.0%'));
data.platform_value={payout_verified:false};
data.model_payout_analysis={payout_type:'flex', all_hit_probability:25, source:'user_entered_payout', displayed_multiplier:3, expected_value:10};
assert.ok(render().includes('Depends on the payout table'));
assert.ok(render().includes('User-entered terms'));
assert.ok(render().includes('10.0%'));
data.model_payout_analysis={all_hit_probability:0};
assert.ok(render().includes('0.0%'));
assert.ok(render().includes('Unavailable'));
'''
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
