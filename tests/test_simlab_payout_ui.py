import shutil
import subprocess
from pathlib import Path

import pytest


def test_power_payout_comparison():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node required")
    script = r"""
const assert = require("node:assert/strict");
const source = require("fs").readFileSync("web/static/js/simlab.js", "utf8");
eval(source.slice(source.indexOf("function comparePowerPayout"), source.indexOf("function showLineComparison")));
assert.equal(comparePowerPayout(0, 3, 60, 75), null);
assert.equal(comparePowerPayout(NaN, 3, 60, 75), null);
assert.deepEqual(comparePowerPayout(2.5, 3, 60, 75), {breakEven:40, required:72, difference:3});
assert.deepEqual(comparePowerPayout(2, NaN, 60, 75), {breakEven:50, required:null, difference:null});
assert.equal(comparePowerPayout(2, 3, 80, 95).required, 120);
assert.equal(comparePowerPayout(2, 3, null, 95).required, null);
assert.equal(comparePowerPayout(2, 3, 50, null).difference, null);
"""
    subprocess.run([node, "-e", script], cwd=Path(__file__).resolve().parents[1], check=True)
