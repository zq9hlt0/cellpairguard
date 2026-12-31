"""Plan identity, explicit two-way reconciliation, and one-way CSV derivation."""
from collections import Counter
import csv
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Dict, Iterator, List, Optional, Tuple

from .formats import InputError, Table, naming


Cell = Tuple[Tuple[str, ...], str]
_READY = {'AGREED_KEEP', 'AGREED_SET'}
_REVIEWER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z')


def _object(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise InputError('object has missing or unexpected fields; expected exactly: ' + ', '.join(fields))


def _items(value, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise InputError('expected a list' + (' containing at least one item' if nonempty else ''))
    return value


def _text(value, *, nonempty=False):
    if not isinstance(value, str) or '\x00' in value or (nonempty and not value.strip()):
        raise InputError('expected UTF-8 text without NUL' + (' or blank contents' if nonempty else ''))
    try:
        value.encode('utf-8')
    except UnicodeError as error:
        raise InputError('text contains a non-UTF-8 code point') from error
    return value


def _version(value):
    if type(value) is not int or value != 1:
        raise InputError('unsupported schema version')


def key_columns(value) -> List[str]:
    names = [_text(name, nonempty=True) for name in _items(value, nonempty=True)]
    if len(set(names)) != len(names):
        raise InputError('key columns must be unique')
    return names


def _cell(row, keys) -> Cell:
    parts = tuple(_text(part) for part in _items(row['key'], nonempty=True))
    if len(parts) != len(keys) or any(not part for part in parts):
        raise InputError('target key must have one nonempty text component per key column')
    field = _text(row['field'], nonempty=True)
    if field in keys:
        raise InputError('key columns cannot be review targets')
    return parts, field


def _id(plan_fields) -> str:
    encoded = json.dumps(plan_fields, sort_keys=True, ensure_ascii=True,
                         separators=(',', ':'), allow_nan=False).encode('ascii')
    return 'cellpairguard-v1:' + sha256(encoded).hexdigest()


def freeze(table: Table, keys: List[str], scope) -> dict:
    keys = key_columns(keys)
    cells = {}
    for number, row in enumerate(_items(scope, nonempty=True), 1):
        with naming(f'scope entry {number}'):
            _object(row, ('key', 'field'))
            cell = _cell(row, keys)
            if cell in cells:
                raise InputError('scope repeats a cell')
            who, field = cell
            if who not in table.by_key or field not in table.by_field:
                raise InputError('scope refers to a missing CSV row or field')
            cells[cell] = table.rows[table.by_key[who]][table.by_field[field]]
    body = {'schema_version': 1, 'key_columns': keys, 'cells': [
        {'key': list(who), 'field': field, 'before': cells[(who, field)]}
        for who, field in sorted(cells)
    ]}
    return dict(body, plan_id=_id(body))


def validate_plan(plan):
    fields = ('schema_version', 'key_columns', 'cells')
    _object(plan, (*fields, 'plan_id'))
    _version(plan['schema_version'])
    keys = key_columns(plan['key_columns'])
    cells = {}
    for row in _items(plan['cells'], nonempty=True):
        _object(row, ('key', 'field', 'before'))
        cell = _cell(row, keys)
        if cell in cells:
            raise InputError('plan repeats a cell')
        cells[cell] = _text(row['before'])
    if _text(plan['plan_id']) != _id({key: plan[key] for key in fields}):
        raise InputError('plan ID does not match the supplied plan contents')
    return keys, cells


@dataclass(frozen=True)
class Vote:
    verdict: str
    value: Optional[str] = None


def _reviewer(value) -> str:
    label = _text(value, nonempty=True)
    if not _REVIEWER.fullmatch(label):
        raise InputError('reviewer label must start with a letter or digit, followed by up to 63 letters, digits, dots, underscores, or hyphens')
    return label


def start_packet(plan, reviewer) -> dict:
    validate_plan(plan)
    return {'schema_version': 1, 'plan_id': plan['plan_id'],
            'reviewer': _reviewer(reviewer), 'votes': []}


def _votes(packet, plan_id, cells, keys):
    _object(packet, ('schema_version', 'plan_id', 'reviewer', 'votes'))
    _version(packet['schema_version'])
    if packet['plan_id'] != plan_id:
        raise InputError('review packet belongs to a different plan')
    reviewer = _reviewer(packet['reviewer'])
    votes = {}
    for number, row in enumerate(_items(packet['votes']), 1):
        with naming(f'vote {number}'):
            if not isinstance(row, dict):
                raise InputError('vote must be an object')
            verb = row.get('verdict')
            fields = ('key', 'field', 'verdict')
            if verb == 'SET':
                fields += ('value', 'evidence')
            elif verb in ('KEEP', 'UNSURE'):
                if 'evidence' in row:
                    fields += ('evidence',)
            else:
                raise InputError('votes must use KEEP, SET, or UNSURE')
            _object(row, fields)
            if 'evidence' in row:
                _text(row['evidence'], nonempty=True)
            cell = _cell(row, keys)
            if cell not in cells:
                raise InputError('review vote is outside the planned scope')
            if cell in votes:
                raise InputError('review packet has duplicate votes for a cell')
            new = _text(row['value']) if verb == 'SET' else None
            if new is not None and len(new) > csv.field_size_limit():
                raise InputError('SET value exceeds the CSV cell size limit')
            if verb == 'SET' and new == cells[cell]:
                raise InputError('SET equals the frozen value; use KEEP instead')
            votes[cell] = Vote(verb, new)
    return reviewer, votes


@dataclass
class Reconciliation:
    report: dict
    updates: Dict[int, Dict[int, str]]


def reconcile(table: Table, plan, review_a, review_b,
              names=('first review packet', 'second review packet')) -> Reconciliation:
    keys, cells = validate_plan(plan)
    with naming(names[0]):
        a_label, a = _votes(review_a, plan['plan_id'], cells, keys)
    with naming(names[1]):
        b_label, b = _votes(review_b, plan['plan_id'], cells, keys)
    if a_label.casefold() == b_label.casefold():
        raise InputError('review packets must have distinct reviewer labels')
    outcomes, updates = [], {}
    for (who, field), before in sorted(cells.items()):
        left, right = a.get((who, field)), b.get((who, field))
        row_i, field_i = table.by_key.get(who), table.by_field.get(field)
        if row_i is None or field_i is None:
            precondition = 'TARGET_MISSING'
        elif table.rows[row_i][field_i] != before:
            precondition = 'STALE_VALUE'
        else:
            precondition = 'MATCH'
        if left is None or right is None:
            decision = 'NOT_REVIEWED'
        elif left.verdict == 'UNSURE' or right.verdict == 'UNSURE':
            decision = 'UNSURE'
        elif left.verdict == right.verdict == 'KEEP':
            decision = 'AGREED_KEEP'
        elif left.verdict == right.verdict == 'SET' and left.value == right.value:
            decision = 'AGREED_SET'
        else:
            decision = 'DISAGREED'
        if precondition == 'MATCH' and decision == 'AGREED_SET':
            updates.setdefault(row_i, {})[field_i] = left.value
        outcomes.append({'key': list(who), 'field': field,
                         'first_vote': left.verdict if left is not None else None,
                         'second_vote': right.verdict if right is not None else None,
                         'decision': decision, 'precondition': precondition})
    blocked = sum(o['decision'] not in _READY or o['precondition'] != 'MATCH' for o in outcomes)
    return Reconciliation({
        'schema_version': 1, 'plan_id': plan['plan_id'],
        'status': 'COMPLETE' if not blocked else 'UNRESOLVED',
        'reviewers': [a_label, b_label], 'cells': outcomes,
        'summary': {
            'planned_cells': len(outcomes), 'unresolved_cells': blocked,
            'eligible_updates': sum(map(len, updates.values())),
            'decisions': dict(sorted(Counter(o['decision'] for o in outcomes).items())),
            'preconditions': dict(sorted(Counter(o['precondition'] for o in outcomes).items())),
        },
    }, updates)


def derive_rows(table: Table, result: Reconciliation) -> Iterator[List[str]]:
    for i, original in enumerate(table.rows):
        changes = result.updates.get(i)
        if not changes:
            yield original
            continue
        row = list(original)
        for field_i, value in changes.items():
            row[field_i] = value
        yield row
