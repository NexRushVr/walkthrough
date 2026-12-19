"""Build a set of offline Walkthrough pages from an openhouse capture."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import gettempdir

import numpy as np

from . import anonymize as privacy
from . import (ab, body_roles, catalog, compare, driver_log, extract, inventory, light_planes, loss_map,
               occlusion_map, radio_cli, replay, role_map, room3d, safe_tree, timeline, timeline_page, trim, video)
from .findings import PAGES, write_index as _write_index
from .report import DATA_STEMS, load, lower_priority, run_digest, write_json, write_page, write_report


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
    anonymized: bool = False
    source: Path | replay.Inputs | None = None


def argument_parser(argv, **kwargs):
    # argparse can echo unrecognized arguments before it returns a namespace.
    tokens = sys.argv[1:] if argv is None else argv
    live = kwargs.get('prog') == 'walkthrough' and next(
        (token for token in tokens if not token.startswith('-')), None) == 'live'
    if not live and '--anonymize' not in tokens:
        return argparse.ArgumentParser(**kwargs)

    class AnonymousParser(argparse.ArgumentParser):
        def error(self, message):
            if live:
                super().error('Use live [calibrate] with --layout corner|vertical, --rotate 0|90|180|270, '
                              '--turn 0 to 359, --knees balanced|smooth|fast, --show-all-stations or --demo.')
            super().error('Invalid arguments. See --help for usage.')

    return AnonymousParser(**kwargs)


def error_message(error, anonymize, *, sharing=False):
    """Never interpolate OS errors, decoder text or tool output into anonymous messages."""
    if not (anonymize or sharing) or isinstance(error, replay.InputError):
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


def _render_reports(cache, staged, log, reflections, stage, *, inputs=None, stdout=None, current_log=None,
                    anonymize=False, demo_route=None, pre_roll=timeline.PRE, post_roll=timeline.POST):
    stage('Analyzing body roles', 0.70)
    body_roles.run(cache, staged)
    stage('Analyzing wireless loss', 0.76)
    if log is not None and log.suffix.lower() == '.gz':
        loss_path = loss_map.run(demo_route or cache, staged, log)
    else:
        loss_path = loss_map.run(cache, staged, receiver_log=log)
    stage('Analyzing base station coverage', 0.82)
    occlusion_map.run(cache, staged)
    stage('Building 3D room', 0.90)
    room3d.run(cache, staged / 'room3d.html', reflections=reflections, analysis_dir=staged,
               verbose=inputs is not None and not anonymize)
    info, _ = load(cache)
    stage('Checking laser planes and driver events', .92)
    light_planes.run(cache, staged, info['recording'], inputs.info if inputs else None)
    driver_log.run(cache, staged, info['recording'], inputs=inputs, stdout=stdout, current_log=current_log)
    section = json.loads((staged / 'driver_log.json').read_bytes())['replay']
    activity = timeline.build(cache, section, pre_roll, post_roll)
    write_report(staged, 'timeline', timeline_page.TITLE, activity, timeline_page.render(activity))
    role_map.run(cache, staged)
    # Tie the data files to this run with a digest of the tracked positions only: independent of device
    # names, deterministic, and nothing beyond the paths a shared 3D room already shows.
    _, arrays = load(cache, 'pos')
    session = hashlib.sha256(np.ascontiguousarray(arrays['pos']).tobytes()).hexdigest()[:16]
    documents = {}
    for stem in DATA_STEMS:
        data = documents[stem] = json.loads((staged / f'{stem}.json').read_bytes())
        data['session_id'] = session
        if stem == 'body_roles' and inputs and data.get('inputs'):
            # The replay tool can rewrite its working copy of the room.
            data['inputs']['source_room'] = {'sha256': extract.sha256(inputs.room)}
            data['inputs']['current_room'] = bool(inputs.room_note)
            data['inputs']['build'] = catalog.build_label(inputs.info)
        if stem == 'occlusion_map':
            _, geometry = load(cache, 'base_rot')
            for name, rotation in zip(info['stations'], geometry['base_rot']):
                data['bases'][name]['rotation'] = rotation.tolist()
    # Two recordings can replay to the same positions and still differ. The run ID covers every document as final.
    run = run_digest(session, documents)
    for stem, data in documents.items():
        data['run_id'] = run
        write_json(staged / f'{stem}.json', data)
    # The 3D room carries the run ID too, so Share can tell this run's page from one copied in.
    room_page = staged / 'room3d.html'
    room = json.loads(privacy.ROOM_DATA.search(room_page.read_text(encoding='utf-8'))[2])
    room['run_id'] = run
    room_page.write_bytes(room3d.render(room))
    for name, _ in PAGES:
        page = staged / name
        write_page(page, page.read_bytes(), session)
    stage('Summarizing symptoms', .94)
    _write_index(staged / 'index.html', info['recording'], note=inputs.room_note if inputs else None)
    return privacy.build_mapping(info, json.loads(loss_path.read_bytes()))


def run_all(inputs, out, anonymize=False, on_progress=None, cancel=None, *,
            lhtool=None, keep_scratch=False, reflections=None, scratch_dir=None, room=None,
            pre_roll=timeline.PRE, post_roll=timeline.POST, remembered_lhtool=False) -> RunResult:
    """Build reports offline. Call on_progress(stage, fraction) from the caller's thread.

    A true result from cancel() stops replay or prevents publication at the next stage.
    """
    def stage(label, fraction):
        replay.check_cancel(cancel)
        if on_progress is not None:
            on_progress(label, fraction)
        replay.check_cancel(cancel)

    timeline.check_buffer(pre_roll, post_roll)
    stage('Opening recording', 0.0)
    source = inputs
    out = replay._scratch_location(out)
    _check_output(out)
    stage('New output folder selected' if anonymize else f'New output folder {out}', .005)
    parent = replay._scratch_location(gettempdir() if scratch_dir is None else scratch_dir)
    parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        # Held for the whole run, as are the work folders made inside it, and removed without following links.
        scratch = Path(cleanup.enter_context(safe_tree.TemporaryFolder(
            prefix='walkthrough-', dir=parent, delete=not keep_scratch, anonymize=anonymize)))
        if keep_scratch:
            print('Scratch retained. Keep these files private.' if anonymize else f'Scratch kept at {scratch}')
        inventory.start_scratch(scratch)
        inputs, tool, duration = replay.preflight(inputs, scratch, lhtool, stage, cancel, room, anonymize=anonymize,
                                                   remembered=remembered_lhtool)
        # Decode the recording while lhtool replays it. Failures still surface in the serial order: a
        # replay error first, then any decode error. Leaving this block stops and joins the decoder.
        with extract.decoding(inputs.recording, cancel) as decoded:
            result = replay.run(inputs, scratch, lhtool=tool, cancel=cancel, duration=duration, progress=stage,
                                keep_scratch=keep_scratch, anonymize=anonymize)
            stage('Extracting tracking data', 0.55)
            cache = extract.build(inputs.recording, result, cancel, decoded)
        if not anonymize:
            print(f'Wrote {cache}', flush=True)
        staged = safe_tree.make_dir(scratch / 'pages')
        mapping = _render_reports(cache, staged, inputs.driver_log, reflections, stage, inputs=inputs,
                                  stdout=result.stdout, anonymize=anonymize, pre_roll=pre_roll, post_roll=post_roll)
        if anonymize:
            stage('Replacing identifiers', 0.95)
            shared_recording = 'Shared session'
            privacy.apply(staged, mapping, shared_recording=shared_recording)
            _write_index(staged / 'index.html', shared_recording, note=inputs.room_note)
        stage('Writing reports', 0.98)
        _publish(staged, out)
        if keep_scratch and not inventory.finish_scratch(scratch, inputs, result):
            print('Could not verify retained scratch. Keep all files.', file=sys.stderr)
    if on_progress is not None:
        on_progress('Reports ready', 1.0)
    return RunResult(out, out / 'index.html', scratch if keep_scratch else None,
                     mapping if not anonymize else None, room_note=inputs.room_note, anonymized=anonymize,
                     source=None if anonymize else source)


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
    radio_cli.add_command(commands)
    demo = commands.add_parser('demo', help='build reports for a synthetic session without a recording or replay')
    demo.add_argument('--out', required=True, type=Path, metavar='DIR', help='report directory')
    run = commands.add_parser('run', help='build offline room and tracking reports')
    run.add_argument('source', type=Path, metavar='recording|bug-report.zip')
    run.add_argument('--out', type=Path, metavar='DIR', help='report directory (default: SOURCE-walkthrough)')
    run.add_argument('--lhtool', type=Path, metavar='PATH', help='path to lhtool.exe from an openhouse release')
    run.add_argument('--room', type=Path, help='matching roommap.json for a loose recording')
    run.add_argument('--scratch-dir', type=Path, help='local folder for temporary replay files')
    for command in (demo, run):
        command.add_argument('--open-index', action='store_true', help='open the finished report on Windows')
    run.add_argument('--pre-roll', type=float, default=timeline.PRE, metavar='S', help='clip lead-in seconds')
    run.add_argument('--post-roll', type=float, default=timeline.POST, metavar='S', help='clip tail seconds')
    run.add_argument('--anonymize', action='store_true', help='replace device, base and receiver identifiers')
    run.add_argument('--keep-scratch', action='store_true', help='keep replay files and the cache in the temp folder')
    run.add_argument('--reflections', type=Path, metavar='JSON', help='optional reflections layer for the 3D viewer')
    args = parser.parse_args(argv)
    anonymous = args.command in ('catalog', 'compare', 'radio', 'run') and getattr(args, 'anonymize', False)

    def progress(stage, fraction):
        print(stage, file=sys.stderr, flush=True)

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
        if args.command in ('catalog', 'compare', 'radio'):
            return args.action(args) or 0
        if args.command == 'video':
            return video.run(args) or 0
        if args.command == 'demo':
            from .demo import run as run_demo

            result = run_demo(args.out, progress)
        else:
            source_name = replay._capture_stem(args.source.name) or args.source.stem
            out = args.out or Path(f'{source_name}-walkthrough')
            result = run_all(args.source, out, args.anonymize, progress, lhtool=args.lhtool, room=args.room,
                             keep_scratch=args.keep_scratch, reflections=args.reflections, scratch_dir=args.scratch_dir,
                             pre_roll=args.pre_roll, post_roll=args.post_roll)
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
        print(f'walkthrough: {error_message(error, anonymous)}', file=sys.stderr)
        return 1
    print('Open index.html in the output folder.' if anonymous else f'Open index: {result.index}')
    if args.open_index:
        try:
            os.startfile(result.index)
        except (OSError, AttributeError):
            print('Open index.html in your browser.', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
