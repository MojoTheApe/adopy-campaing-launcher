#!/usr/bin/env python3
"""Legacy campaign PoC: offline Graph draft preview only.

ACM campaign creation uses Graph API in the dashboard, always PAUSED. The
retired RPA source remains for potential authorized non-creation development.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from config.paths import load_env

load_env()

from src.fb_ads_rpa.preview import preview_campaign_drafts
from src.web import publish_api


def _demo_slots() -> list[dict]:
    """Two ads in one campaign — PoC default."""
    return [
        {
            "name": "RPA_PoC_Test",
            "targeting": "MX Broad",
            "os": "All",
            "age": "35-65",
            "budget": "10",
            "creative_type": "Image",
            "creative_id": "1",
            "copy": "Copy 1",
        },
        {
            "name": "RPA_PoC_Test",
            "targeting": "MX Broad",
            "os": "All",
            "age": "35-65",
            "budget": "10",
            "creative_type": "Image",
            "creative_id": "2",
            "copy": "Copy 2",
        },
    ]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Legacy RPA command: offline Graph draft preview only")
    p.add_argument("--account", required=True, help="Account label from ad_account_map.csv")
    p.add_argument("--country", default="MX", help="Country code")
    p.add_argument("--slots-json", help="JSON file with dashboard slot list")
    p.add_argument("--dry-run", action="store_true", help="Retired browser execution option; create drafts in the Graph dashboard")
    p.add_argument("--preview-only", action="store_true", help="No browser — validate drafts only")
    p.add_argument("--browser", choices=("multilogin", "dolphin"), help="Retained legacy argument; no browser execution")
    args = p.parse_args(argv)

    if not args.preview_only or args.dry_run:
        print("RPA campaign creation is retired. Use the Graph API dashboard to create PAUSED campaigns.", file=sys.stderr)
        return 2

    slots = _demo_slots()
    if args.slots_json:
        slots = json.loads(Path(args.slots_json).read_text(encoding="utf-8"))
    drafts = publish_api.build_drafts(slots, account_label=args.account, country=args.country)
    print(json.dumps(preview_campaign_drafts(drafts, graph_api=True), indent=2, ensure_ascii=False))
    return 1 if any(d.errors for d in drafts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
