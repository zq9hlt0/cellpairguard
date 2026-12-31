from copy import deepcopy
import csv
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from cellpairguard.core import derive_rows, freeze, reconcile
from cellpairguard.formats import InputError, read_csv


def _table(path, headers, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        w = csv.writer(stream)
        w.writerow(headers)
        w.writerows(rows)


def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=True), encoding='utf-8')


def _packet(plan, reviewer, *votes):
    return {'schema_version': 1, 'plan_id': plan['plan_id'], 'reviewer': reviewer, 'votes': list(votes)}


def _vote(row, verb, value=None):
    vote = {'key': row['key'], 'field': row['field'], 'verdict': verb}
    if verb == 'SET':
        vote.update(value=value, evidence='synthetic source record A')
    return vote


@pytest.fixture
def setup(tmp_path):
    data = tmp_path / 'source.csv'
    keys, headers = ['board', 'asset'], ['board', 'asset', 'quantity', 'comment']
    rows = [['blue', '001', '2', 'line one\nline two'], ['green', '001', '5', 'café, "test"'],
            ['blue', '002', '1', 'leave alone']]
    _table(data, headers, rows)
    scope = [{'key': ['green', '001'], 'field': 'quantity'}, {'key': ['blue', '001'], 'field': 'quantity'}]
    table = read_csv(data, keys)
    plan = freeze(table, keys, scope)
    return data, keys, headers, rows, scope, plan


def test_every_pair_of_explicit_actions_and_missing_input(setup):
    data, keys, _, rows, _, plan = setup
    first, second = plan['cells']
    table = read_csv(data, keys)
    options = [None, ('KEEP', None), ('UNSURE', None), ('SET', '3'), ('SET', '7'), ('SET', '')]
    for l, r in product(options, repeat=2):
        a = _packet(plan, 'alex', *([] if l is None else [_vote(first, *l)]), _vote(second, 'KEEP'))
        b = _packet(plan, 'lee', *([] if r is None else [_vote(first, *r)]), _vote(second, 'KEEP'))
        if l is None or r is None:
            expected = 'NOT_REVIEWED'
        elif l[0] == 'UNSURE' or r[0] == 'UNSURE':
            expected = 'UNSURE'
        elif l == r:
            expected = 'AGREED_KEEP' if l[0] == 'KEEP' else 'AGREED_SET'
        else:
            expected = 'DISAGREED'
        result = reconcile(table, plan, a, b)
        assert result.report['cells'][0]['decision'] == expected
        assert result.report['cells'][1]['decision'] == 'AGREED_KEEP'
        expected_rows = deepcopy(rows)
        if expected == 'AGREED_SET':
            expected_rows[0][2] = l[1]
        assert list(derive_rows(table, result)) == expected_rows
        assert table.rows == rows
        assert result.report['summary']['planned_cells'] == 2
        switched = reconcile(table, plan, b, a)
        assert switched.updates == result.updates


def test_row_order_irrelevant_for_plan_and_output_preserves_current_order(setup):
    data, keys, headers, rows, scope, plan = setup
    _table(data, headers, rows[::-1])
    current = read_csv(data, keys)
    assert freeze(current, keys, scope[::-1]) == plan
    left, right = plan['cells']
    result = reconcile(current, plan, _packet(plan, 'a', _vote(left, 'SET', '3'), _vote(right, 'KEEP')),
                       _packet(plan, 'b', _vote(left, 'SET', '3'), _vote(right, 'KEEP')))
    assert list(derive_rows(current, result)) == [rows[2], rows[1], ['blue', '001', '3', rows[0][3]]]


def test_unscoped_changes_are_kept_and_already_after_is_stale(setup):
    d, keys, headers, rows, _, plan = setup
    a, b = plan['cells']
    rows[0][2], rows[1][3] = '8', 'unrelated update'
    _table(d, headers, rows)
    t = read_csv(d, keys)
    result = reconcile(t, plan, _packet(plan, 'a', _vote(a, 'SET', '8'), _vote(b, 'SET', '9')),
                       _packet(plan, 'b', _vote(a, 'SET', '8'), _vote(b, 'SET', '9')))
    assert result.report['cells'][0]['precondition'] == 'STALE_VALUE'
    assert result.report['summary']['eligible_updates'] == 1
    out = list(derive_rows(t, result))
    assert out[1][2:] == ['9', 'unrelated update']
    assert out[0][2] == '8'


@pytest.mark.parametrize('remove_row', [True, False])
def test_deleted_row_or_field_is_held_even_if_two_reviewers_agree(setup, remove_row):
    d, keys, headers, rows, _, plan = setup
    a, b = plan['cells']
    if remove_row:
        _table(d, headers, rows[1:])
    else:
        _table(d, headers[:2] + headers[3:], [row[:2] + row[3:] for row in rows])
    result = reconcile(read_csv(d, keys), plan,
                       _packet(plan, 'a', _vote(a, 'SET', '8'), _vote(b, 'KEEP')),
                       _packet(plan, 'b', _vote(a, 'SET', '8'), _vote(b, 'KEEP')))
    assert result.report['cells'][0]['precondition'] == 'TARGET_MISSING'
    assert not result.updates


@pytest.mark.parametrize('mutation,match', [
    (lambda p: p['cells'][0].update(before='changed'), 'plan ID'),
    (lambda p: p.update(schema_version=True), 'schema version'),
    (lambda p: p['cells'].append(p['cells'][0]), 'repeats'),
    (lambda p: p['cells'][0].update(key=['blue', 1]), 'text'),
    (lambda p: p['cells'][0].update(field='asset'), 'key columns'),
    (lambda p: p.update(key_columns=['board', 'board']), 'must be unique'),
])
def test_bad_plans_never_produce_updates(setup, mutation, match):
    d, keys, _, _, _, plan = setup
    packet = _packet(plan, 'a')
    mutation(plan)
    with pytest.raises(InputError, match=match):
        reconcile(read_csv(d, keys), plan, packet, packet)


@pytest.mark.parametrize('mutation,match', [
    (lambda p: p.update(plan_id='wrong'), 'different plan'),
    (lambda p: p.update(reviewer='ALEX'), 'distinct'),
    (lambda p: p['votes'].append(p['votes'][0]), 'duplicate votes'),
    (lambda p: p['votes'][0].update(key=['green', '002']), 'outside'),
    (lambda p: p['votes'][0].update(value='2'), 'use KEEP'),
    (lambda p: p['votes'][0].update(value=False), 'text'),
    (lambda p: p['votes'][0].update(value='bad\ud800'), 'code point'),
    (lambda p: p['votes'][0].update(value='bad\x00'), 'text'),
    (lambda p: p['votes'][0].update(evidence='  '), 'blank'),
    (lambda p: p['votes'][0].pop('evidence'), 'unexpected fields'),
    (lambda p: p['votes'][0].update(verdict='AGREE'), 'must use'),
])
def test_malformed_or_ambiguous_votes_rejected_before_application(setup, mutation, match):
    d, keys, _, _, _, plan = setup
    first_vote = _vote(plan['cells'][0], 'SET', '3')
    a = _packet(plan, 'alex', first_vote)
    b = _packet(plan, 'blair', deepcopy(first_vote))
    mutation(b)
    with pytest.raises(InputError, match=match):
        reconcile(read_csv(d, keys), plan, a, b)


@pytest.mark.parametrize('content,match', [
    ('id,other,other\n', 'must be unique'), ('id,other\n,blank\n', 'blank CSV key'),
    ('id,other\nx,1\nx,2\n', 'duplicate CSV key'), ('x,other\n', 'missing'),
    ('id,other\nx\n', 'wrong width'), ('id,other\nx,"improper\n', 'invalid CSV'),
    ('id,other\na,\x00\n', 'NUL'), ('id,other\n\n', 'wrong width'),
])
def test_invalid_tables_fail_closed(tmp_path, content, match):
    path = tmp_path / 'bad.csv'
    path.write_text(content, encoding='utf-8')
    with pytest.raises(InputError, match=match):
        read_csv(path, ['id'])


def _cli(tmp_path, *args):
    # Keep source tests reproducible before install and detached wheel tests
    # truly detached: only set source path if it exists alongside these tests.
    source = Path(__file__).resolve().parents[1] / 'src'
    env = dict(os.environ)
    if source.is_dir():
        env['PYTHONPATH'] = str(source)
    return subprocess.run([sys.executable, '-m', 'cellpairguard', *map(str, args)], cwd=tmp_path,
                          capture_output=True, text=True, timeout=10, env=env)


def test_cli_freeze_split_coverage_and_partial_output(tmp_path, setup):
    d, keys, _, _, scope, expected_plan = setup
    before = d.read_bytes()
    plan_path = tmp_path / 'plan.json'
    scope_path = tmp_path / 'scope.json'
    _json(scope_path, scope)
    result = _cli(tmp_path, 'freeze', d, scope_path, '--key', 'board', '--key', 'asset', '--output', plan_path)
    assert result.returncode == 0, result.stderr
    plan = json.loads(plan_path.read_text())
    assert plan == expected_plan
    field = plan['cells'][0]
    a, b = tmp_path / 'a.json', tmp_path / 'b.json'
    _json(a, _packet(plan, 'alex', _vote(field, 'SET', '6')))
    _json(b, _packet(plan, 'blair', _vote(field, 'SET', '6')))
    check = _cli(tmp_path, 'check', d, plan_path, a, b)
    assert check.returncode == 1, check.stderr
    report = json.loads(check.stdout)
    assert report['summary']['eligible_updates'] == 1
    assert report['summary']['unresolved_cells'] == 1
    assert 'before' not in check.stdout and 'synthetic source' not in check.stdout
    out = tmp_path / 'out.csv'
    blocked = _cli(tmp_path, 'apply', d, plan_path, a, b, '--output', out)
    assert blocked.returncode == 1 and not out.exists()
    partial = _cli(tmp_path, 'apply', d, plan_path, a, b, '--output', out, '--allow-partial')
    assert partial.returncode == 1 and out.exists()
    assert read_csv(out, keys).rows[0][2] == '6'
    assert read_csv(out, keys).rows[1][2] == '5'
    assert d.read_bytes() == before
    assert not list(tmp_path.glob('.cellpairguard-*'))


def test_existing_output_and_primary_inputs_are_never_overwritten(tmp_path, setup):
    d, _, _, _, _, plan = setup
    p, a, b = [tmp_path / name for name in ('plan.json', 'a.json', 'b.json')]
    for who, path in [('alex', a), ('blair', b)]:
        _json(path, _packet(plan, who, *[_vote(cell, 'KEEP') for cell in plan['cells']]))
    _json(p, plan)
    old = d.read_bytes()
    refused = _cli(tmp_path, 'apply', d, p, a, b, '--output', d)
    assert refused.returncode == 2 and 'exists' in refused.stderr
    assert d.read_bytes() == old
    symbolic = tmp_path / 'alias.csv'
    try:
        symbolic.symlink_to(d)
    except OSError:
        pytest.skip('no symlink support')
    refused = _cli(tmp_path, 'apply', d, p, a, b, '--output', symbolic)
    assert refused.returncode == 2 and symbolic.is_symlink()
    assert d.read_bytes() == old


def test_duplicate_json_members_are_invalid_even_with_partial_flag(tmp_path, setup):
    d, _, _, _, _, plan = setup
    p, a, b = [tmp_path / name for name in ('plan.json', 'a.json', 'b.json')]
    _json(p, plan)
    _json(a, _packet(plan, 'alex'))
    b.write_text('{"reviewer":"same","reviewer":"another"}', encoding='utf-8')
    out = tmp_path / 'out.csv'
    blocked = _cli(tmp_path, 'apply', d, p, a, b, '--output', out, '--allow-partial')
    assert blocked.returncode == 2 and not out.exists()
    assert 'duplicate JSON object key' in blocked.stderr


def test_start_preserves_plan_and_creates_only_empty_packet(setup, tmp_path):
    data, _, _, _, _, plan = setup
    _json(tmp_path / 'plan.json', plan)
    original = data.read_bytes()
    proc = subprocess.run([sys.executable, '-m', 'cellpairguard', 'start', 'plan.json',
                           '--reviewer', 'reviewer-1', '--output', 'a.json'],
                          cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert json.loads((tmp_path / 'a.json').read_text()) == _packet(plan, 'reviewer-1')
    assert data.read_bytes() == original


def test_unreadable_report_stream_returns_two_without_traceback(setup, tmp_path):
    data, _, _, _, _, plan = setup
    _json(tmp_path / 'plan.json', plan)
    _json(tmp_path / 'a.json', _packet(plan, 'a'))
    _json(tmp_path / 'b.json', _packet(plan, 'b'))
    reader, writer = os.pipe()
    os.close(reader)
    try:
        proc = subprocess.run([sys.executable, '-m', 'cellpairguard', 'check', data.name,
                               'plan.json', 'a.json', 'b.json'], cwd=tmp_path,
                              stdout=writer, stderr=subprocess.PIPE, text=True)
    finally:
        os.close(writer)
    assert proc.returncode == 2
    assert 'Traceback' not in proc.stderr


def test_oversize_proposed_value_is_rejected_before_output(setup):
    data, keys, _, _, _, plan = setup
    packet = _packet(plan, 'a', _vote(plan['cells'][0], 'SET', 'x' * (csv.field_size_limit() + 1)))
    with pytest.raises(InputError, match='size limit'):
        reconcile(read_csv(data, keys), plan, packet, _packet(plan, 'b'))


def test_unsupported_hard_links_fail_without_final_file(tmp_path, monkeypatch):
    import errno
    from cellpairguard.formats import write_json

    def link(src, dst):
        assert Path(src).is_file()
        raise OSError(errno.EOPNOTSUPP, 'simulated unsupported operation')

    monkeypatch.setattr(os, 'link', link)
    with pytest.raises(InputError, match='hard links'):
        write_json(tmp_path / 'out.json', {'x': 1})
    assert not list(tmp_path.iterdir())


def test_readme_demo_exact_outcomes(tmp_path):
    examples = Path(__file__).resolve().parent.parent / 'examples'

    def call(*args):
        return subprocess.run([sys.executable, '-m', 'cellpairguard', *map(str, args)],
                              cwd=tmp_path, capture_output=True, text=True)

    original, current = examples / 'original.csv', examples / 'current.csv'
    inputs = [p.read_bytes() for p in (original, current)]
    frozen = call('freeze', original, examples / 'scope.json', '--key', 'site', '--key', 'asset',
                  '--output', 'plan.json')
    assert frozen.returncode == 0, frozen.stderr
    assert (tmp_path / 'plan.json').read_bytes() == (examples / 'plan.json').read_bytes()
    mixed = current, 'plan.json', examples / 'review-a.json', examples / 'review-b.json'
    checked = call('check', *mixed, '--output', 'report.json')
    assert checked.returncode == 1, checked.stderr
    report = json.loads((tmp_path / 'report.json').read_text())
    assert report['summary'] == {
        'planned_cells': 6, 'unresolved_cells': 4, 'eligible_updates': 1,
        'decisions': {'AGREED_KEEP': 1, 'AGREED_SET': 2, 'DISAGREED': 1, 'NOT_REVIEWED': 1, 'UNSURE': 1},
        'preconditions': {'MATCH': 5, 'STALE_VALUE': 1},
    }
    assert call('apply', *mixed, '--output', 'blocked.csv').returncode == 1
    assert not (tmp_path / 'blocked.csv').exists()
    assert call('apply', *mixed, '--allow-partial', '--output', 'partial.csv').returncode == 1
    partial = read_csv(tmp_path / 'partial.csv', ['site', 'asset'])
    assert partial.rows[0][2] == 'in service'
    assert partial.rows[1][-1] == 'unrelated new note'
    assert partial.rows[4][3] == '5'
    complete = call('apply', original, 'plan.json', examples / 'complete-a.json',
                    examples / 'complete-b.json', '--output', 'complete.csv')
    assert complete.returncode == 0, complete.stderr
    assert read_csv(tmp_path / 'complete.csv', ['site', 'asset']).rows[4][3] == '4'
    assert [p.read_bytes() for p in (original, current)] == inputs


@pytest.mark.parametrize('content, expected', [
    (b'{\n "a": 1,\n}', 'invalid JSON at line '),
    (b'\xff', 'not valid UTF-8'),
    # Recursion limit or syntax error, depending on the Python and its stack size.
    (b'[' * 100_000, 'bad.json: '),
    (b'1' * 10_000, 'bad.json: '),
    (None, 'file not found'),
])
def test_unreadable_review_names_the_file(setup, tmp_path, content, expected):
    data, *_, plan = setup
    _json(tmp_path / 'plan.json', plan)
    _json(tmp_path / 'good.json', _packet(plan, 'alex'))
    bad = tmp_path / 'bad.json'
    if content is not None:
        bad.write_bytes(content)
    proc = subprocess.run([sys.executable, '-m', 'cellpairguard', 'check', str(data),
                           str(tmp_path / 'plan.json'), str(tmp_path / 'good.json'), str(bad)],
                          capture_output=True, text=True)
    assert proc.returncode == 2 and not proc.stdout
    assert str(bad) in proc.stderr and 'good.json' not in proc.stderr
    assert 'Traceback' not in proc.stderr
    assert expected in proc.stderr


def test_bad_vote_and_scope_errors_give_position_without_cell_values(setup):
    data, keys, _, _, scope, plan = setup
    table = read_csv(data, keys)
    good = _vote(plan['cells'][0], 'KEEP')
    wrong = dict(_vote(plan['cells'][1], 'SET', 'secret value'))
    del wrong['evidence']
    with pytest.raises(InputError) as caught:
        reconcile(table, plan, _packet(plan, 'alex'), _packet(plan, 'lee', good, wrong))
    assert str(caught.value) == ('second review packet: vote 2: object has missing or unexpected fields; '
                                 'expected exactly: key, field, verdict, value, evidence')
    with pytest.raises(InputError, match='scope entry 2: scope repeats a cell'):
        freeze(table, keys, [scope[0], scope[0]])
