"""What an AI client reads after a mistake, and the shared disk inventory pass. In-process server, synthetic input."""

import asyncio
import json
import os
import threading
from types import SimpleNamespace

import pytest

from fixtures.make_synthetic import replay_inputs
from test_lhtool_pick import junctions  # noqa: F401
from walkthrough import inventory, mcp_help, replay, report

anyio = pytest.importorskip('anyio')
pytest.importorskip('mcp')
pytest.importorskip('mcp.server.mcpserver')

REBUILD = 'Incompatible Walkthrough report. Run the report again.'


def make(tmp_path, anonymous=True, scans=None):
    from walkthrough import mcp_server as adapter

    inputs = tmp_path / 'in'
    inputs.mkdir()
    paths = adapter.Paths(SimpleNamespace(output_root=tmp_path / 'out', root=[inputs], lhtool=None))
    return adapter._server(paths, anonymous, None, scans=scans), inputs, paths.out


def answer(result):
    data = json.loads(result.content[0].text)
    return data['error'] if result.is_error else data['data']


def ask(server, *calls):
    async def run():
        return [answer(await server.call_tool(tool, args)) for tool, args in calls]

    return asyncio.run(run())


def report_folder(root, number, files=report.REPORTS):
    folder = root / f'report-{number:032x}'
    folder.mkdir()
    for stem in files:
        (folder / f'{stem}.json').write_text('{}')
    os.utime(folder, (1_000_000 + number, 1_000_000 + number))
    return folder.name


# A mistyped report name

@pytest.mark.parametrize('anonymous', [True, False])
def test_wrong_report_name_lists_the_reports_that_exist(tmp_path, anonymous, junctions):
    server, inputs, out = make(tmp_path, anonymous)
    source, _ = replay_inputs(inputs / 'rec')
    wrong = dict(report='report-0000')
    empty, = ask(server, ('get_findings', wrong))
    assert empty == ('No report found for report. The output root has no finished report yet. Start one with '
                     'run_report, wait for job_status to say complete, and use its report name.')
    old, new = report_folder(out, 1), report_folder(out, 2)
    report_folder(out, 3, report.REPORTS[:2])           # a job that is still writing
    (out / 'my own notes').mkdir()                      # not made by run_report: never named
    (out / 'report-notes').mkdir()
    junctions(out / old, out / f'report-{9:032x}')      # a link is never listed
    listed = f'Reports in the output root, newest first: {new}, {old}. Use one of these names.'
    messages = ask(server, ('get_findings', wrong), ('get_section', dict(wrong, section='timeline')),
                   ('timeline', wrong), ('suggest_clips', wrong),
                   ('catalog_add', dict(source=str(source), report='report-0000')),
                   ('get_findings', dict(report='my own notes')))
    assert set(messages) == {'No report found for report. ' + listed}
    assert ask(server, ('compare_sessions', dict(a='report-0000', b=new, roles=['waist'])),
               ('compare_sessions', dict(a=new, b='report-0000', roles=['waist']))) == [
        'No report found for a. ' + listed, 'No report found for b. ' + listed]
    # A folder that holds report files which do not load keeps the advice to build it again.
    assert ask(server, ('get_findings', dict(report=new)), ('get_findings', dict(report=f'report-{3:032x}'))) == [
        REBUILD, REBUILD]


def test_long_report_list_is_cut_and_fits_one_error(tmp_path):
    from walkthrough import mcp_server as adapter

    server, _, out = make(tmp_path)
    names = [report_folder(out, number) for number in range(1, 15)]
    message, = ask(server, ('get_findings', dict(report='report-typo')))
    assert message == ('No report found for report. Reports in the output root, newest first: '
                       + ', '.join(reversed(names[4:])) + ' and 4 older. Use one of these names.')
    assert len(message) <= 600
    # A device that happens to share letters with a folder name cannot turn the list into the generic text.
    adapter._CALL.names = {names[-1][7:12]}
    try:
        assert adapter._message(mcp_help.report_not_found(out, 'b'), True) == message.replace('for report', 'for b')
    finally:
        adapter._CALL.names = set()


# Argument mistakes

def test_each_argument_mistake_gets_its_own_sentence(tmp_path):
    server, inputs, _ = make(tmp_path)
    source, _ = replay_inputs(inputs / 'rec')
    private = 'LHR-ABCDEF01'
    cases = {
        'wrong type': ('trim', dict(source=str(source), out='clips/c.zip', start='0', end=1.),
                       'Invalid arguments. start: must be a number. Check the tool schema.'),
        'missing': ('trim', dict(source=str(source)), 'Invalid arguments. Missing: out. Check the tool schema.'),
        'misspelled': ('get_section', {'report': 'r', private: 'timeline'},
                       'Invalid arguments. This tool has no argument of that name. It takes: report, section, '
                       'cursor. Missing: section. Check the tool schema.'),
        'not in the list': ('get_section', dict(report='r', section=private),
                            'Invalid arguments. section: must be one of: body_roles, loss_map, occlusion_map, '
                            'light_planes, driver_log, timeline or role_map. Check the tool schema.'),
        'out of range': ('run_report', dict(source='demo', pre_roll=-1),
                         'Invalid arguments. pre_roll: must be 0 or more. Check the tool schema.'),
        'unknown tool': (private, {},
                         'Unknown tool. This server has: preflight, run_report, job_status, cancel_job, '
                         'get_findings, get_section, timeline, suggest_clips, trim, catalog_list, catalog_show, '
                         'catalog_add, compare_sessions, disk_inventory, ab_compare, radio_summary. '
                         'Check the tool schema.'),
        'not a finite number': ('run_report', dict(source='demo', post_roll=float('inf')),
                                'Invalid arguments. post_roll: must be a finite number. Check the tool schema.'),
        'empty list': ('disk_inventory', dict(folders=[]),
                       'Invalid arguments. folders: needs at least 1 item. Check the tool schema.'),
        'wrong item': ('disk_inventory', dict(folders=[7]),
                       'Invalid arguments. folders: each item must be text. Check the tool schema.'),
        'two at once': ('trim', dict(source=7, out='clips/c.zip', active_only=private),
                        'Invalid arguments. source: must be text. active_only: must be true or false. '
                        'Check the tool schema.'),
    }
    messages = ask(server, *((tool, args) for tool, args, _ in cases.values()))
    assert dict(zip(cases, messages)) == {label: text for label, (_, _, text) in cases.items()}
    assert not any(private in message for message in messages)


def test_sdk_refusals_without_details_keep_the_plain_sentence():
    assert mcp_help.argument_error('trim', {'trim': SimpleNamespace(model_fields={})}, ValueError('LHR-ABCDEF01')) \
        == 'Unknown tool or invalid arguments. Check the tool schema.'


# A folder that is not there

def test_inventory_tells_missing_file_and_link_apart(tmp_path, junctions):
    server, inputs, _ = make(tmp_path)
    (inputs / 'notes.txt').write_text('x')
    assert ask(server, *(('disk_inventory', dict(folders=[str(inputs / name)]))
                         for name in ('gone', 'gone/deeper', 'notes.txt'))) == [
        'Folder not found. Choose an existing local folder.'] * 2 + [
        'That is a file. Choose the folder that holds it.']
    target = tmp_path / 'elsewhere'
    target.mkdir()
    link = junctions(target, tmp_path / 'link')
    dangling = junctions(tmp_path / 'never there', tmp_path / 'dangling') if os.name != 'nt' else link
    for root in (link, link / 'below', dangling):
        with pytest.raises(replay.InputError, match='without symlinks or junctions'):
            list(inventory.files([root]))


# One inventory pass, shared and stoppable

class Hashing:
    """Stands in for reading large files: each hash waits for the test, and stops when the pass is cancelled."""
    def __init__(self, monkeypatch):
        self.real = inventory.extract.sha256
        self.gate = threading.Event()
        self.started = threading.Event()
        self.lock = threading.Lock()
        self.active = self.peak = 0
        self.hashed = []
        monkeypatch.setattr(inventory.extract, 'sha256', self)

    def __call__(self, path, cancel=None):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        self.started.set()
        try:
            while not self.gate.wait(.01):
                replay.check_cancel(cancel)
            self.hashed.append(path.name)
            return self.real(path, cancel)
        finally:
            with self.lock:
                self.active -= 1


class Clock:
    now = 0.

    def __call__(self):
        return self.now


@pytest.fixture
def shared(tmp_path, monkeypatch):
    from walkthrough import mcp_server as adapter

    clock = Clock()
    scans = mcp_help.Scans(adapter._inventory, clock)
    server, inputs, _ = make(tmp_path, scans=scans)
    for folder in ('a', 'b'):
        (inputs / folder).mkdir()
        for i in range(3):
            (inputs / folder / f'rec{i}.lhraw').write_bytes(b'x' * (i + 1))
    yield SimpleNamespace(server=server, scans=scans, clock=clock, hashing=Hashing(monkeypatch),
                          a=dict(folders=[str(inputs / 'a')]), b=dict(folders=[str(inputs / 'b')]))
    scans.close()


async def until(condition):
    for _ in range(6000):
        if condition():
            return
        await asyncio.sleep(.01)
    pytest.fail('The inventory never got there')


class Request:
    """One client request, cancelled the way the SDK cancels it: through its own cancel scope."""
    def __init__(self, server, args):
        self.server, self.args = server, args
        self.scope = self.result = None

    async def __call__(self):
        with anyio.CancelScope() as self.scope:
            self.result = answer(await self.server.call_tool('disk_inventory', self.args))


def test_cancelled_request_stops_the_pass(shared):
    request = Request(shared.server, shared.a)

    async def run():
        async with anyio.create_task_group() as group:
            group.start_soon(request)
            await until(shared.hashing.started.is_set)
            item, = shared.scans.passes.values()
            request.scope.cancel()
        # The group ends only when the request has returned: it did not wait for the files.
        await until(item.done.is_set)
        return item

    item = asyncio.run(run())
    assert request.result is None and request.scope.cancelled_caught
    assert item.stop.is_set() and not shared.hashing.hashed and not shared.scans.passes
    # Nothing of the stopped pass is kept: the next request reads the files.
    shared.hashing.gate.set()
    assert ask(shared.server, ('disk_inventory', shared.a))[0]['listed_bytes'] == 6
    assert sorted(shared.hashing.hashed) == ['rec0.lhraw', 'rec1.lhraw', 'rec2.lhraw']


def test_repeated_requests_share_one_pass_and_its_result(shared):
    requests = [Request(shared.server, shared.a) for _ in range(3)]

    async def together():
        async with anyio.create_task_group() as group:
            for request in requests:
                group.start_soon(request)
            await until(lambda: [item.waiting for item in shared.scans.passes.values()] == [3])
            # One of the three gives up. The pass goes on for the other two.
            requests[0].scope.cancel()
            await until(lambda: [item.waiting for item in shared.scans.passes.values()] == [2])
            shared.hashing.gate.set()

    asyncio.run(together())
    gone, first, second = (request.result for request in requests)
    assert gone is None
    assert first == second and first['listed_bytes'] == 6 and len(first['files']) == 3
    assert shared.hashing.peak == 1 and len(shared.hashing.hashed) == 3
    # Asked again within a minute: the same answer, no file read. Later: a fresh pass.
    shared.clock.now = 59
    assert ask(shared.server, ('disk_inventory', shared.a)) == [first] and len(shared.hashing.hashed) == 3
    shared.clock.now = 61
    assert ask(shared.server, ('disk_inventory', shared.a)) == [first] and len(shared.hashing.hashed) == 6


def test_slow_pass_answers_in_time_and_goes_on_for_the_next_call(shared):
    shared.scans.budget = 0
    assert ask(shared.server, ('disk_inventory', shared.a), ('disk_inventory', shared.a)) == [
        'The inventory is still reading files. Call disk_inventory again within a minute, with the '
        'same folders, to wait for the result, or choose a smaller folder.'] * 2
    item, = shared.scans.passes.values()
    assert not item.done.is_set() and not item.stop.is_set() and shared.hashing.peak == 1
    shared.scans.budget = 45
    shared.hashing.gate.set()
    assert ask(shared.server, ('disk_inventory', shared.a))[0]['listed_bytes'] == 6
    assert len(shared.hashing.hashed) == 3


def test_pass_nobody_asks_about_stops_by_itself(shared):
    shared.scans.budget = 0
    assert 'still reading' in ask(shared.server, ('disk_inventory', shared.a))[0]
    item, = shared.scans.passes.values()
    shared.clock.now = 59
    assert not item.done.wait(.3)
    shared.clock.now = 61
    assert item.done.wait(60) and not shared.hashing.hashed and not shared.scans.passes


def test_other_folders_wait_their_turn_and_closing_stops_everything(shared):
    async def run():
        tasks = [asyncio.ensure_future(shared.server.call_tool('disk_inventory', args)) for args in (shared.a, shared.b)]
        await until(lambda: len(shared.scans.passes) == 2 and shared.hashing.started.is_set())
        await asyncio.sleep(.2)
        assert shared.hashing.peak == 1
        shared.scans.close()
        return [answer(result) for result in await asyncio.gather(*tasks)]

    assert asyncio.run(run()) == ['The inventory was stopped before it finished. Call disk_inventory again to '
                                  'start it.'] * 2
    assert shared.hashing.peak == 1 and not shared.hashing.hashed


def test_failed_pass_is_not_kept(shared, tmp_path):
    shared.hashing.gate.set()
    late = dict(folders=[str(tmp_path / 'in' / 'late')])
    assert ask(shared.server, ('disk_inventory', late)) == ['Folder not found. Choose an existing local folder.']
    (tmp_path / 'in' / 'late').mkdir()
    assert ask(shared.server, ('disk_inventory', late))[0]['files'] == []


@pytest.mark.parametrize('anonymous', [True, False])
def test_inventory_sees_a_file_removed_or_added_since_the_last_call(tmp_path, anonymous):
    from walkthrough import mcp_server as adapter

    inputs = tmp_path / 'in'
    inputs.mkdir()
    for i in range(3):
        (inputs / f'rec{i}.lhraw').write_bytes(b'x' * (i + 1))
    paths = adapter.Paths(SimpleNamespace(output_root=tmp_path / 'out', root=[inputs], lhtool=None))
    server = adapter._server(paths, anonymous, None)

    def listed():
        result = asyncio.run(server.call_tool('disk_inventory', dict(folders=[str(inputs)])))
        assert not result.is_error, result.content[0].text
        return json.loads(result.content[0].text)['data']['listed_bytes']

    assert listed() == 6
    (inputs / 'rec1.lhraw').unlink()
    assert listed() == 4
    (inputs / 'rec9.lhraw').write_bytes(b'y' * 100)
    assert listed() == 104


def test_kept_result_is_read_again_only_when_the_folder_changed():
    read, state = [], ['a']
    scans = mcp_help.Scans(lambda roots, cancel: read.append(roots) or [len(read)], listing=lambda roots: list(state))
    assert [scans.rows(['x']), scans.rows(['x'])] == [[1], [1]]
    state[0] = 'b'
    assert scans.rows(['x']) == [2] and len(read) == 2


def test_waiting_text_names_the_deadline():
    assert 'within a minute' in mcp_help.STILL_RUNNING and mcp_help.Scans.unwatched == 60
