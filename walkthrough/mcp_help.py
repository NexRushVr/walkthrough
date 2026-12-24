"""What the MCP server tells an AI client after a mistake, and one shared disk inventory pass.

Every text here is built from the server's own names: tool and argument names from its schemas, limits
from those schemas, and report folders it created itself. Nothing a client sent is ever repeated.
"""

from dataclasses import dataclass, field
import os
import re
import stat
from threading import Event, Lock, Thread
import time

from . import replay, report

SCHEMA = 'Check the tool schema.'
UNKNOWN = 'Unknown tool or invalid arguments. ' + SCHEMA
REPORT_NAME = re.compile('report-[0-9a-f]{32}')
LISTED = 10  # names in one message; an error text is cut at 600 characters


class ReportNotFound(replay.InputError):
    """A report argument that leads to no report. The text lists only folders this server made."""


def _finished(path):
    info = replay._physical_entry(path, stat.S_ISDIR)
    if info is None or not all(replay._physical_entry(path / f'{stem}.json', stat.S_ISREG) for stem in report.REPORTS):
        return None
    return info.st_mtime_ns


def reports(root):
    """Names of the finished report folders run_report made in the output root, newest first. Links are skipped."""
    found = []
    try:
        with os.scandir(root) as entries:
            names = [entry.name for entry in entries if REPORT_NAME.fullmatch(entry.name)]
    except OSError:
        return []
    for name in names:
        if (changed := _finished(root / name)) is not None:
            found.append((changed, name))
    return [name for _, name in sorted(found, reverse=True)]


def report_not_found(root, argument):
    names = reports(root)
    if not names:
        return ReportNotFound(f'No report found for {argument}. The output root has no finished report yet. '
                              'Start one with run_report, wait for job_status to say complete, and use its '
                              'report name.')
    more = f' and {len(names) - LISTED} older' if len(names) > LISTED else ''
    return ReportNotFound(f'No report found for {argument}. Reports in the output root, newest first: '
                          f'{", ".join(names[:LISTED])}{more}. Use one of these names.')


_KIND = {'string_type': 'must be text', 'bool_type': 'must be true or false', 'list_type': 'must be a list',
         'int_type': 'must be a whole number', 'int_from_float': 'must be a whole number',
         'float_type': 'must be a number', 'finite_number': 'must be a finite number',
         'string_too_long': 'is too long'}


def _reason(error):
    kind, context = error['type'], error.get('ctx') or {}
    if kind in _KIND:
        return _KIND[kind]
    # Limits and choices come from the schema, never from the value the client sent.
    if kind == 'literal_error' and isinstance(context.get('expected'), str):
        return 'must be one of: ' + context['expected'].replace("'", '')
    for key, text in (('ge', '{} or more'), ('gt', 'more than {}'), ('le', '{} or less'), ('lt', 'less than {}')):
        if kind.startswith(('greater_than', 'less_than')) and isinstance(context.get(key), (int, float)):
            return 'must be ' + text.format(f'{context[key]:g}')
    if kind == 'too_short' and isinstance(context.get('min_length'), int):
        return f'needs at least {context["min_length"]} item' + ('' if context['min_length'] == 1 else 's')
    return 'is not valid'


def argument_error(tool, schemas, error):
    """One sentence per mistake an AI client can act on: which argument, and what the schema allows there."""
    if tool not in schemas:
        return f'Unknown tool. This server has: {", ".join(schemas)}. ' + SCHEMA
    fields = list(schemas[tool].model_fields)
    try:
        errors = error.errors(include_url=False, include_input=False)
    except (AttributeError, TypeError, ValueError):
        return UNKNOWN  # the SDK's own refusal, whose text can hold the client's input
    unknown, missing, wrong = False, [], {}
    for item in errors:
        where = item.get('loc') or ()
        if item.get('type') == 'extra_forbidden':
            unknown = True  # the name is the client's own text
        elif not where or where[0] not in fields:
            continue
        elif item.get('type') == 'missing':
            missing.append(where[0])
        else:
            wrong.setdefault(where[0], ('each item ' if len(where) > 1 else '') + _reason(item))
    parts = []
    if unknown:
        parts.append(f'This tool has no argument of that name. It takes: {", ".join(fields)}.')
    if missing:
        parts.append(f'Missing: {", ".join(missing)}.')
    parts.extend(f'{name}: {reason}.' for name, reason in list(wrong.items())[:4])
    if not parts:
        return UNKNOWN
    return ' '.join(['Invalid arguments.', *parts, SCHEMA])


STILL_RUNNING = ('The inventory is still reading files. Call disk_inventory again within a minute, with the same '
                 'folders, to wait for the result, or choose a smaller folder.')
STOPPED = 'The inventory was stopped before it finished. Call disk_inventory again to start it.'


@dataclass
class _Pass:
    roots: tuple
    stop: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    waiting: int = 0
    left: float | None = None  # when the last waiter left without stopping it
    listing: list | None = None  # names, sizes and write times, taken before any file was read
    rows: list | None = None
    error: BaseException | None = None
    finished: float = 0.


class Scans:
    """Disk inventories for the MCP tool: one pass over the files at a time, shared by everyone who asks.

    A repeated request joins the running pass, or reads its result for a short time afterwards, instead of
    hashing every file again. A finished result counts only while the folders still list the same files.
    A pass stops when the last request waiting for it is cancelled, when nobody has asked about it for a
    while, and when the server closes. A request that waits longer than one call should take is told that
    files are still being read, and the pass goes on for the next call.
    """
    budget = 45.   # seconds one call waits
    keep = 60.     # seconds a finished result answers repeats
    unwatched = 60.  # seconds a pass runs on with nobody waiting

    def __init__(self, scan, clock=time.monotonic, listing=lambda roots: None):
        self.scan = scan  # (roots, cancel) -> rows
        self.listing = listing  # (roots) -> differs once a file came, went or changed
        self.clock = clock
        self.lock = Lock()
        self.turn = Lock()
        self.passes = {}

    def close(self):
        with self.lock:
            for item in self.passes.values():
                item.stop.set()

    def _run(self, item):
        def cancel():
            if not item.stop.is_set():
                with self.lock:
                    if not item.waiting and item.left is not None and self.clock() - item.left >= self.unwatched:
                        item.stop.set()
            return item.stop.is_set()

        try:
            # One pass reads the disk at a time. A second set of folders waits for its turn.
            while not self.turn.acquire(timeout=.05):
                replay.check_cancel(cancel)
            try:
                item.listing = self.listing(item.roots)
                item.rows = self.scan(item.roots, cancel)
            finally:
                self.turn.release()
        except BaseException as error:  # the waiters get it; a failure is never kept
            item.error = error
        with self.lock:
            item.finished = self.clock()
            if item.rows is None and self.passes.get(item.roots) is item:
                del self.passes[item.roots]
            item.done.set()

    def rows(self, roots, cancelled=None):
        """The inventory rows for these folders. `cancelled` raises when the caller's own request was cancelled."""
        key = tuple(roots)
        with self.lock:
            kept = self.passes.get(key)
        # Listing a folder takes a moment, so it happens outside the lock.
        old = kept is not None and kept.done.is_set() and self.listing(key) != kept.listing
        with self.lock:
            if old and self.passes.get(key) is kept:
                self.passes.pop(key)
            now = self.clock()
            for other, item in list(self.passes.items()):
                if item.done.is_set() and now - item.finished >= self.keep:
                    del self.passes[other]
            item = self.passes.get(key)
            if item is None or item.stop.is_set() and item.rows is None:  # none yet, or one that is winding down
                item = self.passes[key] = _Pass(key)
                Thread(target=self._run, args=(item,), name='walkthrough-inventory', daemon=True).start()
            item.waiting += 1
            item.left = None
        stop = False
        try:
            until = self.clock() + self.budget
            while not item.done.wait(.05):
                if cancelled is not None:
                    try:
                        cancelled()
                    except BaseException:
                        stop = True
                        raise
                if self.clock() >= until:
                    raise replay.InputError(STILL_RUNNING)
        finally:
            with self.lock:
                item.waiting -= 1
                if not item.waiting:
                    item.left = self.clock()
                    if stop:
                        item.stop.set()
        if item.rows is None:
            if isinstance(item.error, replay.RunCancelled):
                raise replay.InputError(STOPPED)
            raise item.error
        return item.rows
