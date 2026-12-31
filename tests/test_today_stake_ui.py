import shutil
import subprocess

import pytest


def test_today_never_shows_stake_for_blocked_or_paper_cards():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required")
    subprocess.run([node, "-e", """
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.money = value => '$' + value;
eval(source.slice(source.indexOf('function briefingStakeLabel('), source.indexOf('function renderBriefingSection(')));
const card = {stake: {amount: 9}, release_status: {ok: false}};
assert.equal(briefingStakeLabel(card, true), 'Stake withheld');
assert.equal(briefingStakeLabel({...card, release_status: undefined}, true), 'Stake withheld');
card.release_status.ok = true;
assert.equal(briefingStakeLabel({...card, type: 'candidate'}, true), 'Stake withheld');
assert.doesNotMatch(briefingStakeLabel(card, false), /\\$9/);
assert.equal(briefingStakeLabel(card, true), 'Suggested stake $9');
"""], check=True)


def test_suggestion_kelly_estimate_distinguishes_zero_from_unavailable():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required")
    subprocess.run([node, "-e", r"""
const assert = require('node:assert/strict');
const source = require('fs').readFileSync('web/static/app.js', 'utf8');
global.money = value => '$' + value;
global.escapeHtml = String;
eval(source.slice(source.indexOf('function suggestionKellyBlock('), source.indexOf('function confidenceMoveNotes(')));
const scenario = {stake: 10, available_bankroll: 500, modeled_probability: 40,
                  assumed_multiplier: 3, message: 'Not paid clearance.'};
assert.match(suggestionKellyBlock({kelly_scenario: scenario}), /estimate \$10.*\$500 in available funds.*assumed payout of 3 times the stake/);
assert.match(suggestionKellyBlock({kelly_scenario: {...scenario, stake: 0}}), /estimate \$0/);
assert.match(suggestionKellyBlock({kelly_scenario: {...scenario, stake: null}}), /estimate unavailable/);
assert.equal(quotedQuarterKelly(151.99, 3.0398, 0.4, 3), 3.03);
assert.equal(quotedQuarterKelly(151.99, 3.0398, 0.4, 2), 0);
assert.equal(quotedQuarterKelly(151.99, 1.259, 0.4, 3), 1.25);
assert.equal(quotedQuarterKelly(151.99, 3.0398, 0.4, 1), null);
"""], check=True)
