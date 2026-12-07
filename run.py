#!/usr/bin/env python3
"""Unified entry point from project root (fb_agents).

  python run.py upload-plan … — Agent 8 only from a plan CSV.

ACL-3094: the workbook-only subcommands (analyze, upload-bridge, morning) and
the legacy "no subcommand means analyze" were removed; statistics come only
from BI and the local archive, which the dashboard reads.
"""
from __future__ import annotations

import os
import sys

_root = os.path.dirname(os.path.abspath(__file__))
if _root not in sys.path:
    sys.path.insert(0, _root)
os.chdir(_root)

_UPLOAD_PLAN_ALIASES = frozenset({"upload-plan", "plan"})


def _run_upload_plan(argv_tail: list[str]) -> None:
    from src.upload_agent.build_upload_excel import (  # noqa: PLC0415
        build_upload_plan_argument_parser,
        run_upload_plan_from_args,
    )

    args = build_upload_plan_argument_parser().parse_args(argv_tail)
    code = run_upload_plan_from_args(args)
    if code != 0:
        sys.exit(code)


def _print_cli_help() -> None:
    print(
        """fb_agents - unified CLI

  python run.py upload-plan [OPTIONS] PLAN.csv   Agent 8: plan CSV -> upload workbook
                                      (positional plan + -o / -e like build_upload_excel)

Environment:
  UPLOAD_FB_EXCEL         - Upload FB template path
"""
    )


def main() -> None:
    argv = sys.argv[1:]
    if argv and argv[0].strip().lower() in ("-h", "--help", "help"):
        _print_cli_help()
        return
    head = argv[0].strip().lower() if argv else ""
    if head in _UPLOAD_PLAN_ALIASES:
        tail = argv[1:]
        if not tail or tail[0].strip().lower() in ("-h", "--help"):
            from src.upload_agent.build_upload_excel import (  # noqa: PLC0415
                build_upload_plan_argument_parser,
            )

            build_upload_plan_argument_parser().print_help()
            return
        _run_upload_plan(tail)
        return

    _print_cli_help()
    sys.exit(2)


if __name__ == "__main__":
    main()
