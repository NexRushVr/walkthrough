"""Command-line and analysis defects found in the beta 11 bug hunt, one test group per defect."""

import os
from pathlib import Path

import pytest

from fixtures import make_capture


@pytest.fixture
def command(tmp_path, monkeypatch, capsys):
    """Run the command line in this process with its own temporary and profile folders. -> (code, out, err)"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli, replay

    scratch = tmp_path / 'temp'
    scratch.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(scratch))
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(scratch))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'unused-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'unused-local'))

    def run(*arguments):
        capsys.readouterr()
        try:
            code = cli.main([str(a) for a in arguments])
        except SystemExit as stop:
            code = stop.code
        streams = capsys.readouterr()
        return code, streams.out, streams.err

    return run


def two_reports(tmp_path):
    """Two report zips of 90 seconds each, in one folder, and the replay stand-in."""
    first, tool = make_capture.make(tmp_path / 'a', seconds=90.)
    second, _ = make_capture.make(tmp_path / 'b', seconds=90.)
    return make_capture.report_zip(first), make_capture.report_zip(second), tool


# Compare: the output folder is checked before the replays.

def test_compare_refuses_an_output_beside_recordings_before_replaying(command, tmp_path, monkeypatch):
    first, second, tool = two_reports(tmp_path)
    monkeypatch.chdir(first.parent)  # the default --out "comparison" then sits beside a report zip
    code, _, err = command('compare', first.name, second, '--lhtool', tool, '--confirm-role', 'head', '--no-cache')
    assert code == 1 and 'Location conflict with a recording folder' in err
    assert 'Replaying recording' not in err


def test_compare_refuses_an_existing_output_folder_before_replaying(command, tmp_path):
    first, second, tool = two_reports(tmp_path)
    out = tmp_path / 'results' / 'comparison'
    out.mkdir(parents=True)
    code, _, err = command('compare', first, second, '--lhtool', tool, '--confirm-role', 'head', '--no-cache',
                           '--out', out)
    assert code == 1 and 'Replaying recording' not in err
    assert err.strip().splitlines()[-1] == 'walkthrough: Output already exists. Choose a new folder with --out.'
    assert 'WinError' not in err and str(out) not in err
    assert not os.listdir(out)


def test_second_compare_into_the_default_folder_says_that_it_exists(command, tmp_path, monkeypatch):
    first, second, tool = two_reports(tmp_path)
    work = tmp_path / 'work'
    work.mkdir()
    monkeypatch.chdir(work)
    arguments = ('compare', first, second, '--lhtool', tool, '--confirm-role', 'head', '--no-cache')
    code, _, err = command(*arguments)
    assert code == 0, err
    before = {path.name: path.read_bytes() for path in (work / 'comparison').iterdir()}
    assert set(before) == {'compare.json', 'compare.html'}
    # The finished comparison in the folder must not be taken for a wrong place to write.
    code, _, err = command(*arguments)
    assert code == 1 and 'Replaying recording' not in err
    assert err.strip().splitlines()[-1] == 'walkthrough: Output already exists. Choose a new folder with --out.'
    assert {path.name: path.read_bytes() for path in (work / 'comparison').iterdir()} == before


# A replay that ends normally without any pose is not "an error (exit 0)".

@pytest.mark.parametrize('anonymous', [False, True])
def test_replay_without_poses_says_so(command, tmp_path, anonymous):
    recording, tool = make_capture.make(tmp_path / 'source', rows=[])
    code, out, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', '--no-cache',
                             *(['--anonymize'] if anonymous else []))
    last = err.strip().splitlines()[-1]
    assert code == 1 and 'exit 0' not in err and 'stopped with an error' not in err
    assert last.startswith('walkthrough: The replay finished without tracking data. The recording may be too short, '
                           'or no device was tracked in it. Record for longer with the trackers in view of a base '
                           'station.')
    assert (str(tool) in last) is not anonymous and not (tmp_path / 'report').exists()


def test_app_names_a_replay_without_poses(tmp_path, monkeypatch):
    from walkthrough import replay
    from walkthrough.app import safety

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    error = replay.EmptyReplay(replay.NO_TRACKING_MESSAGE + ' Used lhtool 1.2.3 at D:\\tools\\lhtool.exe.',
                               recovery=replay.NO_TRACKING_MESSAGE)
    assert safety.failure('test', error) == replay.NO_TRACKING_MESSAGE
    assert 'matching or newer' in safety.failure('test', replay.LHToolError('other'))


# A room map saved with a byte order mark is refused before the replay, not after it.

@pytest.mark.parametrize('mark, encoding', [(b'\xef\xbb\xbf', 'utf-8'), (b'', 'utf-16')])
def test_room_map_with_a_byte_order_mark_is_refused_before_the_replay(command, tmp_path, mark, encoding):
    recording, tool = make_capture.make(tmp_path / 'source')
    room = recording.with_name('roommap.json')
    room.write_bytes(mark + room.read_text(encoding='utf-8').encode(encoding))
    code, _, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', '--no-cache')
    assert code == 1 and 'Replaying recording' not in err
    assert err.strip().splitlines()[-1] == (
        'walkthrough: The room map is not plain UTF-8 text. Save roommap.json as UTF-8 without a byte order mark '
        '(BOM), or use the roommap.json from a fresh report.')


# A mistyped --reflections or --catalog path is named before the replay.

def test_missing_reflections_file_is_named_before_the_replay(command, tmp_path):
    recording, tool = make_capture.make(tmp_path / 'source')
    code, _, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', '--no-cache',
                           '--reflections', tmp_path / 'typo.json')
    assert code == 1 and 'Replaying recording' not in err
    assert err.strip().splitlines()[-1] == ('walkthrough: Reflections file not found. '
                                            'Check the path given with --reflections.')


@pytest.mark.parametrize('made', [False, True])
def test_run_refuses_a_catalog_folder_without_a_library(command, tmp_path, made):
    recording, tool = make_capture.make(tmp_path / 'source')
    library = tmp_path / 'typo-library'
    if made:
        library.mkdir()
    code, _, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', '--no-cache',
                           '--catalog', library)
    assert code == 1 and 'Replaying recording' not in err and not (tmp_path / 'report').exists()
    assert err.strip().splitlines()[-1] == ('walkthrough: No private library in that folder. '
                                            'Check the path given with --catalog.')


def test_compare_refuses_a_catalog_folder_without_a_library_before_replaying(command, tmp_path):
    first, second, tool = two_reports(tmp_path)
    code, _, err = command('compare', first, second, '--lhtool', tool, '--confirm-role', 'head', '--no-cache',
                           '--out', tmp_path / 'results' / 'comparison', '--catalog', tmp_path / 'typo-library')
    assert code == 1 and 'Replaying recording' not in err
    assert err.strip().splitlines()[-1] == ('walkthrough: No private library in that folder. '
                                            'Check the path given with --catalog.')


def test_the_app_may_still_pass_a_library_folder_that_is_not_made_yet(command, tmp_path, monkeypatch):
    from walkthrough import cli

    recording, tool = make_capture.make(tmp_path / 'source')
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(tmp_path / 'temp'))
    result = cli.run_all(recording, tmp_path / 'report', lhtool=tool, no_cache=True,
                         placement_catalog=tmp_path / 'library-to-be')
    assert result.index.is_file()


# A shortened --anonymize hides typed text in argument errors too.

@pytest.mark.parametrize('flag', ['--anon', '--anonymiz', '--an', '--anonymize=yes'])
def test_shortened_anonymize_flag_hides_argument_text(command, tmp_path, flag):
    recording, tool = make_capture.make(tmp_path / 'source')
    code, out, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', flag,
                             tmp_path / 'PrivateName')
    assert code == 2 and 'PrivateName' not in out + err and str(tmp_path) not in out + err
    assert 'Invalid arguments. See --help for usage.' in err


def test_argument_errors_still_name_the_argument_without_the_flag(command, tmp_path):
    recording, tool = make_capture.make(tmp_path / 'source')
    code, _, err = command('run', recording, '--lhtool', tool, '--out', tmp_path / 'report', tmp_path / 'extra')
    assert code == 2 and 'unrecognized arguments' in err and 'extra' in err


# Three small text slips.

def test_short_times_never_read_1000_milliseconds_or_1_milliseconds():
    from walkthrough import verdicts

    assert verdicts.seconds(.9996) == '1 second'
    assert verdicts.seconds(.001) == '1 millisecond'
    assert verdicts.seconds(.9994) == '999 milliseconds' and verdicts.seconds(.0996) == '99.6 milliseconds'


@pytest.mark.parametrize('kind', ['missing', 'file'])
def test_disk_listing_names_a_folder_that_is_not_there(command, tmp_path, kind):
    from walkthrough import inventory

    target = tmp_path / 'no-such-folder'
    if kind == 'file':
        target.write_text('x', encoding='utf-8')
    code, _, err = command('catalog', 'disk', target)
    assert code == 1
    sentence = {'missing': inventory.MISSING, 'file': inventory.NOT_A_FOLDER}[kind]
    assert err.strip().splitlines()[-1] == f'walkthrough: {sentence}'


@pytest.mark.parametrize('validate', [True, False])
def test_trim_post_roll_stops_at_the_end_of_the_recording(command, tmp_path, validate):
    recording, tool = make_capture.make(tmp_path / 'source', seconds=90., report_step=.5)
    out = tmp_path / 'clip.zip'
    code, text, err = command('trim', recording, '--from', 30, '--to', 85, '--post-roll', 10, '--out', out,
                              '--lhtool', tool, '--no-cache', *([] if validate else ['--no-validate']))
    assert code == 0, err
    assert '[30.000000, 90.000000) s' in text and out.is_file()
    # A range that itself ends after the recording is still refused.
    code, _, err = command('trim', recording, '--from', 30, '--to', 95, '--post-roll', 10, '--out',
                           tmp_path / 'late.zip', '--lhtool', tool, '--no-cache', '--no-validate')
    assert code == 1 and 'End exceeds the recording duration (90.000000 s)' in err
    assert not (tmp_path / 'late.zip').exists()


# Timeline page: equal neighbouring seconds are one block, so a long quiet session stays small.

def timeline_data(levels, devices=1):
    from walkthrough import timeline

    bins = [dict(activity=level, accel_g=.01 * (i + 1), gyro_dps=1.5, speed_mps=None, angular_dps=2. + i)
            for i, level in enumerate(levels)]
    n = len(bins)
    return dict(recording='x', duration_s=float(n), pre_roll_s=15., post_roll_s=10., unplaced_problems=0,
                quiet_pct=100., quiet=[(0, n)], active=[], clips=[], highlights=[], fastest=[],
                devices={f'Tracker {d + 1}': dict(kind='tracker', bins=bins,
                                                  share_pct=dict.fromkeys(timeline.CLASSES, 0.))
                         for d in range(devices)})


def test_timeline_page_does_not_grow_with_every_quiet_second():
    from walkthrough import timeline_page

    short, long = (len(timeline_page.render(timeline_data(['still'] * seconds, devices=11)).encode())
                   for seconds in (600, 1200))
    assert long - short < 200  # was 157 bytes for every device-second: 1 MB here, 19 MB for three hours


def test_timeline_blocks_cover_the_same_seconds_as_before():
    import re
    from walkthrough import timeline_page

    levels = ['still'] * 3 + ['fast'] + ['active'] * 2 + ['still']
    page = timeline_page.render(timeline_data(levels))
    blocks = re.findall(r'<rect x="([0-9.]+)" width="([0-9.]+)" height="24" fill="([^"]+)"><title>([^<]*)</title>', page)
    scale = 1000 / len(levels)
    assert [(float(x), float(width), fill) for x, width, fill, _ in blocks] == [
        (0., round(3 * scale + .05, 4), timeline_page.COLORS['still']),
        (round(3 * scale, 4), round(scale + .05, 4), timeline_page.COLORS['fast']),
        (round(4 * scale, 4), round(2 * scale + .05, 4), timeline_page.COLORS['active']),
        (round(6 * scale, 4), round(scale + .05, 4), timeline_page.COLORS['still'])]
    titles = [title for *_, title in blocks]
    # One second reads as before. A longer block names its range and the highest value of each measurement.
    assert titles[1] == '0:03, fast, 0.040 g, 1.500 deg/s gyro, 5.000 deg/s replay'
    assert titles[0] == '0:00 to 0:03, still, highest 0.030 g, 1.500 deg/s gyro, 4.000 deg/s replay'
    assert titles[2] == '0:04 to 0:06, active, highest 0.060 g, 1.500 deg/s gyro, 7.000 deg/s replay'
    assert 'A block of equal seconds shows its highest values.' in page


def test_timeline_block_without_measurements_names_only_its_range():
    from walkthrough import timeline_page

    data = timeline_data(['unknown'] * 4)
    for row in data['devices']['Tracker 1']['bins']:
        row.update(accel_g=None, gyro_dps=None, angular_dps=None)
    assert '<title>0:00 to 0:04, unknown</title>' in timeline_page.render(data)

# A tracker that hardly moves looks not worn and has no placement. It must not block the others. The texts say
# what was measured, because a tracker on someone who sits still looks the same.

NOT_WORN = 'static / not worn'


def spare_setup():
    return dict(devices={'LHR-AAAA0001': dict(guess='waist'), 'LHR-AAAA0002': dict(guess='left foot'),
                         'LHR-AAAA0003': dict(guess='right foot'), 'LHR-AAAA0004': dict(guess=NOT_WORN)})


def test_same_setup_with_an_unworn_tracker_has_matching_placements():
    from walkthrough import compare

    a, b = (spare_setup(),), (spare_setup(),)
    assert compare.matching_placements(a, b)
    # Two spares do not count as two trackers in one place.
    for side in (a, b):
        side[0]['devices']['LHR-AAAA0005'] = dict(guess=NOT_WORN)
    assert compare.matching_placements(a, b)
    # Worn in one recording and not in the other is a different setup.
    b[0]['devices']['LHR-AAAA0004'] = dict(guess='chest')
    assert not compare.matching_placements(a, b)
    b[0]['devices']['LHR-AAAA0004'] = dict(guess=NOT_WORN, confirmed_role='chest')
    assert not compare.matching_placements(a, b)
    # The compared tracker itself is never left out, and an unknown placement still blocks.
    b[0]['devices']['LHR-AAAA0004'] = dict(guess=NOT_WORN)
    assert not compare.matching_placements(a, b, {'LHR-AAAA0004'})
    for side in (a, b):
        side[0]['devices']['LHR-AAAA0003'] = dict(guess='unknown')
    assert not compare.matching_placements(a, b)


def test_trackers_card_rates_the_worn_trackers_and_names_the_spare():
    from walkthrough import verdicts

    body = spare_setup()
    card = verdicts.trackers(body)
    assert card.rating == verdicts.GOOD and card.headline == 'No duplicate placements found.'
    assert card.meaning == ('Each known body position has a different device. '
                            '1 tracker hardly moved and looks not worn, so it is left out. '
                            'If you wore it, confirm its placement.')
    body['devices']['LHR-AAAA0005'] = dict(guess=NOT_WORN)
    assert verdicts.trackers(body).meaning.endswith(
        ' 2 trackers hardly moved and look not worn, so they are left out. If you wore one, confirm its placement.')
    # A real unknown placement still counts, and a duplicate is still found.
    body['devices']['LHR-AAAA0006'] = dict(guess='unknown')
    assert verdicts.trackers(body).headline == 'Some tracker placements are unknown.'
    body['devices']['LHR-AAAA0006'] = dict(guess='waist')
    assert verdicts.trackers(body).rating == verdicts.CHECK
    # Nothing worn at all stays "not enough data", and a confirmed placement overrules the still guess.
    assert verdicts.trackers(dict(devices={'A': dict(guess=NOT_WORN)})).rating == verdicts.UNKNOWN
    worn = verdicts.trackers(dict(devices={'A': dict(guess=NOT_WORN, confirmed_role='waist')}))
    assert worn.rating == verdicts.GOOD and 'not worn' not in worn.meaning


def test_comparison_with_an_unworn_tracker_is_not_withheld_for_placements():
    from test_verify_changes import routine
    from walkthrough import compare

    a, b = routine('one', 6), routine('two', 1)
    for side in (a, b):
        side[0]['devices'][make_capture.SPARE] = dict(guess=NOT_WORN)
    result = compare.analyze(a, b, roles=['right foot'])
    assert not result['summary']['caveats'] and result['verdict'] == 'descriptive'
    note = ('1 tracker hardly moved in both recordings and looks not worn. It is left out of the placement check. '
            'If you wore it, confirm its placement.')
    assert note in result['room_notes'] and note in compare.render(result)
    assert make_capture.SPARE not in compare.render(result)
    for side in (a, b):
        side[0]['devices']['LHR-AAAA0009'] = dict(guess=NOT_WORN)
    assert ('2 trackers hardly moved in both recordings and look not worn. They are left out of the placement check. '
            'If you wore one, confirm its placement.') in compare.analyze(a, b, roles=['right foot'])['room_notes']
    # Confirming the placement, as the note says, brings the tracker back into the check.
    for side in (a, b):
        for device in (make_capture.SPARE, 'LHR-AAAA0009'):
            side[0]['devices'][device]['confirmed_role'] = 'chest' if device == make_capture.SPARE else 'left elbow'
    assert not any('hardly moved' in line for line in compare.analyze(a, b, roles=['right foot'])['room_notes'])
