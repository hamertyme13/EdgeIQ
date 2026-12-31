"""Run the non-promoting Ask EdgeIQ model benchmark preview locally."""

from __future__ import annotations

import argparse
import json
import os

from web.application.copilot_benchmark import run_preview
from web.application.copilot_planner import plan_with_ollama
from web.application.copilot_service import _grounded_answer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("planner", "analyst"), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--runtime", choices=("ollama", "lmstudio"), default="ollama")
    parser.add_argument("--repetitions", type=int, default=3, choices=range(1, 6))
    args = parser.parse_args()
    options = {}
    if args.runtime == "lmstudio":
        os.environ["EDGEIQ_LOCAL_LLM"] = "lmstudio"
        os.environ[f"LM_STUDIO_{args.role.upper()}_MODEL"] = args.model
        options = {
            "planner": lambda payload, **_: plan_with_ollama(payload, diagnostic=True, lm_studio_only=True),
            "analyst": lambda question, bundle, **_: _grounded_answer(question, bundle, lm_studio_only=True),
        }
    result = run_preview(args.role, args.model, repetitions=args.repetitions, **options)
    print(json.dumps({**result, "runtime": args.runtime}, indent=2))


if __name__ == "__main__":
    main()
