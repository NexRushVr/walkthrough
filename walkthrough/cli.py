"""Build a set of offline Walkthrough pages from an openhouse capture."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory, gettempdir, mkdtemp

from . import anonymize as privacy
from . import body_roles, extract, loss_map, occlusion_map, replay, room3d, video
from .report import STYLE, load, lower_priority


PAGES = (('body_roles.html', 'Body roles'), ('loss_map.html', 'Wireless loss'),
         ('occlusion_map.html', 'Base-station coverage'), ('room3d.html', '3D room viewer'))
OUTPUT_FILES = ('body_roles.json', 'loss_map.json', 'occlusion_map.json', *(name for name, _ in PAGES), 'index.html')


@dataclass(frozen=True)
class RunResult:
    out: Path
    index: Path
    scratch: Path | None
    share_labels: dict[str, str] | None = None
    synthetic: bool = False
    room_note: str | None = None


def _write_index(path, recording, note=None):
    links = ''.join(f'<li><a href="{name}">{title}</a></li>' for name, title in PAGES)
    warning = f'<p class="warn">{escape(note)}</p>\n' if note else ''
    path.write_text(f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Walkthrough</title><style>{STYLE}</style></head>
<body><main><h1>Walkthrough</h1><p class="sub">{escape(recording)}</p>
{warning}<nav aria-label="Analysis pages"><ul>{links}</ul></nav></main></body></html>
''', encoding='utf-8')


def _publish(staged, out):
    # Create only the named deliverables. Existing unrelated files can stay in OUT.
    out.mkdir(parents=True, exist_ok=True)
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


def _check_output(out):
    if out.exists() and not out.is_dir():
        raise FileExistsError(f'Choose an output directory: {out}')
    if any((out / name).exists() or (out / name).is_symlink() for name in OUTPUT_FILES):
        raise FileExistsError(f'Walkthrough outputs already exist in {out}. Choose a different --out directory.')


def _render_reports(cache, staged, log, reflections, stage, *, room_note=None):
    stage('Analyzing body roles', 0.70)
    body_roles.run(cache, staged)
    stage('Analyzing wireless loss', 0.76)
    if log is not None and log.suffix.lower() == '.gz':
        loss_path = loss_map.run(cache, staged, log)
    else:
        loss_path = loss_map.run(cache, staged, receiver_log=log)
    stage('Analyzing base station coverage', 0.82)
    occlusion_map.run(cache, staged)
    stage('Building 3D room', 0.90)
    room3d.run(cache, staged / 'room3d.html', reflections=reflections, analysis_dir=staged)
    info, _ = load(cache)
    _write_index(staged / 'index.html', info['recording'], note=room_note)
    return privacy.build_mapping(info, json.loads(loss_path.read_bytes()))


def run_all(inputs, out, anonymize=False, on_progress=None, cancel=None, *,
            lhtool=None, keep_scratch=False, reflections=None, scratch_dir=None) -> RunResult:
    """Build reports offline. Call on_progress(stage, fraction) from the caller's thread.

    A true result from cancel() stops replay or prevents publication at the next stage.
    """
    def stage(label, fraction):
        replay.check_cancel(cancel)
        if on_progress is not None:
            on_progress(label, fraction)
        replay.check_cancel(cancel)

    stage('Opening recording', 0.0)
    out = replay._scratch_location(out)
    _check_output(out)
    parent = replay._scratch_location(gettempdir() if scratch_dir is None else scratch_dir)
    parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        if keep_scratch:
            scratch = Path(mkdtemp(prefix='walkthrough-', dir=parent))
            print(f'Scratch kept at {scratch}')
        else:
            scratch = Path(cleanup.enter_context(TemporaryDirectory(prefix='walkthrough-', dir=parent)))
        if not isinstance(inputs, replay.Inputs):
            inputs = replay.intake(inputs, scratch=scratch, cancel=cancel)
        stage('Replaying recording', 0.08)
        result = replay.run(inputs, scratch, lhtool=lhtool, cancel=cancel)
        stage('Extracting tracking data', 0.55)
        cache = extract.build(inputs.recording, result)
        staged = scratch / 'pages'
        mapping = _render_reports(cache, staged, inputs.driver_log, reflections, stage, room_note=inputs.room_note)
        if anonymize:
            stage('Replacing identifiers', 0.95)
            shared_recording = 'Shared session'
            privacy.apply(staged, mapping, shared_recording=shared_recording)
            _write_index(staged / 'index.html', shared_recording, note=inputs.room_note)
        stage('Writing reports', 0.98)
        _publish(staged, out)
    if on_progress is not None:
        on_progress('Reports ready', 1.0)
    return RunResult(out, out / 'index.html', scratch if keep_scratch else None,
                     mapping if not anonymize else None, room_note=inputs.room_note)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='walkthrough', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    video.add_command(commands)
    demo = commands.add_parser('demo', help='build reports for a synthetic session without a recording or replay')
    demo.add_argument('--out', required=True, type=Path, metavar='DIR', help='report directory')
    run = commands.add_parser('run', help='build offline room and tracking reports')
    run.add_argument('source', type=Path, metavar='recording|bug-report.zip')
    run.add_argument('--out', type=Path, metavar='DIR', help='report directory (default: SOURCE-walkthrough)')
    run.add_argument('--lhtool', type=Path, metavar='PATH', help='path to lhtool.exe from an openhouse release')
    run.add_argument('--anonymize', action='store_true', help='replace device, base and receiver identifiers')
    run.add_argument('--keep-scratch', action='store_true', help='keep replay files and the cache in the temp folder')
    run.add_argument('--reflections', type=Path, metavar='JSON', help='optional reflections layer for the 3D viewer')
    args = parser.parse_args(argv)
    try:
        lower_priority()
        if args.command == 'video':
            return video.run(args) or 0
        if args.command == 'demo':
            from .demo import run as run_demo

            result = run_demo(args.out)
        else:
            source_name = replay._capture_stem(args.source.name) or args.source.stem
            out = args.out or Path(f'{source_name}-walkthrough')
            result = run_all(args.source, out, args.anonymize, lhtool=args.lhtool,
                             keep_scratch=args.keep_scratch, reflections=args.reflections)
    except KeyboardInterrupt:
        print('walkthrough: Cancelled.', file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as error:
        print(f'walkthrough: {error}', file=sys.stderr)
        return 1
    print(result.index)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
