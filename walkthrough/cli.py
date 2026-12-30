"""Build a set of offline Walkthrough pages from an openhouse capture."""

from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import sys
from tempfile import gettempdir

# Avoid reserving a large BLAS worker pool for small matrices. Respect an explicit override.
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import numpy as np

from . import analysis, anonymize as privacy, saved
from . import (ab, body_roles, catalog, compare, driver_log, driver_sidecar, extract, inventory, light_planes, loss_map,
               occlusion_map, radio_cli, replay, role_map, room3d, room_origin, safe_tree, station_check, timeline,
               timeline_page, tool_identity, trim, video)
from .arguments import argument_parser
from .findings import PAGES, write_index as _write_index
from .report import DATA_STEMS, html_page, load, lower_priority, run_digest, station_names, write_json, write_page, write_report


OUTPUT_FILES = (*(f'{stem}.json' for stem in DATA_STEMS),
                *(name for name, _ in PAGES), 'index.html')


@dataclass(frozen=True)
class RunResult:
    out: Path
    index: Path
    scratch: Path | None
    share_labels: dict[str, str] | None = None
    synthetic: bool = False
    room_note: str | None = None
    recording_note: str | None = None
    anonymized: bool = False
    source: Path | replay.Inputs | None = None
    motion: object | None = field(default=None, repr=False, compare=False)



COPY_AS_PATH = 'Put the path in quotes. In File Explorer, Shift + right-click the file and choose Copy as path.'

def error_message(error, anonymize, *, sharing=False):
    """Never interpolate OS errors, decoder text or tool output into anonymous messages."""
    if anonymize and isinstance(error, replay.MissingLHTool):
        return error.recovery
    if not (anonymize or sharing) or isinstance(error, (replay.InputError, replay.Unusable)):
        return str(error)
    if sharing:
        return 'Share failed. Check the report and choose a writable local export folder.'
    if isinstance(error, replay.SteamVRRunning):
        return replay.STEAMVR_MESSAGE
    if isinstance(error, replay.RoomChanged):
        return 'The saved room changed during replay. Stop and check the room map.'
    if isinstance(error, replay.InsufficientSpace):
        return 'Insufficient scratch space. Choose a drive with more space using --scratch-dir or Advanced.'
    if isinstance(error, replay.LHToolError):
        return error.recovery
    if isinstance(error, FileExistsError):
        return 'Output already exists. Choose a new folder with --out.'
    if isinstance(error, FileNotFoundError) and error.args == (replay.NOT_FOUND,):
        return replay.NOT_FOUND  # main adds the File Explorer tip; the MCP server reuses this text without it
    if isinstance(error, FileNotFoundError):
        return 'File not found. Check the recording, room map, replay tool and any optional inputs.'
    if isinstance(error, OSError):
        return 'File access failed. Check local read and write permissions and available space.'
    return 'Could not build the anonymous report. Check the inputs or export a fresh recording.'


def _publish(staged, out):
    out.mkdir(parents=True, exist_ok=_empty_dir(out))
    created = []
    try:
        for name in OUTPUT_FILES:
            destination = out / name
            with (staged / name).open('rb') as source, destination.open('xb') as output:
                created.append(destination)
                shutil.copyfileobj(source, output)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _empty_dir(path):
    """A real folder holding none of the report files, as the published version accepted."""
    return path.is_dir() and not path.is_symlink() and not any((path / name).exists() for name in OUTPUT_FILES)


def _default_output(source, anonymous):
    if not anonymous:
        return Path(f'{replay._capture_stem(source.name) or source.stem}-walkthrough')
    while True:
        out = Path(f'walkthrough-{token_hex(8)}')
        if not os.path.lexists(out):
            return out


def _check_output(out):
    if _empty_dir(out):
        return  # An existing folder without report files is fine, as in the published version.
    if out.exists() or out.is_symlink():
        number = 2
        while True:
            fresh = out.parent / f'{out.name or "report"}-{number:02d}'
            if not fresh.exists() and not fresh.is_symlink():
                raise FileExistsError(f'Output already exists at {out}. Try --out "{fresh}".')
            number += 1


@dataclass
class _EarlyLog:
    """One fresh analysis only. Never put the live log in a saved replay."""
    signature: tuple
    receivers: tuple
    incomplete: bool
    story: room_origin.Story | None
    poses: driver_sidecar.Sidecar

    @classmethod
    def read(cls, inputs):
        path = inputs.driver_log
        if path.suffix.lower() != '.gz':
            return None
        try:
            signature = replay.file_signature(path.stat())
            incomplete = []
            receivers = loss_map.recorded_receivers(path, lambda: incomplete.append(True))
            story = None if inputs.openhouse_log else driver_log._sidecar_story(path)
            poses = driver_sidecar._read(path, 0, None)
            return cls(signature, receivers, bool(incomplete), story, poses)
        except replay.RunCancelled:
            raise
        except Exception:
            return None  # Leave damaged or unavailable logs to the normal report readers.

    def current(self, path):
        try:
            return self.signature == replay.file_signature(path.stat())
        except OSError:
            return False


def _render_reports(cache, staged, log, reflections, stage, *, inputs=None, stdout=None, current_log=None,
                    anonymize=False, demo_route=None, pre_roll=timeline.PRE, post_roll=timeline.POST, entries=None, tool=None,
                    granted=None, prepare_laser=None, early=None):
    stage('Analyzing body roles', 0.70)
    body_roles.run(cache, staged, entries=entries)
    stage('Analyzing wireless loss', 0.76)
    named = dict(live_log=inputs.openhouse_log, summary=inputs.info, previous_log=inputs.previous_log) if inputs else {}
    if log is not None and log.suffix.lower() == '.gz':
        said = inputs is None or inputs.recording_note  # a cut-off recording has said why its log stops early
        if early and not early.current(log):
            early = None
        if early and early.incomplete and not said:
            stage(replay.DRIVER_LOG_NOTE, .76)
        loss_path = loss_map.run(demo_route or cache, staged, log, recorded=early and early.receivers, defer_page=True,
                                 incomplete=None if said else lambda: stage(replay.DRIVER_LOG_NOTE, .76), **named)
    else:
        loss_path = loss_map.run(cache, staged, receiver_log=log, defer_page=True, **named)
    info, _ = load(cache)
    stage('Checking laser planes and driver events', .80)
    # A placement that the user confirmed was worn, also when that tracker never moved.
    placed = json.loads((staged / 'body_roles.json').read_bytes())['devices']
    if early and not early.current(log):
        early = None
    sidecar = log if log is not None and log.suffix.lower() == '.gz' else None
    driver_log.run(cache, staged, info['recording'], inputs=inputs, stdout=stdout, current_log=current_log,
                   sidecar=early.poses if early else sidecar, story=early and early.story,
                   confirmed={name for name, row in placed.items() if row.get('confirmed_role')})
    section = json.loads((staged / 'driver_log.json').read_bytes())['replay']
    if prepare_laser:
        cache = prepare_laser(section)
    light_planes.run(cache, staged, info['recording'], inputs.info if inputs else None, section=section)
    body_roles.settle(cache, staged, section)
    stage('Analyzing base station coverage', .84)  # after the driver events: they know when each tracker was worn
    occlusion_map.run(cache, staged, section=section)
    stage('Building 3D room', .92)
    room3d.run(cache, staged / 'room3d.html', reflections=reflections, analysis_dir=staged,
               verbose=inputs is not None and not anonymize)
    cancel = replay.worker_cancel.get()  # each step from here on takes a while for a long recording
    replay.check_cancel(cancel)
    activity = timeline.build(cache, section, pre_roll, post_roll)
    write_report(staged, 'timeline', timeline_page.TITLE, activity,
                 timeline_page.render(activity, station_names(info['stations'], info['channels'])))
    replay.check_cancel(cancel)
    role_map.run(cache, staged)
    # Tie the data files to this run with a digest of the tracked positions only: independent of device
    # names, deterministic, and nothing beyond the paths a shared 3D room already shows.
    _, arrays = load(cache, 'pos')
    session = hashlib.sha256(np.ascontiguousarray(arrays['pos']).tobytes()).hexdigest()[:16]
    documents = {}
    for stem in replay.interruptible(DATA_STEMS, 1):
        data = documents[stem] = json.loads((staged / f'{stem}.json').read_bytes())
        data['session_id'] = session
        if stem == 'body_roles' and inputs and inputs.recording_note == replay.CUT_OFF_NOTE:
            # The library, comparisons and the MCP tools read reports, not recordings. Older versions ignore it.
            data['cut_off'] = True
        if stem == 'body_roles' and inputs and tool:
            data['replay_tool'], data['live_openhouse'] = tool, tool_identity.live(inputs, granted)
        if stem == 'body_roles' and inputs and data.get('inputs'):
            # The replay tool can rewrite its working copy of the room.
            data['inputs']['source_room'] = {'sha256': inputs.room_hash or extract.sha256(inputs.room)}
            data['inputs']['current_room'] = bool(inputs.room_note)
            if inputs.archive:
                data['inputs']['archive'] = {'sha256': inputs.archive_hash or extract.sha256(inputs.archive)}
            if inputs.clip:
                data['inputs']['clip'] = inputs.clip
            data['inputs']['build'] = catalog.build_label(inputs.info)
        if stem == 'occlusion_map':
            _, geometry = load(cache, 'base_rot')
            for name, rotation in zip(info['stations'], geometry['base_rot']):
                data['bases'][name]['rotation'] = rotation.tolist()
    # Two recordings can replay to the same positions and still differ. The run ID covers every document as final.
    run = run_digest(session, documents)
    for stem, data in replay.interruptible(documents.items(), 1):
        data['run_id'] = run
        write_json(staged / f'{stem}.json', data)
    # The 3D room carries the run ID too, so Share can tell this run's page from one copied in.
    room_page = staged / 'room3d.html'
    room = json.loads(privacy.ROOM_DATA.search(room_page.read_text(encoding='utf-8'))[2])
    room['run_id'] = run
    room_page.write_bytes(room3d.render(room))
    for name, _ in replay.interruptible(PAGES, 1):
        page = staged / name
        if name == 'loss_map.html':
            radio = loss_map.session_page(documents, names=station_names(info['stations'], info['channels']))
            write_page(page, html_page(loss_map.TITLE, info['recording'], radio), session, mode='xb')
        else:
            write_page(page, page.read_bytes(), session)
    stage('Summarizing symptoms', .94)
    _write_index(staged / 'index.html', info['recording'], note=inputs.room_note if inputs else None,
                 recording_note=inputs.recording_note if inputs else None)
    return privacy.build_mapping(info, json.loads(loss_path.read_bytes()))


def progress_label(stage):
    """Keep machine-facing progress stages stable while spelling out what the user sees."""
    if stage == 'Analyzing wireless loss':
        return 'Checking motion samples and radio exchanges'
    return stage


def run_all(inputs, out, anonymize=False, on_progress=None, cancel=None, *,
            lhtool=None, keep_scratch=False, reflections=None, scratch_dir=None, room=None,
            pre_roll=timeline.PRE, post_roll=timeline.POST, remembered_lhtool=False,
            no_cache=False, cache_root=None, replay_priority='normal', placement_catalog=None,
            expected_recording=None, expected_room=None, granted=None, read_motion=None, page_cache=None) -> RunResult:
    """Build reports offline. Call on_progress(stage, fraction) from the caller's thread.

    A true result from cancel() stops replay or prevents publication at the next stage. granted(path) says whether this
    run may read a log that nobody chose; without it, it may.
    """
    def stage(label, fraction):
        replay.check_cancel(cancel)
        if on_progress is not None:
            on_progress(label, fraction)
        replay.check_cancel(cancel)

    timeline.check_buffer(pre_roll, post_roll)
    entries = catalog.read(placement_catalog) if placement_catalog else None
    stage('Opening recording', 0.0)
    source = inputs
    out = replay._scratch_location(out)
    saved.check_output(out, cache_root)
    if anonymize:
        catalog.check_report_folder(out, require_empty=True)
    _check_output(out)
    stage('New output folder selected' if anonymize else f'New output folder {out}', .005)
    parent = replay._scratch_location(gettempdir() if scratch_dir is None else scratch_dir)
    if anonymize and replay._path_key(parent).is_relative_to(replay._path_key(out)):
        raise replay.InputError('Choose a scratch folder outside the anonymous report folder.')
    parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        # Held for the whole run, as are the work folders made inside it, and removed without following links.
        scratch = Path(cleanup.enter_context(safe_tree.TemporaryFolder(
            prefix='walkthrough-', dir=parent, delete=not keep_scratch, anonymize=anonymize)))
        if keep_scratch:
            print('Scratch retained. Keep these files private.' if anonymize else f'Scratch kept at {scratch}')
        inventory.start_scratch(scratch)
        early = None

        def prepare_log(inputs):
            nonlocal early
            early = _EarlyLog.read(inputs)

        readings = cleanup.enter_context(extract.LaserReadings(scratch))
        run = analysis.analyze(inputs, scratch, lhtool, stage, cancel, room, anonymize=anonymize,
                               remembered=remembered_lhtool, keep_scratch=keep_scratch,
                               no_cache=no_cache, cache_root=cache_root, replay_priority=replay_priority,
                               expected_recording=expected_recording, expected_room=expected_room,
                               prepare_log=prepare_log, readings=readings)
        inputs, result, cache = run.inputs, run.result, run.cache
        if inputs.recording_note:
            stage(inputs.recording_note, .56)  # said once here, after a fresh replay and a saved analysis alike
        if not anonymize:
            print(f'Wrote {cache}', flush=True)
        staged = safe_tree.make_dir(scratch / 'pages')
        if page_cache is not None:
            page_cache.capture(run, entries, cancel)
        mapping = _render_reports(cache, staged, inputs.driver_log, reflections, stage, inputs=inputs,
                                  stdout=result.stdout, anonymize=anonymize, pre_roll=pre_roll, post_roll=post_roll,
                                  entries=entries, tool=tool_identity.tool(run.tool, run.tool_hash), granted=granted,
                                  prepare_laser=lambda section: run.prepare_laser(section, stage, cancel, cache_root),
                                  early=early)
        readings.close()  # before the retained scratch inventory
        if anonymize:
            stage('Replacing identifiers', 0.95)
            shared_recording = 'Shared session'
            privacy.apply(staged, mapping, shared_recording=shared_recording)
            _write_index(staged / 'index.html', shared_recording, note=inputs.room_note,
                         recording_note=inputs.recording_note)
        # Saving an analysis validates the replay, and a restored one was saved that way. Check bypassed runs too.
        if no_cache or keep_scratch:
            replay.validate_result(result, cancel)
        run.save(cancel)
        motion = None
        if read_motion:
            motion = read_motion(cache, result.trace, mapping if anonymize else {},
                                 json.loads((staged / 'timeline.json').read_bytes()), cancel)
        stage('Writing reports', 0.98)
        run.verify(cancel)
        if anonymize:
            catalog.check_report_folder(out, require_empty=True)
        _publish(staged, out)
        if keep_scratch and not inventory.finish_scratch(scratch, inputs, result):
            print('Could not verify retained scratch. Keep all files.', file=sys.stderr)
    if on_progress is not None:
        on_progress('Reports ready', 1.0)
    return RunResult(out, out / 'index.html', scratch if keep_scratch else None,
                     mapping if not anonymize else None, room_note=inputs.room_note,
                     recording_note=inputs.recording_note, anonymized=anonymize,
                     source=None if anonymize else source, motion=motion)


def _safe_console():
    """Never fail on a name the console code page cannot show (e.g. cp1252 when output is redirected)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='backslashreplace')
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    _safe_console()
    parser = argument_parser(argv, prog='walkthrough', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    mcp = commands.add_parser('mcp', help='serve offline tools over stdio (requires the mcp extra)')
    mcp.add_argument('--root', action='append', type=Path, default=[], help='allowed input folder (repeatable)')
    mcp.add_argument('--output-root', type=Path, help='writable reports folder (also readable)')
    mcp.add_argument('--lhtool', type=Path, help='trusted replay executable for offline recordings')
    mcp.add_argument('--show-identifiers', action='store_true', help='allow private identifiers in results')
    from .live import server as live
    live.add_command(commands)
    trim.add_command(commands)
    video.add_command(commands)
    ab.add_command(commands)
    catalog.add_command(commands)
    compare.add_command(commands)
    station_check.add_command(commands)
    radio_cli.add_command(commands)
    demo = commands.add_parser('demo', help='build reports for a synthetic session without a recording or replay')
    demo.add_argument('--out', required=True, type=Path, metavar='DIR', help='report directory')
    run = commands.add_parser('run', help='build offline room and tracking reports')
    run.add_argument('source', type=Path, metavar='recording|bug-report.zip')
    run.add_argument('--out', type=Path, metavar='DIR',
                     help='report directory (default: SOURCE-walkthrough, or walkthrough-RANDOM with --anonymize)')
    run.add_argument('--catalog', type=Path, help='apply confirmed placements from this private library')
    run.add_argument('--lhtool', type=Path, metavar='PATH', help='path to lhtool.exe from an openhouse release')
    replay.add_priority_argument(run)
    run.add_argument('--room', type=Path, help='matching roommap.json for a loose recording')
    run.add_argument('--scratch-dir', type=Path, help='local folder for temporary replay files')
    for command in (demo, run):
        command.add_argument('--open-index', action='store_true', help='open the finished report on Windows')
    run.add_argument('--pre-roll', type=float, default=timeline.PRE, metavar='S', help='clip lead-in seconds')
    run.add_argument('--post-roll', type=float, default=timeline.POST, metavar='S', help='clip tail seconds')
    run.add_argument('--anonymize', action='store_true',
                     help='replace device, base and receiver IDs and remove the recording name and wall-clock times')
    for command in (run, demo, mcp):
        command.add_argument('--no-cache', action='store_true', help='run without reading or saving private analyses')
    run.add_argument('--keep-scratch', action='store_true', help='keep replay files and the cache in the temp folder')
    run.add_argument('--reflections', type=Path, metavar='JSON', help='optional reflections layer for the 3D viewer')
    args = parser.parse_args(argv)
    anonymous = getattr(args, 'anonymize', False)

    def progress(stage, fraction):
        print(progress_label(stage), file=sys.stderr, flush=True)

    try:
        if args.command == 'ab':
            return args.action(args) or 0
        lower_priority()
        if args.command == 'live':
            return live.run(args)
        if args.command == 'mcp':
            try:
                from .mcp_server import serve
            except ImportError:
                print('walkthrough mcp needs the optional SDK. In the source folder containing pyproject.toml, '
                      'run python -m pip install ".[mcp]".', file=sys.stderr)
                return 1
            return serve(args)
        if args.command == 'trim':
            options = vars(args).copy()
            options.pop('command')
            trim.trim(**options, progress=progress)
            return 0
        if args.command in ('catalog', 'compare', 'radio', 'stations'):
            return args.action(args) or 0
        if args.command == 'video':
            return video.run(args) or 0
        if args.command == 'demo':
            from .demo import run as run_demo

            result = run_demo(args.out, progress, no_cache=args.no_cache)
        else:
            # Typed paths of optional inputs: name a mistake now, not after the replay or never.
            if args.reflections is not None and not args.reflections.is_file():
                raise replay.InputError('Reflections file not found. Check the path given with --reflections.')
            if args.catalog:
                catalog.check_library(args.catalog)
            out = args.out or _default_output(args.source, anonymous)
            result = run_all(args.source, out, args.anonymize, progress, lhtool=args.lhtool, room=args.room,
                             keep_scratch=args.keep_scratch, reflections=args.reflections, scratch_dir=args.scratch_dir,
                             pre_roll=args.pre_roll, post_roll=args.post_roll, no_cache=args.no_cache,
                             replay_priority=args.replay_priority, placement_catalog=args.catalog)
    except KeyboardInterrupt:
        print('walkthrough: Cancelled.', file=sys.stderr)
        return 130
    except Exception as error:
        if args.command == 'live':
            if args.app_child:
                from .app import safety

                safety.record('overlay child', error)
            else:
                print('Walkthrough could not run the live overlay. Check the port and local settings.', file=sys.stderr)
            return 1
        if not anonymous and not isinstance(error, (OSError, ValueError, RuntimeError)):
            raise
        if anonymous and args.command == 'ab':
            message = ('Could not read the pose CSV. Check the file and its format.' if args.mode == 'compare' else
                       'Could not record the pose CSV. Check SteamVR, the recording options and the output folder.')
        else:
            message = error_message(error, anonymous)
            if message == catalog.EMPTY_REPORT:
                message += ' Select it with --out.'
            elif message == replay.NOT_FOUND:
                message += ' ' + COPY_AS_PATH
        print(f'walkthrough: {message}', file=sys.stderr)
        return 1
    if anonymous:
        folder = 'the output folder' if args.out else out.name
        print(f'Open index.html in {folder}.')
    else:
        print(f'Open index: {result.index}')
    if args.open_index:
        try:
            os.startfile(result.index)
        except (OSError, AttributeError):
            print('Open index.html in your browser.', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
