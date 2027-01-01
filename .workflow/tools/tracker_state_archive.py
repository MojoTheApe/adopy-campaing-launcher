"""Portable lossless state archives. Semantic callers always receive full state.

Outer9 wraps (and preserves) the incumbent wire format. Immutable archive bytes
are disposable-cacheable; only the current Git state blob establishes authority.
"""
import base64
import binascii
import zlib
import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

WIRE = 9
LIMIT = 1024 * 1024
WARN = (LIMIT * 80 + 99) // 100
ROTATE = 750 * 1024
MAX_ARCHIVE = 48 * 1024 * 1024
MAPS = (('execution', 'tasks'), ('execution', 'approvals'), ('execution', 'batches'),
        ('execution', 'completed'), ('execution', 'captures', 'operations'),
        ('delivery_workflow', 'tasks'), ('delivery_workflow', 'reviews'),
        ('delivery_workflow', 'promotions'), ('delivery_workflow', 'main_batches'),
        ('delivery_workflow', 'acceptances'))
LISTS = (('execution', 'history'), ('delivery_workflow', 'history'), ('maintenance_history',))
MISSING = object()
CACHE = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'task-tracker/state-archive'


class ArchiveConflict(ValueError):
    """The archive/live transaction did not advance the expected branch."""


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate state archive JSON key')
        value[key] = item
    return value


def loads(raw):
    def invalid(_):
        raise ValueError('Non-finite state archive number')
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    except (UnicodeError, TypeError, json.JSONDecodeError) as error:
        raise ValueError('Invalid state archive JSON') from error


def raw(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git_sha(data):
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()


def identity(value, length=40):
    return isinstance(value, str) and bool(re.fullmatch('[a-f0-9]{' + str(length) + '}', value))


def validate_activation(value):
    keys = {'schema_version', 'id', 'actor', 'session', 'claim', 'at', 'main_sha', 'source_state_sha', 'report'}
    if (not isinstance(value, dict) or set(value) != keys or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1 or not identity(value.get('id'), 32)
            or not identity(value.get('claim'), 32) or not identity(value.get('main_sha'))
            or not identity(value.get('source_state_sha'))
            or not isinstance(value.get('actor'), str) or not re.fullmatch(r'Maintainer-[A-Za-z0-9]{4,32}', value['actor'])
            or not isinstance(value.get('session'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{4,100}', value['session'])
            or not isinstance(value.get('report'), str) or not value['report'].strip()
            or len(value['report'].encode()) > 65536 or not isinstance(value.get('at'), str)
            or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|\+00:00)', value['at'])):
        raise ValueError('State archive requires its retained owned activation evidence')
    try: datetime.datetime.fromisoformat(value['at'].replace('Z', '+00:00'))
    except ValueError as error: raise ValueError('Invalid archive activation date') from error


def repository(value):
    if not isinstance(value, str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', value):
        raise ValueError('State archive requires an official repository identity')


def get(value, path, default=MISSING):
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


def parent(value, path):
    target = get(value, path[:-1])
    if not isinstance(target, dict):
        raise ValueError('Archive record has no original object parent')
    return target


def record_path(value):
    return (isinstance(value, list) and len(value) >= 2 and tuple(value[:-1]) in MAPS
            and isinstance(value[-1], str) and bool(re.fullmatch(r'[A-Za-z0-9:_-]{1,128}', value[-1])))


def names(repo, accepted):
    """Stored names a reader accepts: the current name, then declared previous ones."""
    if accepted is None:
        return (repo,)
    if not isinstance(accepted, (tuple, list)) or not accepted or accepted[0] != repo:
        raise ValueError('State archive accepted names must start with the current repository')
    return tuple(accepted)


def validate_archive(value, repo, source, accepted=None):
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'repository', 'source_state_sha', 'records', 'prefixes'}
            or type(value.get('schema_version')) is not int or value['schema_version'] != 1
            or value['repository'] not in names(repo, accepted) or value['source_state_sha'] != source
            or not isinstance(value['records'], list) or not isinstance(value['prefixes'], list)):
        raise ValueError('Archive format, repository or source snapshot differs')
    seen = set()
    for row in value['records']:
        if (not isinstance(row, dict) or set(row) != {'path', 'value'} or not record_path(row['path'])
                or tuple(row['path']) in seen or not isinstance(row['value'], dict)):
            raise ValueError('Invalid, duplicate or overlapping atomic archive record')
        seen.add(tuple(row['path']))
    seen = set()
    for row in value['prefixes']:
        if (not isinstance(row, dict) or set(row) != {'path', 'items'} or not isinstance(row['path'], list)
                or tuple(row['path']) not in LISTS or tuple(row['path']) in seen
                or not isinstance(row['items'], list) or not row['items']):
            raise ValueError('Invalid or duplicate archived history prefix')
        seen.add(tuple(row['path']))
    return value


def pointer(data, value):
    return {'path': '.tracker-archive/' + sha(data) + '.json', 'sha256': sha(data),
            'git_sha': git_sha(data), 'size': len(data), 'source_state_sha': value['source_state_sha']}


def archive_bytes(request, repo, selected, accepted=None, root=None):
    if (not isinstance(selected, dict) or set(selected) != {'path', 'sha256', 'git_sha', 'size', 'source_state_sha'}
            or not identity(selected['sha256'], 64) or not identity(selected['git_sha'])
            or not identity(selected['source_state_sha']) or type(selected['size']) is not int
            or not 0 < selected['size'] <= MAX_ARCHIVE
            or selected['path'] != '.tracker-archive/' + selected['sha256'] + '.json'):
        raise ValueError('Invalid immutable state archive pointer')
    cached = CACHE / (selected['sha256'] + '.json')
    def verify(data):
        if (len(data) != selected['size'] or sha(data) != selected['sha256'] or git_sha(data) != selected['git_sha']):
            raise ValueError('State archive length or content identity differs')
        value = loads(data)
        return validate_archive(value, repo, selected['source_state_sha'], accepted)
    try:
        descriptor = os.open(cached, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(descriptor, 'rb') as stream:
            data = stream.read(MAX_ARCHIVE + 1)
        return verify(data)
    except (OSError, ValueError):
        pass  # A disposable cache is never authority; fetch the immutable blob.
    blob = request('repos/' + (root or repo) + '/git/blobs/' + selected['git_sha'])
    if (not isinstance(blob, dict) or blob.get('sha') != selected['git_sha'] or blob.get('encoding') != 'base64'
            or type(blob.get('size')) is not int or blob['size'] != selected['size']
            or not isinstance(blob.get('content'), str) or len(blob['content']) > MAX_ARCHIVE * 2):
        raise ValueError('State archive blob is unavailable, truncated or oversized')
    try:
        data = base64.b64decode(''.join(blob['content'].split()), validate=True)
    except ValueError as error:
        raise ValueError('Invalid state archive blob encoding') from error
    value = verify(data)
    temporary = None
    try:
        CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.archive-', dir=CACHE)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, cached)
    except OSError:
        pass  # Unavailable caching does not weaken or prevent a verified read.
    finally:
        if temporary:
            try: os.unlink(temporary)
            except FileNotFoundError: pass
    return value


def pressure(wire):
    """Measure the active representation, excluding immutable history."""
    return len(raw(wire))


def warn(size):
    if size >= WARN:
        print(f'Warning: active Tracker state uses {size} of {LIMIT} bytes '
              f'({size * 100 // LIMIT}% of the 1 MiB limit).', file=sys.stderr)


def hydrate(wire, repo, snapshot_sha, request, accepted=None, root=None):
    """Read state; ``accepted`` adds declared previous names for stored records.

    ``root`` (default ``repo``) is the live name the archive blob is read from.
    """
    repository(repo)
    accepted = names(repo, accepted)
    if not isinstance(wire, dict):
        raise ValueError('State archive needs an object state')
    warn(pressure(wire))
    context = {'snapshot_sha': snapshot_sha, 'wire': copy.deepcopy(wire), 'archive': None}
    if wire.get('schema_version') != WIRE:
        return copy.deepcopy(wire), context
    if not identity(snapshot_sha):
        raise ValueError('State archive needs the exact source Git blob')
    if 'segment_store' in wire:
        snapshot = open_segments(wire, repo, snapshot_sha, request, accepted, root)
        context['segment_snapshot'] = snapshot
        return snapshot.restore(), context
    if (type(wire['schema_version']) is not int
            or set(wire) != {'schema_version', 'repository', 'activation', 'archive', 'state', 'overrides', 'deleted'}
            or wire['repository'] not in accepted or not isinstance(wire['activation'], dict)
            or not isinstance(wire['state'], dict) or wire['state'].get('schema_version') == WIRE):
        raise ValueError('Invalid state archive envelope')
    validate_activation(wire['activation'])
    archive = archive_bytes(request, repo, wire['archive'], accepted, root)
    result = reconstruct(wire, archive)
    context['archive'] = archive
    return result, context


def reconstruct(wire, archive):
    """Restore atomic records and history without a semantic partial-state view."""
    known = {tuple(row['path']) for row in archive['records']}
    overlays = []
    for field in ('overrides', 'deleted'):
        values = wire[field]
        if (not isinstance(values, list) or any(not record_path(path) for path in values)
                or len({tuple(path) for path in values}) != len(values)
                or not {tuple(path) for path in values} <= known):
            raise ValueError('Unknown or duplicate archive overlay path')
        overlays.append({tuple(path) for path in values})
    overrides, deleted = overlays
    if overrides & deleted:
        raise ValueError('Archive overrides and deletions overlap')
    result = copy.deepcopy(wire['state'])
    for row in archive['records']:
        path = row['path']; key = tuple(path); target = parent(result, path)
        present = path[-1] in target
        if key in overrides:
            if not present or not isinstance(target[path[-1]], dict):
                raise ValueError('Archive override needs its complete live record')
        elif present:
            raise ValueError('Unmarked archive/live record collision')
        elif key not in deleted:
            target[path[-1]] = copy.deepcopy(row['value'])
    for row in archive['prefixes']:
        tail = get(result, row['path'])
        if not isinstance(tail, list):
            raise ValueError('Archived history requires its explicit live tail')
        parent(result, row['path'])[row['path'][-1]] = copy.deepcopy(row['items']) + tail
    return result


def references(value):
    """Only explicit current ownership, never the entire historical journal."""
    issues, prs, captures = set(), set(), set()
    def visit(row):
        if isinstance(row, list):
            for child in row: visit(child)
        elif isinstance(row, dict):
            if type(row.get('issue')) is int: issues.add(str(row['issue']))
            numbers = row.get('issues')
            if isinstance(numbers, list): issues.update(str(n) for n in numbers if type(n) is int)
            if row.get('kind') == 'task' and type(row.get('id')) is int: issues.add(str(row['id']))
            if row.get('kind') == 'capture' and isinstance(row.get('id'), str): captures.add(row['id'])
            for key in ('pr', 'source_pr', 'promotion_pr', 'main_pr'):
                if type(row.get(key)) is int: prs.add(str(row[key]))
            if isinstance(row.get('main_prs'), list):
                prs.update(str(n) for n in row['main_prs'] if type(n) is int)
            for key, child in row.items():
                if key not in ('history', 'policy_reconciliations') and isinstance(child, (dict, list)): visit(child)
    visit(value)
    return issues, prs, captures


def pending(row, state):
    if not (row.get('state') == 'merged' or row.get('kind') == 'direct' and row.get('state') == 'completed'):
        return False
    auth = row.get('delivery_request') or {}
    if auth.get('state') != 'requested': return False
    numbers = row.get('issues') or ([row.get('subject', {}).get('id')] if row.get('subject', {}).get('kind') == 'task' else [])
    expected = set(row.get('main_prs') or [row.get('finalization', {}).get('main_pr')]) - {None}
    if not numbers or not expected: return True
    carried = (row.get('partial_recovery') or {}).get('carryovers')
    carried = carried if isinstance(carried, dict) else {}
    parts = row.get('member_receipts')
    parts = parts if isinstance(parts, dict) else {}
    for number in numbers:
        receipt = get(state, ('delivery_workflow', 'tasks', str(number)), {})
        candidates = [receipt, *receipt.get('history', [])]
        # An owner-signed partial batch delivers only its part of a carried
        # parent and records that receipt on the batch; the parent stays open.
        part = parts.get(str(number)) if str(number) in carried else None
        if isinstance(part, dict):
            candidates += [part, *part.get('history', [])]
        if not any(isinstance(r, dict) and r.get('state') == 'verified'
                   and expected <= {s.get('pr') for s in r.get('sources', [])}
                   for r in candidates):
            return True
    return False


def superseded(row, state):
    """Only terminal, unclaimed members can outlive a cancelled batch."""
    if (row.get('state') not in ('cancelled', 'cancelled-before-merge')
            or pending(row, state) or 'merged_recovery' in row or 'partial_recovery' in row):
        return False
    numbers = row.get('issues')
    execution = state.get('execution', {})
    tasks = execution.get('tasks', {})
    claims = execution.get('claims', {})
    return isinstance(numbers, list) and bool(numbers) and all(
        type(n) is int and str(n) not in claims
        and tasks.get(str(n), {}).get('state') in ('merged', 'archived')
        for n in numbers)


def extract(state, repo, source, tail=32, completion=None):
    """Archive closed records only; all existing semantics run after hydration."""
    live = copy.deepcopy(state); execution = state.get('execution') or {}
    subjects = [state.get('active'), state.get('run'), state.get('release_rollover'),
                execution.get('claims'), execution.get('review'), execution.get('source_reviews'),
                [({'issue': n} if type(n) is int else n) for n in execution.get('review_queue', [])],
                execution.get('integration')]
    if (execution.get('intake') or {}).get('state') == 'running': subjects.append(execution['intake'])
    stage = get(state, ('delivery_workflow', 'stage'), {})
    if stage.get('state') != 'promoted': subjects.append(stage)
    subjects.extend(row for row in get(state, ('task_pause', 'records'), {}).values() if row.get('state') == 'paused')
    for key, row in execution.get('tasks', {}).items():
        if row.get('state') not in ('merged', 'archived'):
            subjects.append(row); subjects.append({'issue': int(key)} if key.isdigit() else row.get('subject'))
    for key, row in get(state, ('delivery_workflow', 'tasks'), {}).items():
        terminal = get(state, ('execution', 'tasks', key), {}).get('state') == 'archived'
        if row.get('state') != 'verified' and not terminal and completion != 'reviewed-merge':
            subjects.extend([row, {'issue': int(key)} if key.isdigit() else None])
    subjects.extend(row for row in execution.get('batches', {}).values() if pending(row, state))
    subjects.extend(row for row in execution.get('completed', {}).values() if pending(row, state))
    issues, prs, captures = references(subjects)
    records = []
    for path in MAPS:
        rows = get(state, path, {})
        if not isinstance(rows, dict): raise ValueError('State archive record collection must be an object')
        for key, row in rows.items():
            if not isinstance(row, dict): raise ValueError('State archive records must remain objects')
            own = {name: row[name] for name in ('issue', 'issues', 'subject', 'pr', 'main_prs', 'source_pr', 'promotion_pr') if name in row}
            row_issues, row_prs, row_captures = references(own)
            eligible = not (row_issues & issues or row_prs & prs or row_captures & captures)
            if path in (('execution', 'tasks'), ('execution', 'approvals'), ('delivery_workflow', 'tasks')):
                number = str(row.get('subject', {}).get('id', key)).removeprefix('task:')
                # Cold records may mention live work in old shared delivery
                # manifests. Their own identity determines physical retention;
                # the full record is always restored before semantic lookup.
                eligible = number not in issues
                terminal = get(state, ('execution', 'tasks', key), {}).get('state') in ('merged', 'archived')
                if path == ('execution', 'tasks'): eligible = eligible and row.get('state') in ('merged', 'archived')
                elif path == ('delivery_workflow', 'tasks'):
                    eligible = eligible and (row.get('state') == 'verified' or completion == 'reviewed-merge'
                        or get(state, ('execution', 'tasks', key), {}).get('state') == 'archived')
                else: eligible = eligible and terminal
            elif path == ('execution', 'batches') and row.get('state') in ('cancelled', 'cancelled-before-merge'):
                eligible = superseded(row, state) and not (row_prs & prs or row_captures & captures)
            elif path in (('execution', 'batches'), ('execution', 'completed')):
                eligible = eligible and (path == ('execution', 'completed') or
                    row.get('state') in ('merged', 'completed')) and not pending(row, state)
            elif path == ('execution', 'captures', 'operations'):
                eligible = eligible and key not in captures and row.get('state') in ('completed', 'cancelled-before-merge')
            else:
                eligible = eligible and key not in prs
            if eligible:
                record = list(path) + [key]
                if not record_path(record): raise ValueError('Unsupported native archive record key')
                records.append({'path': record, 'value': copy.deepcopy(row)})
                del get(live, path)[key]
    prefixes = []
    for path in LISTS:
        values = get(state, path)
        if values is MISSING: continue
        if not isinstance(values, list): raise ValueError('State archive history must be a list')
        cut = max(0, len(values) - tail)
        if cut:
            prefixes.append({'path': list(path), 'items': copy.deepcopy(values[:cut])})
            parent(live, path)[path[-1]] = copy.deepcopy(values[cut:])
    archive = {'schema_version': 1, 'repository': repo, 'source_state_sha': source,
               'records': records, 'prefixes': prefixes}
    validate_archive(archive, repo, source)
    return live, archive


def compact_extract(state, repo, source, completion=None):
    """Explicit idle-only physical repack; pending delivery rows remain live.

    This is surveillance of proven terminal rows, not a lifecycle transition.
    Caller must own idle maintenance and establish no pending delivery; all
    semantic consumers still restore the complete original record values.
    """
    live, archive = extract(state, repo, source, 0, completion)
    # Normal rotations may archive pending rows under reviewed-merge or archived
    # task exceptions. Explicit conservative repack retains every non-verified
    # delivery row in the live envelope, including previously archived rows.
    retained = []
    for record in archive['records']:
        path = record['path']
        if path[:2] == ['delivery_workflow', 'tasks'] and record['value'].get('state') != 'verified':
            parent(live, path)[path[-1]] = copy.deepcopy(record['value'])
        else:
            retained.append(record)
    archive['records'] = retained
    closed = {key for key, row in get(state, ('execution', 'tasks'), {}).items()
              if row.get('state') in ('merged', 'archived')}
    for path in MAPS:
        rows = get(live, path, {})
        for key, row in list(rows.items()):
            eligible = False
            if path in (('execution', 'tasks'), ('execution', 'approvals')):
                eligible = key in closed
            elif path == ('delivery_workflow', 'tasks'):
                eligible = key in closed and row.get('state') == 'verified'
            elif path == ('execution', 'batches'):
                eligible = row.get('state') in ('merged', 'completed') and not pending(row, state)
            elif path == ('execution', 'completed'):
                eligible = not pending(row, state)
            elif path == ('delivery_workflow', 'reviews'):
                numbers = row.get('issues')
                eligible = isinstance(numbers, list) and bool(numbers) and all(
                    type(n) is int and str(n) in closed for n in numbers)
            if eligible:
                archive['records'].append({'path': list(path) + [key], 'value': rows.pop(key)})
    validate_archive(archive, repo, source)
    return live, archive


def envelope(state, repo, selected, activation, overrides=(), deleted=()):
    return {'schema_version': WIRE, 'repository': repo, 'archive': selected, 'activation': copy.deepcopy(activation),
            'state': state, 'overrides': sorted(overrides), 'deleted': sorted(deleted)}


ANCHORS = ('task_pause', 'ci_retry', 'completion', 'execution_contract')


def stale_names(state, repo, context=None):
    """Recorded envelope/section names that differ from the current one.

    A task pause has always been compared case-insensitively, so a pause that
    differs from the current name only by case is not stale.
    """
    found = []
    wire = (context or {}).get('wire')
    if isinstance(wire, dict) and wire.get('schema_version') == WIRE and wire.get('repository') != repo:
        found.append(wire['repository'])
    for field in ANCHORS:
        section = state.get(field) if isinstance(state, dict) else None
        if isinstance(section, dict) and 'repository' in section and section['repository'] != repo:
            value = section['repository']
            if field == 'task_pause' and isinstance(value, str) and value.casefold() == repo.casefold():
                continue
            found.append(value)
    return found


def _previous(name, field, accepted):
    """The declared previous name a recorded name stands for, or None."""
    if name in accepted[1:]:
        return name
    if field == 'task_pause' and isinstance(name, str):
        matches = [item for item in accepted[1:] if item.casefold() == name.casefold()]
        return matches[0] if matches else None
    return None


def restamp(state, repo, accepted, context=None, audit=None):
    """Stamp the current name after a declared rename, with one audit row.

    Only names already accepted as previous are re-stamped (a task pause by
    its historic case-insensitive rule); anything else is left for the readers
    to refuse. A legacy state without any history list gets the ordinary
    ``delivery_workflow.history`` for the row, so readers without a
    configuration still accept every record made before the rename.
    Archive blobs stay immutable and keep the name they were written under.
    The row is appended only when the latest retained rename row does not
    already record this move, so the read-side and write-side passes and a
    replay after a CAS conflict add exactly one row.
    """
    accepted = names(repo, accepted)
    stale = stale_names(state, repo, context)
    if not stale:
        return state
    previous = []
    for name in stale:
        fields = [field for field in ANCHORS if isinstance(state.get(field), dict) and state[field].get('repository') == name]
        mapped = {_previous(name, field, accepted) for field in fields or [None]}
        if None in mapped:
            return state
        previous.extend(sorted(mapped))
    result = copy.deepcopy(state)
    history = None
    for path in (('execution', 'history'), ('delivery_workflow', 'history')):
        found = get(result, path)
        if isinstance(found, list):
            history = found
            break
    if history is None:
        workflow = result.setdefault('delivery_workflow', {})
        if not isinstance(workflow, dict) or 'history' in workflow:
            return state  # malformed: left for the ordinary validators
        history = workflow['history'] = []
    for field in ANCHORS:
        section = result.get(field)
        if isinstance(section, dict) and 'repository' in section:
            section['repository'] = repo
    audit = audit or {}
    at = audit.get('at') or datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    # One row per distinct previous name moved to the current one, so readers
    # without a configuration accept every re-stamped name. Rows already
    # recorded for this move (the trailing rows naming the current target)
    # are not repeated by the read/write passes or a CAS replay.
    rows = [r for r in history if isinstance(r, dict) and r.get('event') == 'repository-renamed']
    trailing = []
    for r in reversed(rows):
        if r.get('to') != repo:
            break
        trailing.append(r.get('from'))
    for name in dict.fromkeys(previous):
        if name not in trailing:
            history.append({'event': 'repository-renamed', 'from': name, 'to': repo,
                            'repository_id': audit.get('repository_id'), 'at': at})
    return result


def plan(state, repo, expected_sha, context=None, activation=None, completion=None, accepted=None, audit=None, compact=False):
    repository(repo)
    if context is not None and context['snapshot_sha'] != expected_sha:
        raise ValueError('Archive codec context belongs to a different state snapshot')
    if context is not None and ('segment_snapshot' in context or 'segment_store' in context['wire']):
        raise ValueError('Use the segmented writer or owned legacy recovery for this state')
    if accepted is not None:
        state = restamp(state, repo, accepted, context, audit)
    if compact and (context is None or context['archive'] is None):
        raise ValueError('Repack requires an existing verified archive')
    if compact and raw(reconstruct(context['wire'], context['archive'])) != raw(state):
        raise ValueError('Repack must preserve the exact current logical state; reconcile other changes separately')
    if context is None or context['archive'] is None:
        if activation is None:
            warn(pressure(state))
            return {'wire': state, 'archive_bytes': None}
    else:
        archive = context['archive']; partial = copy.deepcopy(state); overrides, deleted = [], []
        for row in archive['records']:
            value = get(partial, row['path'])
            if value is MISSING:
                parent(partial, row['path'])
                deleted.append(row['path'])
            elif raw(value) == raw(row['value']): del parent(partial, row['path'])[row['path'][-1]]
            else: overrides.append(row['path'])
        for row in archive['prefixes']:
            values = get(partial, row['path']); prefix = row['items']
            original = prefix + get(context['wire']['state'], row['path'])
            if not isinstance(values, list) or raw(values[:len(original)]) != raw(original):
                raise ValueError('Archived history is append-only; its retained prefix changed')
            parent(partial, row['path'])[row['path'][-1]] = copy.deepcopy(values[len(prefix):])
        wire = envelope(partial, repo, context['wire']['archive'], context['wire']['activation'], overrides, deleted)
        if raw(reconstruct(wire, archive)) != raw(state):
            raise ValueError('Archive overlays do not preserve the complete logical state')
        # ROTATE is the compaction target, not the next rotation trigger. Active
        # records may stay above that target even after a complete extraction;
        # rotating them on every write would upload the entire archive again.
        size = pressure(wire)
        if size <= LIMIT and not compact:
            warn(size)
            return {'wire': wire, 'archive_bytes': None}
        activation = context['wire']['activation']
    if not identity(expected_sha) or not isinstance(activation, dict) or not activation:
        raise ValueError('Archive activation needs exact owned snapshot evidence')
    validate_activation(activation)
    for tail in ((0,) if compact else (32, 16, 8, 4, 1, 0)):
        if compact:
            live, archive = compact_extract(state, repo, expected_sha, completion)
        else:
            live, archive = extract(state, repo, expected_sha, tail, completion)
        data = raw(archive)
        if len(data) > MAX_ARCHIVE: raise ValueError('Complete state archive exceeds the 48 MiB Git blob bound')
        wire = envelope(live, repo, pointer(data, archive), activation)
        size = pressure(wire)
        if compact and raw(reconstruct(wire, archive)) != raw(state):
            raise ValueError('Repacked archive differs from complete original logical state')
        if size <= ROTATE: break
    warn(size)
    if size > LIMIT:
        raise ValueError('Non-archivable active state exceeds 1 MiB; no records were discarded')
    return {'wire': wire, 'archive_bytes': data}


def write(request, repo, state, expected_sha, context=None, activation=None,
          message='Update tracker execution state [skip ci]', completion=None, legacy_indent=None,
          accepted=None, audit=None, root=None, compact=False):
    """``repo`` is stamped; ``root`` (default ``repo``) is the live name requests use."""
    if expected_sha is not None and context is None:
        raise ValueError('Writing existing state requires its actual snapshot codec context')
    if context and 'segment_snapshot' in context:
        if activation is not None or compact or (root and root != repo):
            raise ValueError('Resolve the archive transition or repository rename first')
        moved = context['wire']['repository'] != repo
        if moved:
            previous = context['wire']['repository']
            declared = names(repo, accepted)
            expected_id = (audit or {}).get('repository_id')
            _check(previous in declared[1:] and context['segment_snapshot']._names == declared
                   and type(expected_id) is int and expected_id > 0,
                   'A segmented repository rename requires its declared name and immutable identity')
            state = restamp(state, repo, declared, context, audit)

            def verify_move():
                live = request('repos/' + repo)
                _check(isinstance(live, dict) and live.get('full_name') == repo
                       and type(live.get('id')) is int and live['id'] == expected_id,
                       'Unverified repository identity after transfer')

            verify_move()
        data, files = next_segments(state, repo, expected_sha, context, completion, moved=moved)
        return publish_segments(request, repo, expected_sha, data, files, message,
                                retained=retained_paths(context), recheck=verify_move if moved else None)
    selected = plan(state, repo, expected_sha, context, activation, completion, accepted, audit, compact)
    # Preserve incumbent writer bytes and record key order until explicit
    # activation. Canonical sorting belongs to archive envelopes and hashes.
    data = (raw(selected['wire']) if selected['wire'].get('schema_version') == WIRE else
            json.dumps(selected['wire'], indent=legacy_indent, allow_nan=False,
                       **({'separators': (',', ':')} if legacy_indent is None else {})).encode())
    root = 'repos/' + (root or repo)
    if selected['archive_bytes'] is None:
        payload = {'message': message, 'branch': 'tracker-state', 'content': base64.b64encode(data).decode()}
        if expected_sha is not None: payload['sha'] = expected_sha
        return request(root + '/contents/.tracker-state.json', 'PUT', payload)
    # The live blob and archive enter authority together, on the exact fresh
    # branch tree. Non-forced advancement preserves concurrent neighboring files.
    blobs = []
    for attempt in range(3):
        ref = request(root + '/git/ref/heads/tracker-state')['object']
        if ref.get('type') != 'commit' or not identity(ref.get('sha')): raise ValueError('Invalid native state branch head')
        head = ref['sha']
        row = request(root + '/contents/.tracker-state.json?ref=' + head)
        if row.get('sha') != expected_sha: raise ArchiveConflict('Tracker state changed before archive transaction')
        tree = request(root + '/git/commits/' + head)['tree']['sha']
        if not identity(tree): raise ValueError('Invalid original state branch tree')
        # Reject a known stale snapshot before any uploads. A later race still
        # fails the non-forced ref update; neighboring-file retries reuse blobs.
        if not blobs:
            for content in (selected['archive_bytes'], data):
                result = request(root + '/git/blobs', 'POST', {'encoding': 'base64', 'content': base64.b64encode(content).decode()})
                if result.get('sha') != git_sha(content): raise ValueError('Git did not retain the exact archive/live blob')
                blobs.append(result['sha'])
        created = request(root + '/git/trees', 'POST', {'base_tree': tree, 'tree': [
            {'path': selected['wire']['archive']['path'], 'mode': '100644', 'type': 'blob', 'sha': blobs[0]},
            {'path': '.tracker-state.json', 'mode': '100644', 'type': 'blob', 'sha': blobs[1]}]})
        if not identity(created.get('sha')): raise ValueError('Invalid archive transaction tree')
        commit = request(root + '/git/commits', 'POST', {'message': message, 'tree': created['sha'], 'parents': [head]})
        if not identity(commit.get('sha')): raise ValueError('Invalid archive transaction commit')
        try:
            request(root + '/git/refs/heads/tracker-state', 'PATCH', {'sha': commit['sha'], 'force': False})
        except Exception as error:
            if getattr(error, 'status', None) not in (409, 422):
                raise  # An uncertain ref write may have committed; never replay it.
            if attempt == 2:
                raise ArchiveConflict('Tracker branch kept advancing; reload before retrying') from error
            # Only rebuild the physical transaction. The next exact state-blob
            # check must still match; semantic operations are never replayed.
            continue
        return {'content': {'sha': blobs[1]}, 'commit': {'sha': commit['sha']}}


# Segmented storage. Keep one self-contained Python 3.9 helper for both layouts.
PACK_THRESHOLD = 384 * 1024
MAX_ACTIVE = 4 * 1024 * 1024
BLOCK = 256 * 1024
BUCKETS = 64
MAX_BLOCKS = 4096
MAX_BYTES = 256 * 1024 * 1024
HISTORY = {'/'.join(path): path for path in LISTS}
JOURNALS = LISTS + (('release_history',), ('timing_history',), ('module_history',))
# Public lists iterate these maps. Sorted JSON and index bucket order both
# discard the order that determines the user-visible batch numbers.
ORDERED = (('execution', 'batches'), ('execution', 'tasks'), ('execution', 'claims'),
           ('execution', 'source_reviews'), ('execution', 'captures', 'operations'))


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _orders(state):
    orders = {}
    for path in ORDERED:
        rows = get(state, path)
        if rows is not MISSING:
            _check(isinstance(rows, dict), 'Expected ordered records')
            orders['/'.join(path)] = list(rows)
    return orders


def _digest(state):
    return sha(raw({'state': state, 'orders': _orders(state)}))


def _validate_text(value, depth=0):
    # JSON permits escaped, unpaired UTF-16 surrogates that cannot be emitted
    # as UTF-8. Reject them in keys and values, including nested lists.
    _check(depth <= 128, 'Segment JSON nesting exceeds the limit')
    if isinstance(value, str):
        value.encode('utf-8')
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode('utf-8')
            _validate_text(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_text(item, depth + 1)


def _load(data):
    try:
        value = loads(data)
        _validate_text(value)
        return value
    except (RecursionError, UnicodeError) as error:
        raise ValueError('Invalid segment JSON nesting or Unicode') from error


def _canonical(data):
    value = _load(data)
    _check(raw(value) == data, 'Expected canonical segment JSON')
    return value


def _state(data, snapshot_sha):
    _check(isinstance(data, bytes) and len(data) <= LIMIT
           and git_sha(data) == snapshot_sha, 'Invalid state length or snapshot SHA')
    wire = _load(data)
    _check(isinstance(wire, dict) and type(wire.get('schema_version')) is int
           and wire['schema_version'] == WIRE, 'Expected an activated archive')
    return wire


def _encode(wire, plain):
    """Only pack the live payload. Keep identity and the directory inspectable."""
    if len(plain) <= PACK_THRESHOLD:
        return plain
    payload = raw(wire['state'])
    _check(len(payload) <= MAX_ACTIVE, 'Decoded state length exceeds the limit')
    candidate = wire.copy()
    del candidate['state']
    candidate['packed_state'] = dict(encoding='zlib+base64', size=len(payload),
                                     sha256=sha(payload),
                                     content=base64.b64encode(zlib.compress(payload, 6)).decode('ascii'))
    packed = raw(candidate)
    if len(packed) * 10 <= len(plain) * 9 or len(plain) > LIMIT >= len(packed):
        return packed
    return plain


def _unpack(entry):
    _check(isinstance(entry, dict) and set(entry) == {'encoding', 'size', 'sha256', 'content'}
           and entry['encoding'] == 'zlib+base64' and identity(entry['sha256'], 64)
           and type(entry['size']) is int and 0 < entry['size'] <= MAX_ACTIVE
           and isinstance(entry['content'], str) and 0 < len(entry['content']) <= LIMIT,
           'Invalid packed state descriptor')
    try:
        packed = base64.b64decode(entry['content'], validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError('Invalid packed state base64') from error
    _check(base64.b64encode(packed).decode('ascii') == entry['content'], 'Noncanonical packed state base64')
    decoder = zlib.decompressobj()
    try:
        # A single bounded call. flush() could expand an untrusted tail.
        payload = decoder.decompress(packed, entry['size'] + 1)
    except zlib.error as error:
        raise ValueError('Invalid packed state stream') from error
    _check(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
           and len(payload) == entry['size'] and sha(payload) == entry['sha256'],
           'Packed state length, boundary or checksum differs')
    return _canonical(payload)


def _bucket(path):
    return str(int(sha(raw(path))[:2], 16) % BUCKETS)


def _file(pointer):
    return '.tracker-archive/segments-v1/' + pointer['sha256']


def _pointer(data):
    return dict(size=len(data), sha256=sha(data), git_sha=git_sha(data))


def _parts(data, files):
    pointers = []
    for offset in range(0, len(data), BLOCK):
        block = data[offset:offset + BLOCK]
        pointer = _pointer(block)
        files[_file(pointer)] = block
        pointers.append(pointer)
    return pointers


def _validate(pointer, maximum=BLOCK):
    _check(isinstance(pointer, dict) and set(pointer) == {'size', 'sha256', 'git_sha'}
           and type(pointer['size']) is int and 0 < pointer['size'] <= maximum
           and identity(pointer['sha256'], 64) and identity(pointer['git_sha']),
           'Invalid segment pointer')


def _length(parts):
    _check(isinstance(parts, list) and 0 < len(parts) <= MAX_ARCHIVE // BLOCK,
           'Invalid segment span')
    for pointer in parts:
        _validate(pointer)
    _check(all(p['size'] == BLOCK for p in parts[:-1]), 'Short interior segment')
    return sum(p['size'] for p in parts)


def _record(path):
    return isinstance(path, list) and all(isinstance(part, str) for part in path) and record_path(path)


# Physical packs carry independently compressed 256 KiB logical segments.
# The state blob authenticates a compact directory. Logical pointers still
# carry their own complete digests. No uncompressed shadow files are stored.
PACK_LIMIT = 4 * BLOCK
PACK_MAGIC = b'Tracker-pack\x00\x01'


class _Packs:
    def __init__(self, directory, fetch):
        _check(isinstance(directory, dict) and set(directory) == {'version', 'files'}
               and type(directory['version']) is int and directory['version'] == 1
               and isinstance(directory['files'], list) and len(directory['files']) <= MAX_BLOCKS,
               'Invalid pack directory')
        self.entries = directory['files']
        self._fetch = fetch
        self.members = {}
        self.loaded = {}
        ids = set()
        compressed = expanded = 0
        for row in self.entries:
            _check(isinstance(row, dict) and set(row) == {'blob', 'members'}
                   and isinstance(row['members'], list) and row['members'], 'Empty or malformed pack')
            pointer = row['blob']
            _validate(pointer, PACK_LIMIT)
            _check(pointer['git_sha'] not in ids, 'Duplicate pack identity')
            ids.add(pointer['git_sha'])
            compressed += pointer['size']
            offset = len(PACK_MAGIC)
            for spec in row['members']:
                _check(isinstance(spec, list) and len(spec) == 3, 'Invalid pack member')
                key, size, length = spec
                _check(identity(key) and key not in self.members and len(self.members) < MAX_BLOCKS
                       and type(size) is int and 0 < size <= BLOCK
                       and type(length) is int and 0 < length <= PACK_LIMIT, 'Invalid pack bounds or alias')
                self.members[key] = (pointer, offset, size, length)
                offset += length
                expanded += size
            _check(offset == pointer['size'] and compressed <= MAX_BYTES and expanded <= MAX_BYTES,
                   'Pack directory size or read budget differs')

    def read(self, pointer):
        key = pointer['git_sha']
        _check(key in self.members, 'Unindexed immutable block')
        blob, start, size, length = self.members[key]
        _check(size == pointer['size'], 'Wrong pack member size')
        oid = blob['git_sha']
        if oid not in self.loaded:
            data = self._fetch(oid)
            _check(isinstance(data, bytes) and len(data) == blob['size']
                   and data.startswith(PACK_MAGIC) and _pointer(data) == blob,
                   'Invalid immutable pack identity')
            self.loaded[oid] = (blob, data)
        decoder = zlib.decompressobj()
        try:
            data = decoder.decompress(self.loaded[oid][1][start:start + length], size + 1)
        except zlib.error as error:
            raise ValueError('Invalid pack stream') from error
        _check(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
               and len(data) == size, 'Truncated or oversized pack stream')
        # Snapshot._read also requires the exact logical SHA-256 and Git blob ID.
        return data


def _pack_snapshot(data, repo, verified, previous, accepted):
    """Keep large packs immutable and limit fan-out from tiny appends."""
    logical = verified._blocks
    old = previous._packs if previous else None
    rows = [] if old is None else [
        row for row in old.entries if any(item[0] in logical for item in row['members'])]
    files = {}
    payload = bytearray(PACK_MAGIC)
    members = []

    def flush():
        if members:
            content = bytes(payload)
            blob = _pointer(content)
            files[_file(blob)] = content
            rows.append(dict(blob=blob, members=list(members)))
            payload[:] = PACK_MAGIC
            members.clear()

    pending = {k: v for k, v in logical.items() if not old or k not in old.members}

    # Fold at most four small, similarly sized tails into a new immutable
    # object. Copy only verified live streams, never rewrite historical
    # paths. This caps extra compressed input at 256 KiB per append.
    if pending and old:
        low = 0
        for high in (1024, 4096, 16384, BLOCK // 4):
            tails = [row for row in rows if low < row['blob']['size'] <= high][:4]
            if len(tails) == 4:
                for row in tails:
                    rows.remove(row)
                    source = old.loaded[row['blob']['git_sha']][1]
                    for spec in row['members']:
                        key, _, length = spec
                        if key in logical:
                            offset = old.members[key][1]
                            members.append(spec)
                            payload.extend(source[offset:offset + length])
                break
            low = high

    def group(keys, target):
        for key in keys:
            if key not in pending:
                continue
            _, content = pending.pop(key)
            compressed = zlib.compress(content, 6)
            if len(payload) + len(compressed) > target:
                flush()
            members.append([key, len(content), len(compressed)])
            payload.extend(compressed)
        flush()

    # The verified directory already identifies the task pages and the
    # newest journal chunks. Keep those reads small on large imports.
    # Ordinary small appends stay together regardless of record type.
    if sum(len(row[1]) for row in pending.values()) > PACK_LIMIT:
        group((item['page']['git_sha'] for item in verified._wire['records'].values()), BLOCK // 2)
        group((part['git_sha'] for head in verified._wire['history'].values()
               for part in head['parts']), BLOCK)
        group((part['git_sha'] for page in verified._pages.values() for path, row in page.items()
               if path[:2] == ('execution', 'tasks') for part in row['parts']), 5 * BLOCK // 4)
    group(list(pending), PACK_LIMIT)
    wire = _canonical(data)
    wire['packs'] = dict(version=1, files=rows)
    encoded = raw(wire)
    fresh = {git_sha(content): content for content in files.values()}

    def fetch(key):
        if key in fresh:
            return fresh[key]
        if old and key in old.loaded:
            return old.loaded[key][1]
        raise ValueError('Missing retained pack')

    # The logical snapshot has just passed restore(). Verify the physical
    # representation byte-for-byte through the same reader used at runtime.
    check = Snapshot(encoded, repo, git_sha(encoded), fetch, accepted=accepted)
    for pointer, content in logical.values():
        _check(check._read(pointer) == content, 'Pack changed a verified segment')
    _check(len(check._packs.loaded) == len(rows), 'Plan introduced an unreachable pack')
    return encoded, files


class Snapshot:
    """Read immutable bytes by Git blob id from one verified project snapshot."""

    def __init__(self, data, repo, snapshot_sha, read_blob, *, accepted=None):
        repository(repo)
        self._names = names(repo, accepted)
        for name in self._names:
            repository(name)
        wire = _state(data, snapshot_sha)
        _check(raw(wire) == data, 'Expected canonical segmented state JSON')
        self._packs = _Packs(wire['packs'], read_blob) if 'packs' in wire else None
        expected = {'schema_version', 'segments', 'repository', 'activation',
                    'records', 'history', 'orders', 'logical_sha256'}
        if self._packs:
            expected.add('packs')
        payload = 'packed_state' if 'packed_state' in wire else 'state'
        _check(set(wire) == expected | {payload}
               and type(wire['segments']) is int and wire['segments'] == 1
               and wire['repository'] in self._names and identity(wire['logical_sha256'], 64)
               and isinstance(wire['records'], dict) and set(wire['records']) <= set(map(str, range(BUCKETS)))
               and isinstance(wire['history'], dict) and set(wire['history']) <= HISTORY.keys(),
               'Invalid segmented archive envelope')
        validate_activation(wire['activation'])
        if payload == 'packed_state':
            wire['state'] = _unpack(wire.pop(payload))
        _check(isinstance(wire['state'], dict) and type(wire['state'].get('schema_version')) is int
               and wire['state']['schema_version'] in range(1, WIRE), 'Invalid live state')
        orders = wire['orders']
        _check(isinstance(orders, dict) and orders.keys() == _orders(wire['state']).keys(),
               'Missing or extra record order')
        for keys in orders.values():
            _check(isinstance(keys, list) and all(isinstance(key, str) for key in keys)
                   and len(keys) == len(set(keys)), 'Invalid record order')
        for entry in wire['records'].values():
            _check(isinstance(entry, dict) and set(entry) == {'source_state_sha', 'page'}
                   and identity(entry['source_state_sha']), 'Invalid segment index reference')
            _validate(entry['page'])
        for head in wire['history'].values():
            self._validate_head(head)
        self._wire = wire
        self._sha = snapshot_sha
        self._read_blob = read_blob
        self._blocks = {}
        self._bytes = 0
        self._pages = {}

    @staticmethod
    def _validate_head(head):
        _check(isinstance(head, dict) and set(head) == {'count', 'parts', 'source_state_sha'}
               and identity(head['source_state_sha']) and type(head['count']) is int
               and head['count'] > 0, 'Invalid history head')
        _length(head['parts'])

    def _read(self, pointer):
        key = pointer['git_sha']
        if key not in self._blocks:
            _check(len(self._blocks) < MAX_BLOCKS and self._bytes + pointer['size'] <= MAX_BYTES,
                   'Segmented archive exceeds the snapshot read budget')
            try:
                data = self._packs.read(pointer) if self._packs else self._read_blob(key)
            except KeyError as error:
                raise ValueError('Missing immutable segment') from error
            _check(isinstance(data, bytes) and len(data) == pointer['size']
                   and _pointer(data) == pointer, 'Segment content identity differs')
            self._blocks[key] = (pointer, data)
            self._bytes += len(data)
        expected, data = self._blocks[key]
        _check(expected == pointer, 'Conflicting immutable segment identity')
        return data

    def _page(self, bucket):
        if bucket not in self._wire['records']:
            return {}
        if bucket not in self._pages:
            selected = self._wire['records'][bucket]
            page = _canonical(self._read(selected['page']))
            _check(isinstance(page, dict) and set(page) == {'repository', 'source_state_sha', 'bucket', 'entries'}
                   and page['repository'] in self._names and page['source_state_sha'] == selected['source_state_sha']
                   and page['bucket'] == bucket and isinstance(page['entries'], list) and page['entries'],
                   'Invalid segment index page')
            entries = {}
            for entry in page['entries']:
                _check(isinstance(entry, dict) and set(entry) == {'path', 'offset', 'length', 'parts', 'source_state_sha'}
                       and identity(entry['source_state_sha']) and _record(entry['path']) and _bucket(entry['path']) == bucket
                       and tuple(entry['path']) not in entries, 'Invalid or duplicate segment path')
                offset, size = entry['offset'], entry['length']
                total = _length(entry['parts'])
                _check(type(offset) is int and 0 <= offset < entry['parts'][0]['size']
                       and type(size) is int and size > 0
                       and total - entry['parts'][-1]['size'] < offset + size <= total,
                       'Invalid archived record bounds')
                path = tuple(entry['path'])
                _check(path[-1] not in parent(self._wire['state'], path),
                       'Unmarked archive/live record collision')
                entries[path] = entry
            self._pages[bucket] = entries
        return self._pages[bucket]

    def is_live(self, path):
        """Inspect physical placement only. False cannot prove absence."""
        _check(_record(path), 'Expected an exact archive record path')
        value = get(self._wire['state'], path)
        _check(value is MISSING or isinstance(value, dict), 'Invalid live record')
        return value is not MISSING

    def lookup(self, path):
        """Inspect either storage tier, checking the relevant index for collisions."""
        return self.record(path)

    def record(self, path):
        """Inspect one complete atomic record. A miss is an error, never an empty state."""
        _check(_record(path), 'Expected an exact archive record path')
        entry = self._page(_bucket(path)).get(tuple(path))
        if entry is None:
            value = get(self._wire['state'], path)
            _check(isinstance(value, dict), 'Missing or invalid live record')
            return copy.deepcopy(value)
        data = b''.join(self._read(p) for p in entry['parts'])
        start = entry['offset']
        row = _canonical(data[start:start + entry['length']])
        _check(isinstance(row, dict) and set(row) == {'path', 'value', 'repository', 'source_state_sha'}
               and row['repository'] in self._names and row['source_state_sha'] == entry['source_state_sha']
               and row['path'] == path and isinstance(row['value'], dict), 'Archived record path or identity differs')
        return row['value']

    def history(self, path, *, start=0):
        """Inspect this list from an absolute offset. Walk only intersecting pages."""
        _check(isinstance(path, list) and tuple(path) in LISTS and type(start) is int and start >= 0,
               'Expected an exact history path and non-negative offset')
        tail = get(self._wire['state'], path)
        _check(isinstance(tail, list), 'Archived history requires its explicit live tail')
        head = self._wire['history'].get('/'.join(path))
        count = head['count'] if head else 0
        _check(start <= count + len(tail), 'History offset out of range')
        chunks = [copy.deepcopy(tail[max(0, start - count):])]
        traversed = 0
        while count > start:
            traversed += _length(head['parts'])
            _check(traversed <= MAX_BYTES, 'History exceeds the snapshot read budget')
            page = _canonical(b''.join(self._read(p) for p in head['parts']))
            _check(isinstance(page, dict) and set(page) == {'repository', 'source_state_sha', 'path',
                                                           'start', 'items', 'previous'}
                   and page['repository'] in self._names and page['source_state_sha'] == head['source_state_sha']
                   and page['path'] == path and type(page['start']) is int and page['start'] >= 0
                   and isinstance(page['items'], list) and page['items']
                   and page['start'] + len(page['items']) == count, 'Invalid or non-contiguous history page')
            count = page['start']
            head = page['previous']
            if count:
                self._validate_head(head)
                _check(head['count'] == count, 'History link breaks retained order')
            else:
                _check(head is None, 'History has an unexpected predecessor')
            chunks.append(page['items'][max(0, start - count):])
        return [item for chunk in reversed(chunks) for item in chunk]

    def restore(self):
        result = copy.deepcopy(self._wire['state'])
        total = 0
        for bucket in self._wire['records']:
            for path, entry in self._page(bucket).items():
                total += entry['length']
                _check(total <= MAX_BYTES, 'Records exceed the snapshot read budget')
                parent(result, path)[path[-1]] = self.record(list(path))
        for key in self._wire['history']:
            path = HISTORY[key]
            parent(result, path)[path[-1]] = self.history(list(path))
        for name, keys in self._wire['orders'].items():
            path = name.split('/')
            rows = get(result, path)
            _check(rows.keys() == set(keys), 'Record order differs from restored keys')
            parent(result, path)[path[-1]] = {key: rows[key] for key in keys}
        if self._packs:
            _check(len(self._packs.loaded) == len(self._packs.entries), 'Unreachable immutable pack')
        _check(_digest(result) == self._wire['logical_sha256'],
               'Complete logical state differs from the snapshot')
        return result

    def plan(self, state, expected_sha, *, completion=None):
        """Plan against a fully restored snapshot. No compare-and-swap or writes."""
        return self._plan_write(state, expected_sha, completion, False)

    def _plan_write(self, state, expected_sha, completion, moved):
        _check(expected_sha == self._sha, 'Plan belongs to a different state snapshot')
        repo = self._names[0]
        _check((self._wire['repository'] == repo or moved and self._wire['repository'] in self._names[1:])
               and not stale_names(state, repo),
               'Reconcile repository rename separately')
        before = self.restore()
        retained = self._wire['orders'].get('execution/batches', [])
        _check(_orders(state).get('execution/batches', [])[:len(retained)] == retained,
               'Retained batch order is append-only')
        for path in JOURNALS:
            original = get(before, path)
            if original is MISSING:
                continue
            values = get(state, path)
            _check(isinstance(original, list) and isinstance(values, list)
                   and raw(values[:len(original)]) == raw(original),
                   'Retained history is append-only')
        return _plan(state, repo, expected_sha, self._wire['activation'], completion, self, before)


def convert(data, repo, snapshot_sha, request, *, accepted=None, root=None, completion=None, packed=False):
    """Preview one conversion of a verified incumbent outer9, including overlays."""
    wire = _state(data, snapshot_sha)
    state, _ = hydrate(wire, repo, snapshot_sha, request, accepted, root)
    _check(wire['repository'] == repo and not stale_names(state, repo),
           'Reconcile repository rename separately')
    _check(type(packed) is bool, 'Invalid pack selection')
    return _plan(state, repo, snapshot_sha, wire['activation'], completion, packed=packed)


def _history_groups(items):
    # Target one block including the previous pointer. Oversized individual
    # events stay atomic but can span several physical blocks.
    group = []
    size = 0
    for item in items:
        length = len(raw(item)) + 1
        if group and size + length > BLOCK - 1024:
            yield group
            group = []
            size = 0
        group.append(item)
        size += length
    if group:
        yield group


def _flush(path, tail, head, repo, source, files):
    start = head['count'] if head else 0
    for group in _history_groups(tail):
        page = dict(repository=repo, source_state_sha=source, path=path, start=start,
                    previous=head, items=group)
        start += len(group)
        head = dict(count=start, source_state_sha=source, parts=_parts(raw(page), files))
    return head


def _plan(state, repo, source, activation, completion, previous=None, before=None, *, packed=False):
    live, cold = extract(state, repo, source, tail=0, completion=completion)
    files = {}
    pages = {}
    # Pack only new or changed records. Unchanged locations survive inserts,
    # deletions and re-openings, even when a neighbour shares the same block.
    record_bytes = bytearray()
    added = []
    for row in sorted(cold['records'], key=lambda r: r['path']):
        path = row['path']
        bucket = _bucket(path)
        rows = pages.setdefault(bucket, [])
        old = previous._page(bucket).get(tuple(path)) if previous else None
        if old and raw(get(before, path)) == raw(row['value']):
            rows.append(old)
        else:
            data = raw(dict(row, repository=repo, source_state_sha=source))
            entry = dict(path=path, source_state_sha=source, length=len(data), offset=len(record_bytes) % BLOCK)
            added.append((entry, len(record_bytes) // BLOCK))
            rows.append(entry)
            record_bytes.extend(data)
    parts = _parts(bytes(record_bytes), files)
    for entry, first in added:
        count = (entry['offset'] + entry['length'] + BLOCK - 1) // BLOCK
        entry['parts'] = parts[first:first + count]

    records = {}
    for bucket, rows in pages.items():
        if previous and rows == list(previous._page(bucket).values()):
            records[bucket] = previous._wire['records'][bucket]
            continue
        data = raw(dict(repository=repo, source_state_sha=source, bucket=bucket, entries=rows))
        _check(len(data) <= BLOCK, 'Segment index page exceeds its bound')
        records[bucket] = dict(source_state_sha=source, page=_parts(data, files)[0])

    history = {}
    small = []
    for row in cold['prefixes']:
        path, items = row['path'], row['items']
        key = '/'.join(path)
        head = previous._wire['history'].get(key) if previous else None
        start = head['count'] if head else 0
        # Keep small appends live until there is a page worth flushing.
        tail = items[start:]
        if len(tail) >= 32 or len(raw(tail)) > BLOCK // 4:
            head = _flush(path, tail, head, repo, source, files)
            tail = []
        elif tail:
            small.append((len(raw(tail)), key, path, tail))
        parent(live, path)[path[-1]] = tail
        if head:
            history[key] = head

    wire = dict(schema_version=WIRE, segments=1, repository=repo, activation=activation,
                state=live, records=records, history=history, orders=_orders(state), logical_sha256=_digest(state))
    data = raw(wire)
    # An incumbent archived prefix may be smaller than the batching threshold.
    # If keeping it live would overflow, flush only tails that reduce pressure.
    for _, key, path, tail in sorted(small, reverse=True):
        if len(data) <= LIMIT:
            break
        extra = {}
        old = history.get(key)
        history[key] = _flush(path, tail, old, repo, source, extra)
        parent(live, path)[path[-1]] = []
        candidate = raw(wire)
        if len(candidate) < len(data):
            data = candidate
            files.update(extra)
        else:
            parent(live, path)[path[-1]] = tail
            if old:
                history[key] = old
            else:
                del history[key]
    data = _encode(wire, data)
    warn(len(data))
    if previous:
        # Identical runs in a large record may reproduce an existing block.
        files = {path: content for path, content in files.items()
                 if git_sha(content) not in previous._blocks}
    blobs = {git_sha(content): content for content in files.values()}

    def read_blob(key):
        if key in blobs:
            return blobs[key]
        if previous and key in previous._blocks:
            return previous._blocks[key][1]
        raise ValueError('Unverified segment in new plan')

    accepted = previous._names if previous else None
    verified = Snapshot(data, repo, git_sha(data), read_blob, accepted=accepted)
    restored = verified.restore()
    _check(raw(restored) == raw(state) and _orders(restored) == _orders(state),
           'Plan changed the complete logical state')
    if packed or (previous and previous._packs):
        return _pack_snapshot(data, repo, verified, previous, accepted)
    return data, files


# Unknown fields make earlier outer9 readers fail before fetching a block.
SEGMENT_VERSION = 2
SEGMENT_PATH = '.tracker-archive/segments-v1/'
STATE_PATH = '.tracker-state.json'


def _block_bytes(request, repo, key, maximum=BLOCK):
    """Disposable local cache. Snapshot verifies size and SHA-256 on either path."""
    _check(identity(key), 'Expected an exact Git block ID')
    cached = CACHE / 'segments-v1' / key
    try:
        fd = os.open(cached, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'rb') as stream:
            data = stream.read(maximum + 1)
        if 0 < len(data) <= maximum and git_sha(data) == key:
            return data
    except OSError:
        pass
    row = request('repos/' + repo + '/git/blobs/' + key)
    _check(isinstance(row, dict) and row.get('sha') == key and row.get('encoding') == 'base64'
           and type(row.get('size')) is int and 0 < row['size'] <= maximum
           and isinstance(row.get('content'), str) and len(row['content']) <= maximum * 2,
           'Invalid immutable archive block response')
    data = base64.b64decode(''.join(row['content'].split()), validate=True)
    _check(len(data) == row['size'] and git_sha(data) == key, 'Archive Git block differs')
    temporary = None
    try:
        CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
        cached.parent.mkdir(mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.segment-', dir=cached.parent)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, cached)
    except OSError:
        pass
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    return data


def segment_envelope(data, repo, evidence):
    _check(isinstance(evidence, dict) and set(evidence) == {'claim', 'main', 'approval', 'reader'}
           and identity(evidence['claim'], 32) and identity(evidence['main'])
           and identity(evidence['approval'], 64) and identity(evidence['reader']),
           'Missing owned reader capability')
    inner = _canonical(data)
    _check(isinstance(inner, dict) and inner.get('repository') == repo, 'Segmented repository changed')
    result = raw(dict(schema_version=WIRE, repository=repo, segment_store=SEGMENT_VERSION,
                      snapshot=inner, evidence=evidence))
    _check(len(result) <= LIMIT, 'Segmented state exceeds Git contents limit')
    return result


def open_segments(wire, repo, snapshot_sha, request, accepted=None, root=None):
    _check(isinstance(wire, dict) and type(wire.get('schema_version')) is int
           and wire['schema_version'] == WIRE and type(wire.get('segment_store')) is int
           and wire['segment_store'] == SEGMENT_VERSION and wire.get('repository') in names(repo, accepted)
           and isinstance(wire.get('snapshot'), dict) and identity(snapshot_sha),
           'Invalid segmented state capability or repository')
    data = raw(wire['snapshot'])
    canonical = segment_envelope(data, wire['repository'], wire.get('evidence'))
    _check(canonical == raw(wire) and git_sha(canonical) == snapshot_sha,
           'Segmented state does not match the current Git blob')
    maximum = PACK_LIMIT if 'packs' in wire['snapshot'] else BLOCK
    return Snapshot(data, repo, git_sha(data), lambda key: _block_bytes(request, root or repo, key, maximum),
                    accepted=accepted)


def legacy_recovery(state, repo, source, activation, completion=None):
    """Prove a return to v1 of the current state, including appended history.

    Legacy decoders append cold records in archive order. Keep each ordered
    map live through its last active key, then archive the suffix in order.
    Only the owned idle migration may publish this representation.
    """
    validate_activation(activation)
    for compact, repartition in ((False, False), (True, False), (False, True), (True, True)):
        # A retained pause may refer to an archived task. Its owned rollback
        # requires the full original order even after subsequent v2 writes.
        if repartition and any(row.get('state') == 'paused' for row in
                               state.get('task_pause', {}).get('records', {}).values()):
            break
        if compact:
            live, cold = compact_extract(state, repo, source, completion)
        else:
            live, cold = extract(state, repo, source, 0, completion)
        for path in ORDERED:
            # v1 always places live tasks ahead of the archived map suffix.
            # A newly added active task can otherwise pull every cold task back
            # into the 1 MiB file. Only use this fallback after both exact orders
            # fail. Keep all obligations live and the public Approved list exact.
            if repartition and path == ('execution', 'tasks'):
                continue
            original = get(state, path, {})
            active = get(live, path, {})
            if not active:
                continue
            prefix = {}
            missing = len(active)
            for key, record in original.items():
                prefix[key] = record
                if key in active:
                    missing -= 1
                    if missing == 0:
                        break
            parent(live, path)[path[-1]] = prefix
        cold['records'] = [row for row in cold['records'] if get(live, row['path']) is MISSING]
        if compact:
            # The second extraction pass appends newly eligible records after
            # the regular cold rows. A v1 reader appends in physical order.
            # Restore each ordered map in place without moving other maps.
            records = cold['records']
            for path in ORDERED:
                slots = [i for i, row in enumerate(records) if tuple(row['path'][:-1]) == path]
                if len(slots) > 1:
                    rank = {key: i for i, key in enumerate(get(state, path))}
                    ordered = sorted((records[i] for i in slots), key=lambda row: rank[row['path'][-1]])
                    for i, row in zip(slots, ordered):
                        records[i] = row
        data = raw(cold)
        if len(data) > MAX_ARCHIVE:
            continue
        selected = pointer(data, cold)
        wire = envelope(live, repo, selected, activation)
        # v1 decodes ordinary JSON. Preserve the order of the live maps.
        encoded = json.dumps(wire, separators=(',', ':'), allow_nan=False).encode()
        if len(encoded) > LIMIT:
            continue
        restored = reconstruct(loads(encoded), validate_archive(loads(data), repo, source))
        def ordering(value):
            orders = _orders(value)
            if repartition and 'execution/tasks' in orders:
                tasks = value['execution']['tasks']
                orders['execution/tasks'] = [key for key in tasks
                                             if tasks[key].get('state') not in ('merged', 'archived')]
            return orders

        _check(raw(restored) == raw(state) and ordering(restored) == ordering(state),
               'Recovery changed logical state or public order')
        return encoded, {selected['path']: data}
    raise ValueError('No lossless legacy recovery fits. Preserve the current snapshot and stop')


def next_segments(state, repo, expected_sha, context, completion=None, *, moved=False):
    previous = context['wire']
    _check(identity(expected_sha) and context.get('snapshot_sha') == expected_sha
           and git_sha(raw(previous)) == expected_sha and context['segment_snapshot']._names[0] == repo
           and (previous['repository'] == repo or moved),
           'Segmented write does not match the exact repository and snapshot')
    snapshot = context['segment_snapshot']
    _check(snapshot._sha == git_sha(raw(previous['snapshot'])), 'Wrong segmented codec context')
    data, files = snapshot._plan_write(state, snapshot._sha, completion, moved)
    current = segment_envelope(data, repo, previous['evidence'])
    # Spend local CPU to guarantee reversibility. No recovery blob is uploaded.
    legacy_recovery(state, repo, expected_sha, previous['snapshot']['activation'], completion)
    warn(len(current))
    return current, files


def _directory(request, root, tree):
    if tree is None:
        return {}
    _check(identity(tree), 'Need the exact base tree')
    result = request(root + '/git/trees/' + tree)
    _check(result.get('sha') == tree and result.get('truncated') is False
           and isinstance(result.get('tree'), list), 'Unverified or truncated state directory')
    entries = {}
    for item in result['tree']:
        name = item.get('path')
        _check(isinstance(name, str) and name and '/' not in name and name not in entries
               and identity(item.get('sha')), 'Ambiguous directory entry')
        entries[name] = (item.get('mode'), item.get('type'), item['sha'])
    return entries


def _subtree(entries, name):
    if name not in entries:
        return None
    mode, kind, tree = entries[name]
    _check((mode, kind) == ('040000', 'tree'), 'Archive directory is not a tree')
    return tree


def _branch(request, root):
    result = request(root + '/git/ref/heads/tracker-state')
    target = result.get('object', {})
    _check(result.get('ref') == 'refs/heads/tracker-state' and target.get('type') == 'commit'
           and identity(target.get('sha')), 'Expected the exact tracker-state branch')
    return target['sha']


def retained_paths(context):
    """Bind every fully restored source object to its path in the commit we extend."""
    if 'segment_snapshot' in context:
        snapshot = context['segment_snapshot']
        objects = snapshot._packs.loaded if snapshot._packs else snapshot._blocks
        return {_file(pointer): key for key, (pointer, _) in objects.items()}
    pointer = context['wire']['archive']
    return {pointer['path']: pointer['git_sha']}


def publish_segments(request, repo, expected_sha, data, files, message, *, retained, recheck=None):
    """Create objects off-branch. Only a single non-forced ref update grants authority."""
    repository(repo)
    root = 'repos/' + repo
    head = _branch(request, root)
    original = request(root + '/git/commits/' + head)
    tree = original.get('tree', {}).get('sha')
    _check(original.get('sha') == head and identity(tree) and identity(expected_sha)
           and len(data) <= LIMIT, 'Invalid base for an archive transaction')
    top = _directory(request, root, tree)
    _check(top.get(STATE_PATH) == ('100644', 'blob', expected_sha), 'Archive state changed before upload')
    archived = _directory(request, root, _subtree(top, '.tracker-archive'))
    segmented = (_directory(request, root, _subtree(archived, 'segments-v1'))
                 if any(name.startswith(SEGMENT_PATH) for name in files.keys() | retained.keys()) else {})
    for path, key in retained.items():
        directory = segmented if path.startswith(SEGMENT_PATH) else archived
        _check(directory.get(path.split('/')[-1]) == ('100644', 'blob', key),
               'Missing or changed retained archive object in the current tree')
    additions = {}
    for path, content in files.items():
        digest = sha(content)
        limit = PACK_LIMIT if content.startswith(PACK_MAGIC) else BLOCK
        _check((path == SEGMENT_PATH + digest and 0 < len(content) <= limit)
               or (path == '.tracker-archive/' + digest + '.json' and 0 < len(content) <= MAX_ARCHIVE),
               'Invalid immutable archive file')
        current = (segmented if path.startswith(SEGMENT_PATH) else archived).get(path.split('/')[-1])
        if current is None:
            additions[path] = content
        else:
            _check(current == ('100644', 'blob', git_sha(content)), 'Refuse to overwrite archive history')
    additions[STATE_PATH] = data
    paths = []
    for path, content in additions.items():
        blob = request(root + '/git/blobs', 'POST', {'encoding': 'base64',
                                                    'content': base64.b64encode(content).decode()})
        _check(blob.get('sha') == git_sha(content), 'Uploaded archive object differs')
        paths.append(dict(path=path, mode='100644', type='blob', sha=blob['sha']))
    new_tree = request(root + '/git/trees', 'POST', dict(base_tree=tree, tree=paths)).get('sha')
    _check(identity(new_tree), 'Missing archive transaction tree')
    # Verify the complete changed directory chain. Every sibling, mode and
    # unrelated subtree ID must survive. Unchanged children need no traversal.
    actual = _directory(request, root, new_tree)
    expected = dict(top)
    expected[STATE_PATH] = ('100644', 'blob', git_sha(data))
    if len(additions) > 1:
        actual_archive = _directory(request, root, _subtree(actual, '.tracker-archive'))
        expected_archive = dict(archived)
        if any(path.startswith(SEGMENT_PATH) for path in additions):
            actual_blocks = _directory(request, root, _subtree(actual_archive, 'segments-v1'))
            expected_blocks = dict(segmented)
            for path, content in additions.items():
                if path.startswith(SEGMENT_PATH):
                    expected_blocks[path.split('/')[-1]] = ('100644', 'blob', git_sha(content))
            _check(actual_blocks == expected_blocks, 'Archive block tree changed unexpectedly')
            expected_archive['segments-v1'] = actual_archive['segments-v1']
        for path, content in additions.items():
            if path.startswith('.tracker-archive/') and not path.startswith(SEGMENT_PATH):
                expected_archive[path.split('/')[-1]] = ('100644', 'blob', git_sha(content))
        _check(actual_archive == expected_archive, 'Archive directory changed unexpectedly')
        expected['.tracker-archive'] = actual['.tracker-archive']
    _check(actual == expected, 'State transaction omitted a file or changed a neighbor')
    commit = request(root + '/git/commits', 'POST', dict(message=message, tree=new_tree, parents=[head]))
    _check(identity(commit.get('sha')) and commit.get('tree', {}).get('sha') == new_tree
           and [p.get('sha') for p in commit.get('parents', [])] == [head],
           'Unexpected archive commit ancestry')
    stored = request(root + '/git/commits/' + commit['sha'])
    _check(stored.get('sha') == commit['sha'] and stored.get('tree', {}).get('sha') == new_tree
           and [p.get('sha') for p in stored.get('parents', [])] == [head], 'Archive commit readback differs')
    if recheck is not None:
        recheck()
    _check(_branch(request, root) == head, 'State branch advanced before archive publication')
    try:
        result = request(root + '/git/refs/heads/tracker-state', 'PATCH',
                         {'sha': commit['sha'], 'force': False})
    except Exception as error:
        # Never turn a timeout, ambiguous 409 or 422 into a command replay.
        raise ValueError('Archive publication unconfirmed. Inspect the branch before proceeding') from error
    _check(result.get('ref') == 'refs/heads/tracker-state'
           and result.get('object', {}).get('type') == 'commit'
           and result['object'].get('sha') == commit['sha'],
           'Archive publication unconfirmed. Inspect the branch before proceeding')
    try:
        active = request(root + '/contents/' + STATE_PATH + '?ref=' + commit['sha'])
        _check(active.get('sha') == git_sha(data) and active.get('type') == 'file'
               and active.get('encoding') == 'base64' and active.get('size') == len(data)
               and base64.b64decode(''.join(active['content'].split()), validate=True) == data
               and _branch(request, root) == commit['sha'], 'Archive readback mismatch')
    except Exception as error:
        raise ValueError('Archive publication unconfirmed. Inspect the branch before proceeding') from error
    return {'content': {'sha': git_sha(data)}, 'commit': {'sha': commit['sha']}}
