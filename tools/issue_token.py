#!/usr/bin/env python3
"""Token-issuer helper Offery can mirror.

Usage (secret only via environment, never as a CLI argument):
    GAFY_TOKEN_SECRET=... python tools/issue_token.py --user USER_ID --plan pro \
        [--ttl 900] [--base-url https://gafy-unified-fabrication-engine.streamlit.app/]

Prints the token, and the full subscriber link if --base-url is given.
Keep TTL short (default 15 minutes): the token travels in the URL.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from gafy_auth import issue_token  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Issue a Gafy AI Engine subscription token")
    parser.add_argument("--user", required=True, help="Offery user id")
    parser.add_argument("--plan", default="pro", help="Subscription plan name")
    parser.add_argument("--ttl", type=int, default=900, help="Token lifetime in seconds")
    parser.add_argument("--base-url", default="", help="Engine base URL to build the link")
    args = parser.parse_args()

    secret = os.environ.get("GAFY_TOKEN_SECRET", "").strip()
    if not secret:
        print("GAFY_TOKEN_SECRET environment variable is not set.", file=sys.stderr)
        return 2

    token = issue_token(args.user, args.plan, secret, ttl_seconds=args.ttl)
    print(token)
    if args.base_url:
        sep = "&" if "?" in args.base_url else "?"
        print(f"{args.base_url}{sep}token={token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
