#!/usr/bin/env python3
"""Generate and securely store random GenX master or operator bootstrap keys."""

from __future__ import annotations

import argparse
import sys

from genx_key_management import KEY_KINDS, SECRETS_FILE, save_secret


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=KEY_KINDS)
    parser.add_argument("--context", default="", help="Non-secret note about the key")
    parser.add_argument(
        "--save",
        action="store_true",
        required=True,
        help="Save the generated key in the restricted local key store",
    )
    args = parser.parse_args(argv)
    try:
        save_secret(args.kind, args.context)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Key generation failed: {error}", file=sys.stderr)
        return 1
    print(f"Generated and stored a fresh {args.kind} key at {SECRETS_FILE}; value withheld.")
    print("Use genx-keyset.py to install it. Existing live keys are not changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
