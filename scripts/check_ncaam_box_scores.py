"""Compare a single day of ESPN and CBBD results without changing settlement."""

import argparse
import json
import os
from datetime import date

from data.providers import college_basketball_data, espn

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=date.fromisoformat, help="Eastern game date (YYYY-MM-DD)")
    day = parser.parse_args().date
    if not os.getenv("CBBD_API_KEY", "").strip():
        parser.exit(2, "Set CBBD_API_KEY in EdgeIQ's local .env before checking box scores.\n")
    print(json.dumps(college_basketball_data.crosscheck_day(day, espn.fetch_final_stats("NCAAM", day)), indent=2))
