"""walkthrough radio report | suggest | import | watch | clear."""

from datetime import datetime
import json
from pathlib import Path
import re
import zipfile

import pytest

from radio_fixture import A, B, C, D, TELEMETRY


LINES = TELEMETRY.splitlines(keepends=True)


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli

    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    (tmp_path / 'local').mkdir()
    return cli


def openhouse_log(tmp_path, text=TELEMETRY):
    folder = tmp_path / 'local' / 'openhouse' / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'openhouse.txt').write_text(text)
    return folder / 'openhouse.txt'


def test_report_without_doorman_rows(cli, tmp_path, capsys):
    log = tmp_path / 'empty.txt'
    log.write_text('unrelated\n')
    out = tmp_path / 'out'
    assert cli.main(['radio', 'report', str(log), '--out', str(out)]) == 0
    assert 'No Doorman channel rows in these logs' in capsys.readouterr().out
    html = (out / 'radio_history.html').read_text(encoding='utf-8')
    assert 'No Doorman channel rows in these logs' in html and 'Older and stock openhouse logs have none' in html
    json.loads((out / 'radio_history.json').read_bytes())


def test_radio_report_default_logs_updates_the_history(cli, tmp_path, capsys):
    from walkthrough import radio_history

    openhouse_log(tmp_path)
    out = tmp_path / 'out'
    assert cli.main(['radio', 'report', '--out', str(out)]) == 0
    assert 'Added 10 readings; the history covers 2026-01-05' in capsys.readouterr().out
    assert A in (out / 'radio_history.html').read_text(encoding='utf-8')
    assert len(radio_history.load_history()) == 10
    assert cli.main(['radio', 'suggest', '--dongle', B]) == 0
    output = capsys.readouterr().out
    assert 'Added 0 readings' in output and B in output and A not in output


def test_radio_import_gap_zip_and_repeat(cli, tmp_path, capsys):
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    previous = tmp_path / 'openhouse.previous.txt'
    previous.write_text(TELEMETRY.replace('01-06', '01-09').replace('01-05', '01-08'))
    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'w') as archive:
        archive.writestr('logs/openhouse.txt', TELEMETRY)
    for path in (log, previous):
        assert cli.main(['radio', 'import', str(path)]) == 0
    output = capsys.readouterr().out
    assert output.count('Added 10 readings; the history covers') == 2
    assert 'No readings between 2026-01-06 06:00 and 2026-01-08 19:59' in output
    assert 'Either SteamVR was off, or a session was not captured (openhouse keeps only its last two logs).' in output
    assert cli.main(['radio', 'import', str(report), str(log)]) == 0
    assert 'Added 0 readings' in capsys.readouterr().out


def test_radio_no_history(cli, tmp_path, capsys):
    out = tmp_path / 'out'
    assert cli.main(['radio', 'report', '--out', str(out)]) == 0
    assert 'no radio history' in capsys.readouterr().out.lower()
    assert 'No Doorman channel rows in these logs' in (out / 'radio_history.html').read_text(encoding='utf-8')
    assert cli.main(['radio', 'suggest']) == 0
    output = capsys.readouterr().out
    assert 'no radio history' in output.lower() and 'No Doorman channel rows' in output


def test_radio_since_and_bins_with_explicit_sources(cli, tmp_path):
    from walkthrough import radio_history

    log = tmp_path / 'saved.txt'
    log.write_text(TELEMETRY + LINES[4].replace('01-05', '01-11'))
    out = tmp_path / 'out'
    assert cli.main(['radio', 'report', str(log), '--since', '2026-01-06', '--bin-minutes', '10',
                     '--out', str(out)]) == 0
    assert not radio_history.history_path().exists()
    html = (out / 'radio_history.html').read_text(encoding='utf-8')
    assert '2026-01-06' in html.split('Timeline')[1] and '2026-01-11' in html
    assert B in html and C not in html and '8.90%' not in html
    data = json.loads((out / 'radio_history.json').read_bytes())
    assert [grid['bin_minutes'] for grid in data['timeline']] == [10]


def test_radio_suggest_defaults_to_recent_receivers(cli, tmp_path, capsys):
    log = tmp_path / 'saved.txt'
    old = LINES[1].replace('2026-01-05', '2025-12-05').replace(A, D)
    log.write_text(old + TELEMETRY)
    assert cli.main(['radio', 'suggest', str(log)]) == 0
    table = capsys.readouterr().out
    assert all(serial in table for serial in (A, B, C)) and D not in table and 'doormanChannels' not in table
    assert 'Too little data for a day suggestion yet' in table


def suggest_log(tmp_path, count=25):
    log = tmp_path / 'saved.txt'
    row = LINES[1].replace('2449=off', '2429=0')
    log.write_text(''.join(row.replace('19:59:45', f'{hour}:{minute:02}:11')
                           for hour in (12, 21) for minute in range(count)))
    settings = tmp_path / 'settings.json'
    rule = {'mode': 'whitelist', 'channels': [2404, 2409, 2414, 2424, 2449]}
    settings.write_text(json.dumps({'doormanChannels': {'dongles': {A: rule}}}))
    return log, settings


def test_suggest_prints_exact_serials_for_pasting(cli, tmp_path, capsys):
    from walkthrough import radio_history

    log, settings = suggest_log(tmp_path)
    assert cli.main(['radio', 'suggest', str(log), '--settings', str(settings), '--exclude', '2424']) == 0
    assert not radio_history.history_path().exists()
    output = capsys.readouterr().out
    assert output.isascii()
    table, blocks = output.split('The settings below contain your receiver serials. '
                                 'Paste them into your own settings; do not post them.')
    assert 'Estimated failed radio exchanges' in table
    assert A in table and '5.33%' in table
    assert blocks.count(f'"{A}"') == 2
    for _ in range(2):
        block, end = json.JSONDecoder().raw_decode(blocks[blocks.index('{'):])
        channels = block['doormanChannels']['dongles'][A]['channels']
        assert 2429 in channels and 2424 not in channels
        blocks = blocks[blocks.index('{') + end:]


def test_suggest_with_too_little_data_says_so_instead_of_suggesting(cli, tmp_path, capsys):
    log, settings = suggest_log(tmp_path, count=3)
    assert cli.main(['radio', 'suggest', str(log), '--settings', str(settings), '--exclude', '2424']) == 0
    output = capsys.readouterr().out
    assert output.count('Too little data for a') == 2 and 'doormanChannels' not in output


PRIVATE = re.compile(r'OHDG-|DEADBEEF|20\d\d-\d\d-\d\d|\d\d:\d\d:\d\d|[A-Za-z]:\\|/tmp/|pytest-of')


def test_anonymous_cli_output_has_no_serials_dates_or_paths(cli, tmp_path, capsys):
    openhouse_log(tmp_path)
    log, settings = suggest_log(tmp_path)
    previous = tmp_path / 'openhouse.previous.txt'
    previous.write_text(TELEMETRY.replace('01-06', '01-09').replace('01-05', '01-08'))
    out = tmp_path / 'out'
    commands = [['import', str(log), '--anonymize'], ['import', str(previous), '--anonymize'],
                ['report', '--out', str(out), '--anonymize'],
                ['suggest', '--settings', str(settings), '--exclude', '2424', '--anonymize'],
                ['suggest', str(log), '--settings', str(settings), '--exclude', '2424', '--anonymize'],
                ['report', str(tmp_path / 'missing.txt'), '--out', str(tmp_path / 'o2'), '--anonymize'],
                ['import', str(tmp_path / 'bad.zip'), '--anonymize']]
    (tmp_path / 'bad.zip').write_bytes(b'not a zip')
    codes = [cli.main(['radio', *command]) for command in commands]
    assert codes == [0, 0, 0, 0, 0, 1, 1]
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert not PRIVATE.search(text), PRIVATE.search(text)
    assert 'Receiver A' in text and 'Run without --anonymize to see them' in text
    assert 'Too little data for an evening suggestion yet' in text
    assert 'No readings before the newest logs' in text
    for path in out.iterdir():
        content = path.read_text(encoding='utf-8')
        assert not PRIVATE.search(content) and 'Day 1' in content


def test_radio_watch_options(cli, tmp_path, monkeypatch, capsys):
    from walkthrough import radio_history

    calls = []
    monkeypatch.setattr(radio_history, 'watch', lambda *args: calls.append(args) or 4)
    monkeypatch.setattr(
        radio_history, 'watch_history', lambda log, **kwargs: calls.append((log, kwargs['seconds'])) or 3)
    output = tmp_path / 'watch.JsOnL'
    log = tmp_path / 'copy.txt'
    log.write_text('')
    assert cli.main(['radio', 'watch', '--minutes', '1.5', '-o', str(output), '--log', str(log)]) == 0
    assert cli.main(['radio', 'watch', '--hours', '2', '-o', str(output), '--label', 'test']) == 0
    assert cli.main(['radio', 'watch']) == 0
    default = tmp_path / 'local' / 'openhouse' / 'logs' / 'openhouse.txt'
    assert calls == [(log, output, 90, 'room'), (default, output, 7200, 'test'), (default, None)]
    assert 'Saved 3 new readings to the radio history.' in capsys.readouterr().out


@pytest.mark.parametrize('args', [['--minutes', '1', '-o', 'watch.txt'], ['--hours', '0'], ['-o', 'w.jsonl'],
                                  ['--minutes', 'nan']])
def test_radio_watch_rejects_bad_options_before_start(cli, tmp_path, monkeypatch, capsys, args):
    from walkthrough import radio_history

    monkeypatch.setattr(radio_history, 'watch', lambda *args: pytest.fail('watch started'))
    monkeypatch.setattr(radio_history, 'watch_history', lambda *args, **kwargs: pytest.fail('watch started'))
    monkeypatch.chdir(tmp_path)
    assert cli.main(['radio', 'watch', *args]) == 1
    result = capsys.readouterr()
    assert not result.out and len(result.err.splitlines()) == 1 and result.err.startswith('walkthrough: ')


def test_radio_clear_needs_yes(cli, tmp_path, capsys):
    from walkthrough import radio_history

    openhouse_log(tmp_path)
    assert cli.main(['radio', 'import', str(openhouse_log(tmp_path))]) == 0
    assert cli.main(['radio', 'clear']) == 1
    assert 'Add --yes' in capsys.readouterr().err and radio_history.history_path().exists()
    assert cli.main(['radio', 'clear', '--yes']) == 0
    assert not radio_history.history_path().exists()
    assert cli.main(['radio', 'clear', '--yes']) == 0
    assert 'There is no radio history.' in capsys.readouterr().out


def test_damaged_history_is_a_one_line_error(cli, tmp_path, capsys):
    from walkthrough import radio_history

    history = radio_history.history_path()
    history.parent.mkdir(parents=True)
    history.write_text('damaged\n')
    for anonymous in ([], ['--anonymize']):
        assert cli.main(['radio', 'report', '--out', str(tmp_path / f'o{len(anonymous)}'), *anonymous]) == 1
        error, = capsys.readouterr().err.splitlines()
        assert error == f'walkthrough: {radio_history.DAMAGED}'


@pytest.mark.parametrize('rule', [None, {'mode': 1}, {'channels': [True]}])
def test_radio_settings_error_hides_receiver_key(cli, tmp_path, capsys, rule):
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    settings = tmp_path / 'settings.json'
    settings.write_text(json.dumps({'doormanChannels': {'dongles': {A: rule}}}))
    assert cli.main(['radio', 'suggest', str(log), '--settings', str(settings)]) == 1
    error = capsys.readouterr().err
    assert A not in error and str(tmp_path) not in error and 'a dongle rule' in error


def test_radio_errors_are_one_line(cli, tmp_path, capsys):
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    for args in (['import', str(tmp_path / 'missing.txt')],
                 ['suggest', str(log), '--settings', str(tmp_path / 'missing.json')],
                 ['suggest', str(log), '--settings', str(log)], ['suggest', str(log), '--exclude', '9999'],
                 ['suggest', str(log), '--morning', '20:01'],
                 ['watch', '--hours', '0', '-o', str(tmp_path / 'unused.jsonl')]):
        assert cli.main(['radio', *args]) == 1
        error = capsys.readouterr().err.splitlines()
        assert len(error) == 1 and error[0].startswith('walkthrough: ') and error[0].isascii()


@pytest.mark.parametrize('args', [
    ['report', '--since', '2026-02-30', '--out', 'unused'], ['report', '--bin-minutes', '3', '--out', 'unused'],
    ['suggest', '--evening', '25:00'], ['suggest', '--morning', '6:30'],
])
def test_radio_argparse_rejects_bad_dates_and_times(cli, args):
    with pytest.raises(SystemExit) as error:
        cli.main(['radio', *args])
    assert error.value.code == 2


def test_too_many_receivers_for_a_split_is_an_answer_not_an_error(cli, tmp_path, capsys):
    log = tmp_path / 'log.txt'
    serials = ('OHDG-00000000', 'OHDG-11223344', 'OHDG-1A2B3C4D', 'OHDG-ABCDEF01')
    log.write_text(''.join(LINES[1].replace(A, serial) for serial in serials))
    for extra in ([], ['--anonymize']):
        assert cli.main(['radio', 'suggest', str(log), *extra]) == 0
        output = capsys.readouterr().out
        assert '4 receivers need 20 separate channels for a split, but only 16 are available' in output
        if extra:
            assert 'OHDG-' not in output


def test_every_estimate_says_how_many_channels_were_measured(cli, tmp_path, capsys):
    log, settings = suggest_log(tmp_path)
    assert cli.main(['radio', 'suggest', str(log), '--settings', str(settings), '--exclude', '2424']) == 0
    output = capsys.readouterr().out
    assert 'of 5 channels measured)' in output
    out = tmp_path / 'page'
    assert cli.main(['radio', 'report', str(log), '--out', str(out), '--anonymize']) == 0
    html = (out / 'radio_history.html').read_text(encoding='utf-8')
    data = json.loads((out / 'radio_history.json').read_bytes())
    assert 'Suggested channels' in html and 'of 5 channels measured)' in html and 'OHDG-' not in html
    assert 'of 5 channels measured)' in data['split']['day']['receivers']['Receiver A']['current_estimate']


def hand_split(serials=(A, B)):
    """A day split in which the first receiver's own estimate gets worse and the second gains more."""
    first, second = serials
    day = {first: dict(current=[2404, 2409, 2414, 2424, 2449], current_pct=1.0, current_measured=3,
                       observed_pct=1.2, windows=40, proposed=[2419, 2429, 2434, 2439, 2444], proposed_pct=2.5,
                       proposed_measured=3),
           second: dict(current=[2419, 2429, 2434, 2439, 2444], current_pct=9.0, current_measured=3,
                        observed_pct=8.0, windows=40, proposed=[2404, 2409, 2414, 2424, 2449], proposed_pct=1.0,
                        proposed_measured=3)}
    current = {serial: row['current'] for serial, row in day.items()}
    return dict(reasons=dict(day=None, evening='No readings in this period.'), day=day, evening={}, current=current)


def test_split_says_in_words_when_a_receiver_gets_worse(cli):
    from datetime import time
    from walkthrough import radio_cli, radio_page

    split = hand_split()
    text = '\n'.join(radio_cli.suggestion_lines(split, {A: 'Receiver A', B: 'Receiver B'}, time(6), time(20)))
    assert 'Receiver A gets worse: its estimated loss goes from 1.00% to 2.50%' in text
    assert 'Receiver B gets worse' not in text
    assert 'best three channels of each home' in text
    page = radio_page.split_section(radio_page.split_details(split, {A: 'Receiver A', B: 'Receiver B'}), None,
                                    time(6), time(20))
    assert 'Receiver A gets worse: its estimated loss goes from 1.00% to 2.50%' in page


def test_split_never_shows_a_serial_its_names_lack(cli):
    from datetime import time
    from walkthrough import radio_cli, radio_page

    names = {A: 'Receiver A'}  # anonymous names for the readings; B came from the settings file only
    details = radio_page.split_details(hand_split(), names)
    shown = json.dumps(details) + radio_page.split_section(details, None, time(6), time(20))
    shown += '\n'.join(radio_cli.suggestion_lines(hand_split(), names, time(6), time(20)))
    assert B not in shown and 'Receiver A' in shown


def test_split_notes_follow_the_scoring_mode_and_the_measured_total(cli):
    from datetime import time
    from walkthrough import radio_cli, radio_page

    # One receiver whose best channels are excluded: its only possible move raises its loss, so the total
    # rises too. The note gives the measured change and claims nothing else.
    split = hand_split()
    del split['day'][B]
    split['day'][A]['proposed_pct'] = 7.0
    split['current'] = {A: split['current'][A]}
    names = {A: 'Receiver A'}
    text = '\n'.join(radio_cli.suggestion_lines(split, names, time(6), time(20)))
    page = radio_page.split_section(radio_page.split_details(split, names), None, time(6), time(20))
    for shown in (text, page):
        assert 'Receiver A gets worse: its estimated loss goes from 1.00% to 7.00%' in shown
        assert 'estimated total over these receivers goes from 1.00% to 7.00%' in shown
        assert 'lowers' not in shown
    # With manual channels locked, every channel of a home counts, not the best three.
    split['locked'] = True
    text = '\n'.join(radio_cli.suggestion_lines(split, names, time(6), time(20)))
    page = radio_page.split_section(radio_page.split_details(split, names), None, time(6), time(20))
    for shown in (text, page):
        assert 'all five channels of each home' in shown and 'best three' not in shown
