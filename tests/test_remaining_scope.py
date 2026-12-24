from copy import deepcopy
import json

from test_cellpairguard import _cli, _json, _packet, _table, _vote, setup


def test_remaining_scope_preserves_every_nonready_target_without_values(tmp_path):
    data, scope_path, plan_file, a_file, b_file, out = (
        tmp_path / name for name in ('input.csv', 'start.json', 'plan.json',
                                     'a.json', 'b.json', 'remaining.json')
    )
    keys = ['aisle', 'bin']
    headers = [*keys, 'quantity', 'memo']
    key_parts = ['A', 'B', 'C', 'D', 'E', 'F', 'G']
    all_rows = [[label, '007', 'old quantity', 'original memo'] for label in key_parts]
    scope = [{'key': [label, '007'], 'field': 'quantity'} for label in key_parts]
    scope.append({'key': ['A', '007'], 'field': 'memo'})
    _table(data, headers, all_rows)
    _json(scope_path, scope[::-1])
    frozen = _cli(tmp_path, 'freeze', data, scope_path, '--key', 'aisle', '--key', 'bin',
                  '--output', plan_file)
    assert frozen.returncode == 0, frozen.stderr
    plan = json.loads(plan_file.read_text())
    by_target = {(tuple(cell['key']), cell['field']): cell for cell in plan['cells']}

    def cell(label, field='quantity'):
        return by_target[((label, '007'), field)]

    a = _packet(plan, 'Reviewer-One', _vote(cell('A'), 'SET', 'new quantity'),
                _vote(cell('A', 'memo'), 'KEEP'), _vote(cell('B'), 'KEEP'),
                _vote(cell('C'), 'KEEP'), _vote(cell('D'), 'UNSURE'),
                _vote(cell('E'), 'SET', 'different value'), _vote(cell('F'), 'KEEP'),
                _vote(cell('G'), 'KEEP'))
    b = _packet(plan, 'Reviewer-Two', _vote(cell('A'), 'SET', 'new quantity'),
                _vote(cell('A', 'memo'), 'KEEP'), _vote(cell('C'), 'SET', 'new quantity'),
                _vote(cell('D'), 'KEEP'), _vote(cell('E'), 'SET', 'different value'),
                _vote(cell('F'), 'KEEP'), _vote(cell('G'), 'KEEP'))
    _json(a_file, a)
    _json(b_file, b)
    current = deepcopy(all_rows)
    current[4][2] = 'stale quantity'
    current[6][2] = 'also stale'
    del current[5]
    _table(data, headers, current[::-1])
    original_bytes = {file: file.read_bytes() for file in (data, plan_file, a_file, b_file)}

    result = _cli(tmp_path, 'remaining', data, plan_file, a_file, b_file, '--output', out)
    assert result.returncode == 1, result.stderr
    assert result.stdout == ''
    expected = [{'key': [label, '007'], 'field': 'quantity'} for label in 'BCDEFG']
    assert json.loads(out.read_text()) == expected
    swapped = tmp_path / 'swapped.json'
    assert _cli(tmp_path, 'remaining', data, plan_file, b_file, a_file,
                '--output', swapped).returncode == 1
    assert swapped.read_bytes() == out.read_bytes()
    assert all(file.read_bytes() == original for file, original in original_bytes.items())
    assert not list(tmp_path.glob('.cellpairguard-*'))

    next_plan = tmp_path / 'next-plan.json'
    refused = _cli(tmp_path, 'freeze', data, out, '--key', 'aisle', '--key', 'bin',
                   '--output', next_plan)
    assert refused.returncode == 2 and not next_plan.exists()


def test_remaining_scope_can_freeze_again_after_partial_apply(tmp_path, setup):
    data, _, _, _, _, plan = setup
    p, a, b, partial, remaining, fresh = (tmp_path / name for name in (
        'plan.json', 'a.json', 'b.json', 'partial.csv', 'remaining.json', 'fresh.json'))
    first, second = plan['cells']
    _json(p, plan)
    _json(a, _packet(plan, 'a', _vote(first, 'SET', '3'), _vote(second, 'KEEP')))
    _json(b, _packet(plan, 'b', _vote(first, 'SET', '3')))
    assert _cli(tmp_path, 'apply', data, p, a, b, '--allow-partial',
                '--output', partial).returncode == 1
    assert _cli(tmp_path, 'remaining', data, p, a, b, '--output', remaining).returncode == 1
    assert json.loads(remaining.read_text()) == [{'key': second['key'], 'field': second['field']}]
    assert _cli(tmp_path, 'freeze', partial, remaining, '--key', 'board', '--key', 'asset',
                '--output', fresh).returncode == 0
    new_plan = json.loads(fresh.read_text())
    assert new_plan['plan_id'] != plan['plan_id']
    assert new_plan['cells'] == [second]
    replay = _cli(tmp_path, 'check', partial, fresh, a, b)
    assert replay.returncode == 2 and 'different plan' in replay.stderr


def test_remaining_scope_empty_invalid_or_existing_output(tmp_path, setup):
    data, _, _, _, _, plan = setup
    p, a, b, out = (tmp_path / name for name in ('plan.json', 'a.json', 'b.json', 'remaining.json'))
    _json(p, plan)
    for path, who in ((a, 'first'), (b, 'second')):
        _json(path, _packet(plan, who, *[_vote(cell, 'KEEP') for cell in plan['cells']]))
    args = ('remaining', data, p, a, b, '--output')
    empty = _cli(tmp_path, *args, out)
    assert empty.returncode == 0 and out.read_text() == '[]\n'
    overwritten = _cli(tmp_path, *args, a)
    assert overwritten.returncode == 2 and 'exists' in overwritten.stderr
    assert json.loads(a.read_text())['reviewer'] == 'first'
    _json(b, _packet(plan, 'FIRST'))
    invalid = tmp_path / 'invalid.json'
    refused = _cli(tmp_path, *args, invalid)
    assert refused.returncode == 2 and 'distinct reviewer labels' in refused.stderr
    assert not invalid.exists()
