"""A report of a cut-off recording says so by itself: in its data, the library and comparisons.
All names, times and samples here are invented."""

from html import escape
import json
import shutil

import pytest

from test_cutoff_recording import SECRET, crash, run  # noqa: F401 (crash is a fixture)
from walkthrough import anonymize, catalog, cli, compare, findings, inventory, replay, trim

BETA_11_ENTRY = {'capture_time', 'duration_s', 'map_mismatch', 'devices', 'copies', 'confirmed_roles'}
BETA_11_COPY = {'source', 'map_source', 'map_sha256', 'build', 'map_invalid', 'map_invalid_reason', 'report',
                'worst_intervals'}


@pytest.fixture
def reports(crash, tmp_path, capsys):
    """Reports of the same session: cut off (private and anonymous) and complete."""
    source, tool, scratch, _, packed = crash
    assert run(source, tool, tmp_path / 'cut', scratch) == 0
    assert run(source, tool, tmp_path / 'shared', scratch, '--anonymize') == 0
    whole = source.with_name('recording-whole.lhraw')
    whole.write_bytes(packed)
    assert run(whole, tool, tmp_path / 'whole', scratch) == 0
    capsys.readouterr()
    return source, whole, tmp_path


def test_report_data_carries_the_flag(reports):
    _, _, folder = reports
    for name, cut in (('cut', True), ('shared', True), ('whole', False)):
        body = json.loads((folder / name / 'body_roles.json').read_bytes())
        assert body.get('cut_off', False) is cut and ('cut_off' in body) == cut
        # Only that one file has it, and the set still passes every check of its stamps and run.
        others = [json.loads(path.read_bytes()) for path in (folder / name).glob('*.json') if path.stem != 'body_roles']
        assert others and not any('cut_off' in data for data in others)
        assert inventory.report_set(folder / name, stamps=True)[0].get('cut_off', False) is cut
        assert (folder / name / 'index.html').read_text(encoding='utf-8').count(escape(replay.CUT_OFF_NOTE)) == cut


def test_index_keeps_the_notice_when_a_report_is_anonymized_or_rewritten(reports):
    _, _, folder = reports
    for name, cut in (('cut', 1), ('whole', 0)):
        copy = folder / f'{name}-copy'
        shutil.copytree(folder / name, copy)
        anonymize.apply(copy, {}, shared_recording='Shared session')  # as Share and the MCP reads do
        page = (copy / 'index.html').read_text(encoding='utf-8')
        assert page.count(escape(replay.CUT_OFF_NOTE)) == cut and SECRET not in page
        assert json.loads((copy / 'body_roles.json').read_bytes()).get('cut_off', False) is bool(cut)
        # Said once, also when the caller passes the note as well.
        findings.write_index(copy / 'index.html', 'Shared session', recording_note=replay.CUT_OFF_NOTE if cut else None)
        assert (copy / 'index.html').read_text(encoding='utf-8').count(escape(replay.CUT_OFF_NOTE)) == cut


def test_comparison_names_the_side_that_was_cut_off(reports, capsys):
    _, _, folder = reports
    cut, whole = (inventory.report_set(folder / name) for name in ('cut', 'whole'))
    device = next(iter(cut[0]['devices']))
    pair = [f'A:{device}=B:{device}']
    sentence = ('Recording {} was cut off, probably because SteamVR closed while it was being saved. '
                'The comparison uses the part that is there.')
    assert compare.analyze(cut, whole, pair)['warnings'] == [sentence.format('A')]
    assert compare.analyze(whole, cut, pair)['warnings'] == [sentence.format('B')]
    assert compare.analyze(cut, cut, pair)['warnings'] == [sentence.format('A'), sentence.format('B')]
    assert compare.analyze(whole, whole, pair)['warnings'] == []
    # The command, from two report folders: it never reads the recordings, and still says it. The files have it too.
    out = folder / 'comparison'
    assert cli.main(['compare', str(folder / 'whole'), str(folder / 'cut'), '--map', pair[0], '--out', str(out)]) == 0
    assert f'Warning: {sentence.format("B")}' in capsys.readouterr().err.splitlines()
    assert json.loads((out / 'compare.json').read_bytes())['warnings'] == [sentence.format('B')]
    assert escape(sentence.format('B')) in (out / 'compare.html').read_text(encoding='utf-8')


def test_library_says_it_without_storing_it(reports, capsys):
    source, whole, folder = reports
    library = folder / 'library'
    cut_key, _, _ = catalog.add(library, source, report_dir=folder / 'cut')
    whole_key, _, _ = catalog.add(library, whole, report_dir=folder / 'whole')
    # Nothing new is stored: the library file is one that beta 11 still reads.
    stored = json.loads((library / 'sessions.json').read_bytes())
    for entry in stored['sessions'].values():
        assert entry.keys() <= BETA_11_ENTRY and all(copy.keys() <= BETA_11_COPY for copy in entry['copies'])
    entries = catalog.read(library)
    assert catalog.status(cut_key, entries[cut_key])['cut_off'] is True
    assert 'cut_off' not in catalog.status(whole_key, entries[whole_key])
    rows = {row['session']: row for row in json.loads(catalog.summary(entries))}
    numbers = {key: number for number, key in enumerate(entries, 1)}
    assert rows[numbers[cut_key]]['cut_off'] is True and 'cut_off' not in rows[numbers[whole_key]]
    capsys.readouterr()
    assert cli.main(['catalog', '--catalog', str(library), 'list']) == 0
    lines = {line[:12]: line for line in capsys.readouterr().out.splitlines()}
    assert lines[cut_key[:12]].endswith(' CUT OFF') and 'CUT OFF' not in lines[whole_key[:12]]
    assert cli.main(['catalog', '--catalog', str(library), 'show', cut_key]) == 0
    assert json.loads(capsys.readouterr().out)[cut_key]['cut_off'] is True
    assert cli.main(['catalog', '--catalog', str(library), 'add', str(source), '--report', str(folder / 'cut')]) == 0
    assert replay.CUT_OFF_CARD in capsys.readouterr().out.splitlines()
    # A report that no longer verifies proves nothing about its recording.
    (folder / 'cut' / 'loss_map.json').write_text('{}')
    assert 'cut_off' not in catalog.status(cut_key, entries[cut_key])


def test_library_card_says_it(reports, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from types import SimpleNamespace
    from walkthrough.app import theme, tips
    from walkthrough.app.sessions import Sessions

    source, whole, folder = reports
    library = folder / 'library'
    cut_key, _, _ = catalog.add(library, source, report_dir=folder / 'cut')
    whole_key, _, _ = catalog.add(library, whole, report_dir=folder / 'whole')
    panel = Sessions(library)
    panel.refresh()
    assert panel.states[cut_key].get('cut_off') is True and 'cut_off' not in panel.states[whole_key]
    drawn = []
    colored = tips.colored
    monkeypatch.setattr(tips, 'colored', lambda color, label: drawn.append(label) or colored(color, label))
    context = imgui.create_context()
    try:
        io = imgui.get_io()
        io.set_ini_filename('')
        io.display_size = 1000, 700
        theme.apply()
        theme.load_fonts()
        io.fonts.get_tex_data_as_rgba32()
        for _ in range(3):
            imgui.new_frame()
            imgui.set_next_window_size(io.display_size)
            imgui.set_next_window_pos((0, 0))
            imgui.begin('library cut-off test')
            panel.library(SimpleNamespace(busy=False))
            imgui.end()
            imgui.render()
    finally:
        imgui.destroy_context(context)
    assert drawn.count(replay.CUT_OFF_CARD) == 3  # one card of two, in each of three frames
    assert 'SteamVR' not in replay.CUT_OFF_CARD and 'LHR-' not in replay.CUT_OFF_CARD


CAUSE = ' This recording was cut off, probably because SteamVR closed while it was being saved.'
INSIDE = ' Choose a range inside the part that is there.'


@pytest.mark.parametrize('validate', [False, True])
def test_range_past_the_cut_fails_early_and_says_why(crash, tmp_path, monkeypatch, validate):
    source, tool, scratch, kept, packed = crash
    last = (kept - 1) / 10
    stages = []
    replays = []
    replayed = replay.run
    monkeypatch.setattr(replay, 'run', lambda *args, **kwargs: replays.append(True) or replayed(*args, **kwargs))

    def cut(start, end):
        stages.clear()
        trim.trim(source, tmp_path / 'late.zip', start=start, end=end, no_validate=not validate, lhtool=tool,
                  scratch_dir=scratch, no_cache=True, progress=lambda label, _: stages.append(label),
                  announce=stages.append)

    for start, end, which in ((last - 1, last + 1, 'End'), (last + .05, last + 3, 'Start'), (last + 2, last + 5, 'Start')):
        with pytest.raises(ValueError) as refused:
            cut(start, end)
        assert str(refused.value) == f'{which} exceeds the recording duration ({last:.6f} s).{CAUSE}{INSIDE}'
        assert not replays and not (tmp_path / 'late.zip').exists()  # refused before any replay
        assert replay.CUT_OFF_NOTE not in stages  # the refusal has said it
    # A complete recording keeps the short text. Its start can be too late as well.
    source.write_bytes(packed)
    for start, end, which in ((59.9, 61.9, 'End'), (62., 63., 'Start')):
        with pytest.raises(ValueError) as refused:
            cut(start, end)
        assert str(refused.value) == f'{which} exceeds the recording duration (60.900000 s).'
        assert not replays
    # A range between two samples is inside the recording: that text stays.
    with pytest.raises(ValueError, match='No recording samples in this interval.'):
        trim.trim(source, tmp_path / 'late.zip', start=1.01, end=1.05, no_validate=True, scratch_dir=scratch)
    assert not (tmp_path / 'late.zip').exists()
