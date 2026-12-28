"""Portable project repository identity across a rename or owner transfer.

A project may declare ``project.repository_id`` (the stable GitHub database id)
and ``project.previous_repositories`` (exact former ``owner/name`` values).

* Live GitHub objects (PR base/head repositories, workflow runs, webhooks, the
  Actions environment, GraphQL ``nameWithOwner``) match by the configured id, or
  by the current name exactly as before. A previous name never matches live
  data: GitHub never reports it after a move and a re-created repository under
  that name is a different repository.
* Stored records (state envelopes, archives, pauses, receipts, signed records,
  saved documents) match the current name or a declared previous name.
* Writers always stamp the current name.

A project that declares neither field compares exactly as it did before. Each
call site keeps its own case rule through ``casefold``. Python 3.9, stdlib only.
"""
import re

NAME = re.compile(r'[\w.-]+/[\w.-]+')
MAX_PREVIOUS = 8
RENAMED = 'repository-renamed'


class IdentityError(ValueError):
    """A configured repository id that GitHub contradicts: correct the id."""


def _project(config):
    project = config.get('project') if isinstance(config, dict) else None
    if not isinstance(project, dict):
        raise ValueError('Project repository identity is unavailable')
    return project


def current(config):
    return _project(config)['repository']


def repository_id(config):
    value = _project(config).get('repository_id')
    return value if type(value) is int and value > 0 else None


def previous(config):
    value = _project(config).get('previous_repositories')
    return tuple(value) if isinstance(value, list) else ()


def accepted_names(config):
    """Current name first, then declared previous names; exact strings."""
    return (current(config),) + previous(config)


def validate(project):
    """Validate the optional identity fields of a config or registry row."""
    if not isinstance(project, dict):
        raise ValueError('Project repository identity is unavailable')
    if 'repository_id' in project:
        value = project['repository_id']
        if type(value) is not int or value <= 0:
            raise ValueError('project.repository_id must be a positive integer GitHub repository id')
    if 'previous_repositories' in project:
        value = project['previous_repositories']
        repository = project.get('repository')
        if (not isinstance(value, list) or len(value) > MAX_PREVIOUS
                or any(not isinstance(x, str) or not NAME.fullmatch(x) for x in value)
                or len({x.lower() for x in value}) != len(value)
                or not isinstance(repository, str)
                or repository.lower() in {x.lower() for x in value}):
            raise ValueError('project.previous_repositories must list at most 8 unique owner/name values '
                             'other than the current repository')
    return project


def _same(left, right, casefold):
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return left.lower() == right.lower() if casefold else left == right


def is_current(config, name, *, casefold=False):
    return _same(name, current(config), casefold)


def is_stored(config, name, *, casefold=False):
    """A recorded name: the current one or a declared previous one."""
    return any(_same(name, item, casefold) for item in accepted_names(config))


def stored_name(config, name, *, casefold=False):
    """The accepted name a stored value matches, or None."""
    for item in accepted_names(config):
        if _same(name, item, casefold):
            return item
    return None


def same_record(config, recorded, value, key='repository'):
    """A stored dict equals a fresh one, its ``key`` allowed to be a stored name.

    Records reviewed or scoped before a declared rename keep the name they
    were made under; everything else must stay identical.
    """
    if recorded == value:
        return True
    return (isinstance(recorded, dict) and isinstance(value, dict) and key in recorded
            and is_stored(config, recorded[key]) and dict(recorded, **{key: value.get(key)}) == value)


def digest_matches(config, recorded, value, digest, key='repository'):
    """A stored digest of ``value`` made under the current or a previous name."""
    if not isinstance(value, dict) or key not in value:
        return recorded == digest(value)
    return any(recorded == digest(dict(value, **{key: name})) for name in accepted_names(config))


def id_matches(config, value):
    expected = repository_id(config)
    return expected is not None and type(value) is int and value == expected


def is_live(config, repo, *, casefold=False):
    """A live GitHub repository object (``{'id', 'full_name'}``).

    With a configured id, an object reporting another id is never the project,
    whatever its name; otherwise the id or the current name decides.
    """
    if not isinstance(repo, dict):
        return False
    return is_live_name(config, repo.get('full_name'), repo.get('id'), casefold=casefold)


def is_live_name(config, name, repo_id=None, *, casefold=False):
    """A live name with its optional id (GraphQL ``databaseId``, Actions env)."""
    if id_matches(config, repo_id):
        return True
    if repository_id(config) is not None and type(repo_id) is int:
        return False
    return _same(name, current(config), casefold)


def is_live_api(api, repo, *, casefold=False):
    """Live check where only the project transport is at hand.

    The transport carries the configured name (``repository``) and, when the
    project declares one, its verified ``repository_id``.
    """
    if not isinstance(repo, dict):
        return False
    expected = getattr(api, 'repository_id', None)
    if type(expected) is int and type(repo.get('id')) is int:
        return repo['id'] == expected
    return _same(repo.get('full_name'), getattr(api, 'repository', None), casefold)


def env_id(env):
    raw = env.get('GITHUB_REPOSITORY_ID') if env is not None else None
    if isinstance(raw, str) and re.fullmatch(r'[1-9][0-9]{0,18}', raw):
        return int(raw)
    return None


def is_live_env(config, env, *, casefold=False):
    """GitHub Actions: GITHUB_REPOSITORY_ID equals the id, or the name is current."""
    return is_live_name(config, env.get('GITHUB_REPOSITORY'), env_id(env), casefold=casefold)


def verify_live(request, root, repository_id_value):
    """Before any read: the repository at ``root`` reports the registered id.

    Returns the name GitHub reports for it, or None without a registered id.
    """
    if repository_id_value is None:
        return None
    actual = request(root)
    if not isinstance(actual, dict) or type(actual.get('id')) is not int or actual['id'] != repository_id_value:
        raise IdentityError('project.repository_id does not match the GitHub repository at ' + root
                            + '; correct the registered id')
    name = actual.get('full_name')
    return name if isinstance(name, str) and NAME.fullmatch(name) else None


def reroute(request, name, live):
    """Send every path below ``repos/<name>`` to the verified live name."""
    if live == name:
        return request
    root = 'repos/' + name

    def routed(path, *args, **kwargs):
        if isinstance(path, str) and re.match(re.escape(root) + r'(?=[/?]|\Z)', path, re.I):
            path = 'repos/' + live + path[len(root):]
        return request(path, *args, **kwargs)
    return routed


def live_name(request, config, env=None):
    """The name GitHub reports for the configured id, verified by one read.

    In Actions, a matching GITHUB_REPOSITORY_ID locates the repository by its
    own GITHUB_REPOSITORY, so a repository re-created under the configured
    name is not even read. Without a configured id nothing is requested.
    """
    if repository_id(config) is None:
        return current(config)
    name = current(config)
    if env is not None and id_matches(config, env_id(env)) and NAME.fullmatch(env.get('GITHUB_REPOSITORY') or ''):
        name = env['GITHUB_REPOSITORY']
    actual = request('repos/' + name)
    return rename_window(config, actual) or current(config)


def same_project(left, right):
    """Two configs (base vs running, registry vs remote) name the same project.

    Two declared ids decide alone: different ids are never the same project,
    whatever the names. When only one side declares an id (the id is being
    added in a reviewed change, or the registry got it first), the names
    decide: the current name, or a declared previous name of either side.
    """
    left_id, right_id = repository_id(left), repository_id(right)
    if left_id is not None and right_id is not None:
        return left_id == right_id
    if current(left) == current(right):
        return True
    return current(right) in previous(left) or current(left) in previous(right)


def issue_urls(config):
    return tuple('https://github.com/' + name for name in accepted_names(config))


def rename_window(config, actual):
    """Verify the configured id against ``GET repos/<current>`` once.

    Returns the name GitHub reports when it differs from the configured one
    (the window between a transfer and the configuration flip), else None.
    """
    expected = repository_id(config)
    if expected is None:
        return None
    if not isinstance(actual, dict) or type(actual.get('id')) is not int:
        raise IdentityError('GitHub did not report the repository id needed to verify project.repository_id')
    if actual['id'] != expected:
        raise IdentityError('project.repository_id does not match the GitHub repository ' + current(config)
                         + '; correct the configured id')
    name = actual.get('full_name')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('GitHub reported an invalid repository name')
    return None if name == current(config) else name


def recorded_names(anchor, *histories):
    """The anchor name plus names it was re-stamped from, per audited state rows.

    Shared-state validators without a config accept a record under a previous
    name only when the state itself retains the ``repository-renamed`` audit
    row that moved its anchor away from that name.
    """
    names = [anchor]
    rows = [row for history in histories if isinstance(history, list)
            for row in history if isinstance(row, dict) and row.get('event') == RENAMED]
    changed = True
    while changed and len(names) <= MAX_PREVIOUS:
        changed = False
        for row in rows:
            old = row.get('from')
            if row.get('to') in names and isinstance(old, str) and NAME.fullmatch(old) and old not in names:
                names.append(old)
                changed = True
    return tuple(names)


def state_names(shared, anchor, accepted=None):
    """Accepted stored names for records under a state section anchor.

    With the configured names, those alone decide (audit rows add nothing);
    only a reader without a config derives previous names from the audit rows.
    """
    if accepted is not None:
        names = [anchor]
        for name in accepted:
            if name not in names:
                names.append(name)
        return tuple(names)
    histories = []
    if isinstance(shared, dict):
        for field in ('execution', 'delivery_workflow'):
            section = shared.get(field)
            if isinstance(section, dict):
                histories.append(section.get('history'))
    return recorded_names(anchor, *histories)
