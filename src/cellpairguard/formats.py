"""Strict local files and non-overwriting output for cellpairguard."""
from contextlib import contextmanager
from dataclasses import dataclass
import csv
import errno
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from typing import Dict, Iterator, List, Tuple


class InputError(ValueError):
    """Malformed, stale-plan, or ambiguous file input; no output was committed."""


@contextmanager
def naming(path):
    """Say which input an error came from, without quoting any of its contents."""
    try:
        yield
    except InputError as error:
        raise InputError(f'{path}: {error}') from error
    except FileNotFoundError as error:
        raise InputError(f'{path}: file not found') from error
    except OSError as error:
        raise InputError(f'{path}: cannot read ({error.strerror or "I/O error"})') from error
    except UnicodeError as error:
        raise InputError(f'{path}: not valid UTF-8') from error
    except json.JSONDecodeError as error:
        raise InputError(f'{path}: invalid JSON at line {error.lineno} column {error.colno}') from error
    except RecursionError as error:
        raise InputError(f'{path}: JSON is nested too deeply') from error
    except ValueError as error:
        raise InputError(f'{path}: cannot parse a value (a number may be too long)') from error


@contextmanager
def _regular_text(path: Path, *, newline=None):
    def opener(name, flags):
        return os.open(name, flags | getattr(os, 'O_NONBLOCK', 0))

    with open(path, 'r', encoding='utf-8-sig', newline=newline, opener=opener) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise InputError('input must be a regular file')
        yield stream


def _unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise InputError('duplicate JSON object key')
        result[name] = value
    return result


def _reject_constant(_):
    raise InputError('non-JSON numeric constant')


def load_json(path: Path):
    with naming(path), _regular_text(path) as stream:
        return json.load(stream, object_pairs_hook=_unique, parse_constant=_reject_constant)


@dataclass
class Table:
    headers: List[str]
    rows: List[List[str]]
    by_key: Dict[Tuple[str, ...], int]
    by_field: Dict[str, int]


def read_csv(path: Path, keys: List[str]) -> Table:
    with naming(path), _regular_text(path, newline='') as stream:
        try:
            reader = csv.reader(stream, strict=True)
            headers = next(reader, None)
            if not headers or any(not name or '\x00' in name for name in headers):
                raise InputError('CSV requires a header with nonempty names and no NULs')
            by_field = {name: i for i, name in enumerate(headers)}
            if len(by_field) != len(headers):
                raise InputError('CSV header names must be unique')
            if any(name not in by_field for name in keys):
                raise InputError('CSV is missing one or more key columns')
            positions = [by_field[name] for name in keys]
            rows, by_key = [], {}
            for row in reader:
                if len(row) != len(headers) or any('\x00' in value for value in row):
                    raise InputError(f'CSV row ending at line {reader.line_num} has the wrong width or a NUL')
                key = tuple(row[pos] for pos in positions)
                if any(not part for part in key):
                    raise InputError(f'blank CSV key at line {reader.line_num}')
                if key in by_key:
                    raise InputError(f'duplicate CSV key at line {reader.line_num}')
                by_key[key] = len(rows)
                rows.append(row)
            return Table(headers, rows, by_key, by_field)
        except csv.Error as error:
            raise InputError('invalid CSV quoting, NUL byte, or cell exceeds the CSV parser limit') from error


def atomic_new(path: Path, write) -> None:
    """Publish a complete local file without replacing an existing path."""
    tmp = None
    try:
        with NamedTemporaryFile('w', encoding='utf-8', newline='', dir=path.parent,
                                prefix='.cellpairguard-', delete=False) as stream:
            tmp = Path(stream.name)
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Same-directory hard link makes creation exclusive and atomic on
        # supported filesystems. Do not fall back to a racy replace.
        try:
            os.link(tmp, path)
        except OSError as error:
            if error.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS):
                raise InputError('output needs a writable directory that supports hard links') from error
            raise
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_json(path: Path, value) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + '\n'
    atomic_new(path, lambda stream: stream.write(text))


def write_csv(path: Path, headers: List[str], rows: Iterator[List[str]]) -> None:
    def write(stream):
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)

    atomic_new(path, write)
