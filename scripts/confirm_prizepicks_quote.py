"""Confirm a legacy Power Play multiplier from a PrizePicks receipt."""

import argparse
import json
from decimal import Decimal

from web.application.prizepicks_quote_service import confirm_legacy_power_quote

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry_id", type=int)
    parser.add_argument("multiplier", type=Decimal)
    parser.add_argument("--promotion", choices=("unknown", "none", "applied"), default="unknown")
    parser.add_argument("--confirm", action="store_true", required=True,
                        help="Attest that the multiplier was displayed on this exact PrizePicks card.")
    args = parser.parse_args()
    try:
        result = confirm_legacy_power_quote(args.entry_id, args.multiplier, args.promotion)
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result))
