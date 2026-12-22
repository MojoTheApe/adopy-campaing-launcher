#!/usr/bin/env python3
"""ACL operator entry point: preserve local adoption preflight before the exact shared client."""
from pathlib import Path
import runpy
import sys


def main():
    from acl_adoption import guard_tracker
    try:
        guard_tracker(sys.argv[1:])
        if __package__:
            from .acl_coordination import check
        else:
            from acl_coordination import check
        result = check(sys.argv[1:])
        if result is not None:
            return result
        # ACL-3286: an owner-only acceptance line refuses review before the shared client runs.
        from acl_owner_lines import preflight
        for warning in preflight(sys.argv[1:]):
            print(warning, file=sys.stderr)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    runpy.run_path(str(Path(__file__).resolve().with_name('task_tracker.py')), run_name='__main__')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
