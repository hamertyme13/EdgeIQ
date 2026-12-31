"""Read-only inventory of PrizePicks payout quote provenance."""

import json

from web.application.prizepicks_quote_service import audit

if __name__ == "__main__":
    print(json.dumps(audit(), indent=2, sort_keys=True))
