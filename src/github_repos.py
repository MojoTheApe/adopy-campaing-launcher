"""The project's GitHub repositories, in one place (ACL-3138).

Every Python caller reads the owner/repo names from here. Files that cannot
import Python (``Install ACL.bat``, ``Install ACL.command``, the Cloudflare
workers and their ``wrangler.toml``) keep one literal each, and
``tests/test_github_repos.py`` checks them against this module and fails on any
new hard-coded name.

To rename the source repository (for example, a transfer to another owner), set
``SOURCE`` to the new name and add the old one to ``PREVIOUS_SOURCES``: existing
clones and release tags that link CI runs under the old name stay valid.

Existing machine overrides keep their own place and precedence:
``ACL_RELEASES_REPO`` (the packaged updater's channel), ``ACL_LIBRARY_REPO``
(team library) and ``ACL_REPO_URL`` (board links).
"""
from __future__ import annotations

#: The source code repository (this project).
SOURCE = "maragents/adopy-campaing-launcher"
#: Earlier names of the source repository, newest first. Still accepted as the
#: project's remote and in release-tag CI links.
PREVIOUS_SOURCES: tuple[str, ...] = ("MojoTheApe/adopy-campaing-launcher",)
#: Published releases of the packaged app (release badge).
RELEASES = "MojoTheApe/acl-releases"
#: Team library (targets, ad texts, form templates).
LIBRARY = "MojoTheApe/acl-lib"
#: Shared tracker engine (process tooling; pinned elsewhere, listed for reference).
TRACKER_ENGINE = "MojoTheApe/task-tracker"


#: GitHub's numeric id of the source repository. Unlike the name, it survives a
#: transfer or rename, so a CI run is recognised as ours by it (ACL-3191).
SOURCE_ID = 1346243985


def accepted_sources() -> tuple[str, ...]:
    """The current source name first, then every previous one."""
    return (SOURCE, *PREVIOUS_SOURCES)


def source_repo_names() -> tuple[str, ...]:
    """The repository part of every accepted name, without its owner, deduplicated."""
    return tuple(dict.fromkeys(name.split("/", 1)[1] for name in accepted_sources()))


def is_source(repository: object) -> bool:
    """True for a GitHub API repository object that is the ACL source repository.

    Ours when its id is ``SOURCE_ID`` or its full name, ignoring case, is an
    accepted name. A name that merely ends like ours is not.
    """
    if not isinstance(repository, dict):
        return False
    repo_id = repository.get("id")
    if type(repo_id) is int and repo_id == SOURCE_ID:
        return True
    name = repository.get("full_name")
    return isinstance(name, str) and name.lower() in {n.lower() for n in accepted_sources()}
