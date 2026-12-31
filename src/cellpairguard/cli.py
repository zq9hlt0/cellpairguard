"""Command line for freezing a scope, checking reviews and deriving a new CSV."""
import argparse
import json
from pathlib import Path
import sys

from .core import derive_rows, freeze, key_columns, reconcile, start_packet, validate_plan
from .formats import InputError, load_json, naming, read_csv, write_csv, write_json


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    f = commands.add_parser('freeze', help='Pin the original text for explicitly scoped cells.')
    f.add_argument('table', type=Path)
    f.add_argument('scope', type=Path)
    f.add_argument('--key', action='append', required=True, dest='keys', metavar='COLUMN')
    f.add_argument('--output', type=Path, required=True)
    packet = commands.add_parser('start', help='Write a correctly bound blank reviewer packet.')
    packet.add_argument('plan', type=Path)
    packet.add_argument('--reviewer', required=True)
    packet.add_argument('--output', type=Path, required=True)
    for name, help_text in (
        ('check', 'Compare the two review packets against the current CSV.'),
        ('apply', 'Derive a new CSV from exact agreed changes.'),
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument('table', type=Path)
        sub.add_argument('plan', type=Path)
        sub.add_argument('first_review', type=Path)
        sub.add_argument('second_review', type=Path)
        sub.add_argument('--output', type=Path, required=name == 'apply')
        if name == 'apply':
            sub.add_argument('--allow-partial', action='store_true',
                             help='Write only eligible changes and return 1 if cells remain unresolved.')
    return parser


def _print_report(report):
    text = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False) + '\n'
    if sys.stdout is None or sys.stdout.write(text) != len(text):
        raise OSError('report output unavailable')
    sys.stdout.flush()


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.command == 'freeze':
            keys = key_columns(args.keys)
            table = read_csv(args.table, keys)
            scope = load_json(args.scope)
            with naming(args.scope):
                plan = freeze(table, keys, scope)
            write_json(args.output, plan)
            return 0
        plan = load_json(args.plan)
        if args.command == 'start':
            with naming(args.plan):
                validate_plan(plan)
            write_json(args.output, start_packet(plan, args.reviewer))
            return 0
        with naming(args.plan):
            keys, _ = validate_plan(plan)
        table = read_csv(args.table, keys)
        review_a, review_b = load_json(args.first_review), load_json(args.second_review)
        result = reconcile(table, plan, review_a, review_b,
                           names=(args.first_review, args.second_review))
        code = 0 if result.report['status'] == 'COMPLETE' else 1
        if args.command == 'check':
            if args.output is not None:
                write_json(args.output, result.report)
            else:
                _print_report(result.report)
        elif not code or args.allow_partial:
            write_csv(args.output, table.headers, derive_rows(table, result))
        else:
            print('cellpairguard: unresolved cells; no CSV written. Run check to see why.', file=sys.stderr)
        return code
    except FileExistsError:
        print('cellpairguard: output exists; choose a new filename', file=sys.stderr)
    except InputError as error:
        print(f'cellpairguard: {error}', file=sys.stderr)
    except (OSError, UnicodeError, ValueError):
        print('cellpairguard: input or output I/O error', file=sys.stderr)
    return 2


def cli(argv=None):
    """At process exit, turn broken buffered streams into the documented exit 2."""
    try:
        code = main(argv)
    except SystemExit as error:
        code = error.code
    except (OSError, ValueError):
        code = 2
    for name in ('stdout', 'stderr'):
        stream = getattr(sys, name)
        if stream is None:
            continue
        try:
            stream.flush()
        except (OSError, ValueError):
            setattr(sys, name, None)
            code = 2
    return code
