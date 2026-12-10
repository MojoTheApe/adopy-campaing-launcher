"""The project's GitHub repositories, in one place (ACL-3138).

Every Python caller reads the owner/repo names from here. Files that cannot
import Python (``Install ACL.bat``, ``Install ACL.command``, the Cloudflare
workers and their ``wrangler.toml``) keep one literal each, and
``tests/test_github_repos.py`` checks them against this module and fails on any
new hard-coded name.

To rename the source repository (for example, a move to an organization), set
``SOURCE`` to the new name and add the old one to ``PREVIOUS_SOURCES``: existing
clones and release tags that link CI runs under the old name stay valid.

Existing machine overrides keep their own place and precedence:
``ACL_RELEASES_REPO`` (the packaged updater's channel), ``ACL_LIBRARY_REPO``
(team library) and ``ACL_REPO_URL`` (board links).
"""
from __future__ import annotations

#: The source code repository (this project).
SOURCE = "MojoTheApe/adopy-campaing-launcher"
#: Earlier names of the source repository, newest first. Still accepted as the
#: project's remote and in release-tag CI links.
PREVIOUS_SOURCES: tuple[str, ...] = ()
#: Published releases of the packaged app (release badge).
RELEASES = "MojoTheApe/acl-releases"
#: Team library (targets, ad texts, form templates).
LIBRARY = "MojoTheApe/acl-lib"
#: Shared tracker engine (process tooling; pinned elsewhere, listed for reference).
TRACKER_ENGINE = "MojoTheApe/task-tracker"


def accepted_sources() -> tuple[str, ...]:
    """The current source name first, then every previous one."""
    return (SOURCE, *PREVIOUS_SOURCES)
