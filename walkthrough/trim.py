"""Private, non-destructive recording cuts and independent replay checks."""

from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
import gzip
from itertools import groupby, zip_longest
import json
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, gettempdir
import zipfile
import zlib

from . import analysis, driver_log, extract, recording, replay, saved, timeline, timeline_page
from .safe_tree import TemporaryFolder

WARMUPS = (15., 30., 60., 120.)
POSITION_M = .05
CLOCK_S = .02


def _rows(path, start, end, cancel):
    with replay.open_text(path) as stream:
        for index, line in enumerate(stream):
            if index % 4096 == 0:
                replay.check_cancel(cancel)
            if '"state"' not in line:
                continue
            # Parse only the fields parity uses on known rows. Other formats still go through JSON.
            if match := extract.LHTOOL_ROW.fullmatch(line):
                t = float(match[1])
                if start <= t < end:
                    yield dict(t=t, serial=match[2], valid=match[3] == '1', state=match[4],
                               position=tuple(map(float, match[5].split(','))))
                continue
            row = json.loads(line)
            if start <= row['t'] < end:
                yield row


def _frames(path, start, end, cancel):
    # The replay emits a row per device per clock tick. Group only a tick
    # at a time so long recordings don't require a second trace in memory.
    for stamp, rows in groupby(_rows(path, start, end, cancel), key=lambda row: row['t']):
        yield stamp, sorted(rows, key=lambda row: row['serial'])


class PastEnd(ValueError):
    """The range ends after the last sample. duration is the recording's length in seconds."""

    def __init__(self, duration, reason=''):
        super().__init__(f'End exceeds the recording duration ({duration:.6f} s).{reason}')
        self.duration = duration


class NoTracking(ValueError):
    """The selected range has no tracked position to compare."""


class _Mismatch(ValueError):
    """A complete tick already proves this start cannot pass."""


def parity(full, cut, start, end, cancel=None):
    """Compare every trace sample per device, on the original host clock."""
    pairs = zip_longest(_frames(full, start, end, cancel), _frames(cut, start, end, cancel))
    samples, changes, poses, worst = _compare(pairs)
    if not poses:
        raise NoTracking('no comparable valid positions after warm-up')
    return f'PASS ({samples} samples, {changes} transitions, {poses} poses, max {worst:.6f} m)'


def _compare(pairs):
    last = {}
    samples = poses = changes = 0
    worst = 0.
    for original, selected in pairs:
        if original is None or selected is None or len(original[1]) != len(selected[1]):
            raise _Mismatch('trace sample counts differ')
        if abs(original[0] - selected[0]) > CLOCK_S:
            raise _Mismatch('sample clocks diverged')
        for expected, row in zip(original[1], selected[1]):
            d = row['serial']
            if expected['serial'] != d:
                raise _Mismatch('device roster differs')
            if expected['state'] != row['state'] or bool(expected['valid']) != bool(row['valid']):
                raise _Mismatch('state or validity transitions differ')
            samples += 1
            if d in last and last[d] != row['state']:
                changes += 1
            last[d] = row['state']
            if row['valid']:
                pos, other = expected.get('position'), row.get('position')
                if not pos or not other or len(pos) != 3 or len(other) != 3:
                    raise _Mismatch('missing valid position')
                error = math.dist(pos, other)
                if not math.isfinite(error) or error > POSITION_M:
                    raise _Mismatch(f'position error {error:.4f} m exceeds {POSITION_M:g} m')
                worst = max(worst, error)
                poses += 1
    return samples, changes, poses, worst


@contextmanager
def _watch(full, start, end, cancel):
    """Reject only on a complete tick. A short read cannot prove a missing row or the end of a tick."""
    pending = []
    offset = 0

    def check(path):
        nonlocal offset
        if offset is None:
            return
        try:
            with path.open('rb') as stream:
                stream.seek(offset)
                count = 0
                while line := stream.readline(1 << 20):
                    if count % 4096 == 0:
                        replay.check_cancel(cancel)
                    count += 1
                    if not line.endswith(b'\n'):
                        if len(line) == 1 << 20:
                            offset = None  # unsupported row, leave it to the completed check
                        break  # read it again once the writer has finished it
                    offset += len(line)
                    if b'"state"' not in line:
                        continue
                    row = json.loads(line)
                    if not start <= row['t'] < end:
                        continue
                    if pending and pending[0]['t'] != row['t']:
                        tick = pending[0]['t'], sorted(pending, key=lambda r: r['serial'])
                        _compare([(next(reference, None), tick)])
                        pending.clear()
                    pending.append(row)
        except _Mismatch:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            # Some tools don't share the file, or write another format. Wait for normal parity.
            if offset:
                offset = None

    with closing(_frames(full, start, end, cancel)) as reference:
        yield check


def _outside(start, end, latest, cut):
    """Refuse a range that starts or ends after the last sample, with the usable length. A cut-off recording
    is shorter than the session was, so say that too."""
    if end <= latest + 1e-6:
        return
    reason = f' {replay.CUT_OFF_CAUSE} Choose a range inside the part that is there.' if cut else ''
    if start > latest + 1e-6:
        raise ValueError(f'Start exceeds the recording duration ({latest:.6f} s).{reason}')
    raise PastEnd(latest, reason)


def _window(path, member, start, end, cancel, cut_off=None):
    context, pending = {}, []
    origin = None
    written = 0
    latest = 0.
    cut = []

    def found():
        cut.append(True)
        if cut_off is not None:
            cut_off()

    with gzip.GzipFile(filename='', mode='wb', fileobj=member, mtime=0, compresslevel=1) as out:
        out.write(recording.MAGIC)
        # Interleaved USB lanes can arrive out of order. Test each report
        # independently, retaining endpoint changes in original file order.
        # Only complete records come back, so a clip of a cut-off recording is a complete recording itself.
        for i, row in enumerate(recording.read_records(path, raw_endpoints=True, cut_off=found)):
            if i % 4096 == 0:
                replay.check_cancel(cancel)
            if row[0] == 'endpoint':
                _, ep, data = row
                context[ep] = data
                if written:
                    pending.append(data)
                continue
            _, host, ep, last, payload = row
            if origin is None:
                if host <= 0:
                    continue
                origin = host
            latest = max(latest, host - origin)
            # As in AnalysisSink, USB lanes written just behind the
            # first timestamp belong to time zero. Keep that initial batch.
            if not origin + start <= max(origin, host) < origin + end:
                continue
            if ep not in context:
                raise ValueError('Report has no matching endpoint in the recording.')
            if not written:
                for data in context.values():
                    out.write(data)
            # Do not append endpoint announcements beyond the last selected report.
            if pending:
                out.writelines(pending)
                pending.clear()
            recording.write_report_record(out, host, ep, last, payload)
            written += 1
    if origin is not None:
        _outside(start, end, latest, cut)
    if not written:
        raise ValueError('No recording samples in this interval.')
    return origin


def _sidecar(path, scratch, start, end, cancel):
    """Only matching host-clock driver rows can follow a recording cut."""
    if not path or not path.name.lower().endswith('.driver.jsonl.gz'):
        return None
    kept = False
    try:
        with path.open('rb') as file, recording.inflated(file, least=0) as source, gzip.GzipFile(
                filename='', fileobj=scratch, mode='wb', mtime=0, compresslevel=1) as log:
            for index, line in enumerate(source):
                if index % 4096 == 0:
                    replay.check_cancel(cancel)
                if source.raw.cut is not None and not line.endswith(b'\n'):
                    break  # a cut-off recording's sidecar is cut off too, inside its last line
                row = json.loads(line)
                t = row.get('t') if isinstance(row, dict) else None
                if type(t) in (int, float) and start <= t < end:
                    log.write(line)
                    kept = True
    except (ValueError, gzip.BadGzipFile, EOFError, zlib.error):
        return None
    return kept


def _member(name):
    return zipfile.ZipInfo(name)  # fixed member dates


def clip_room(room, stdout):
    """The room map for a clip, without the saved rooms of other places. -> (bytes, rooms left out or None)

    The replay tool only ever uses a saved room that holds a base station it hears (RoomMap::OnBaseSeen in
    openhouse), so a room with none of this recording's stations cannot change the replay. Those are other
    places and setups. Every room that holds a station the replay named anywhere in its output is kept as
    it is, older layouts included, because the tool chooses between them itself, and so is a room the tool
    said it used. The Bluetooth names and addresses serve no replay: only the serials that Walkthrough
    ranks rooms by stay. The station list (baseStations) stays whole, because the tool reads every row
    when it starts. Without a replay nothing says which stations were heard, and the map is copied whole
    (None), as it is when no saved room holds one of them.
    """
    raw = room.read_bytes()
    if stdout is None:
        return raw, None

    def stations(entry):
        return {extract.station_id(base['serial']) for base in entry['bases']}

    try:
        saved = json.loads(raw)
        heard, used = set(), set()
        with replay.open_text(stdout) as events:
            for line in events:
                heard.update(int(serial, 16) for serial in re.findall('LHB-([0-9A-Fa-f]{8})', line))
                used.update(re.findall(r'Using room (\S+) \(base', line))
                if '"base"' in line:  # a station given as a number
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and type(event.get('base')) is int:
                        heard.add(event['base'])
        kept = [entry for entry in saved['rooms']
                if entry.get('bases') and (stations(entry) & heard or str(entry.get('id')) in used)]
        if not kept:
            return raw, None
        known = heard.union(*map(stations, kept))
        slim = dict(saved, rooms=kept)
        if 'bluetooth' in saved:
            slim['bluetooth'] = [{'serial': row['serial']} for row in saved['bluetooth']
                                 if extract.station_id(row['serial']) in known]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return raw, None  # no replay output to read, or not a map this reader understands: change nothing
    return json.dumps(slim).encode(), len(saved['rooms']) - len(kept)


def _capture(inputs, path, start, end, cancel, cut_off, room):
    """Only these two members are inputs to lhtool."""
    room_bytes, left_out = room or (inputs.room.read_bytes(), None)
    if not 0 <= start < end or not math.isfinite(end):
        raise ValueError('Use finite recording seconds with 0 <= from < to.')
    with zipfile.ZipFile(path, 'x', allowZip64=True) as archive:
        with archive.open(_member('recording/clip.lhraw'), 'w', force_zip64=True) as member:
            origin = _window(inputs.recording, member, start, end, cancel, cut_off)
        archive.writestr(_member('config/roommap.json'), room_bytes)
    return origin, left_out


def _finish(inputs, archive, path, start, end, digest, cancel, origin, left_out, unvalidated):
    """Read the driver's whole log only for the cut we keep."""
    with path.with_suffix('.log.gz').open('x+b') as buf:
        aligned = _sidecar(inputs.driver_log, buf, origin + start, origin + end, cancel)
        if aligned:
            buf.seek(0)
            with archive.open(_member('recording/clip.driver.jsonl.gz'), 'w', force_zip64=True) as log:
                replay._copy(buf, log, cancel)
    # Never import source filenames, info.txt or opaque log text into a note.
    note = (f"recording: clip.lhraw\nPrivate recording.\ntrimmed from {digest} "
            f"at {start:.6f} to {end:.6f} s.\n"
            + ('Matching driver rows kept. ' if aligned else 'No aligned driver rows kept. ')
            + 'Wall-clock logs and unaligned rows omitted.\n')
    if left_out is None:
        note += 'Room map copied whole.\n'
    else:
        note += (f"Room map: {left_out} other saved room{'s' if left_out != 1 else ''} left out, "
                 'with the Bluetooth names. The station list is whole.\n')
    if unvalidated:
        note += 'Replay parity unvalidated.\n'
    if inputs.clip and inputs.clip.get('sha256'):
        offset = inputs.clip['start_s']
        note += (f"original recording {inputs.clip['sha256']} at "
                 f"{offset + start:.6f} to {offset + end:.6f} s.\n")
        if inputs.clip.get('archive_sha256'):
            note += f"original archive {inputs.clip['archive_sha256']}\n"
        if inputs.clip.get('content_sha256'):
            note += f"recording content {inputs.clip['content_sha256']}\n"
    if inputs.room_note or replay.is_saved_room(inputs.room):
        note += replay.CLIP_ROOM_MARKER + '\n'
    archive.writestr(_member('info.txt'), note)


def package(inputs, path, start, end, digest, cancel=None, *, unvalidated=False, cut_off=None, room=None):
    """room is clip_room's result. Without it the room map is copied whole."""
    origin, left_out = _capture(inputs, path, start, end, cancel, cut_off, room)
    with zipfile.ZipFile(path, 'a') as archive:
        _finish(inputs, archive, path, start, end, digest, cancel, origin, left_out, unvalidated)
    return origin


def _ranges(cache, full, scratch, start, end, clip, active_only, pre, post, announce=print):
    if clip is None and not active_only:
        return [(max(0., start - pre), end + post)]
    driver = driver_log.run(cache, scratch / 'analysis', 'Recording', stdout=full.stdout)
    section = json.loads(driver.read_bytes())['replay']
    data = timeline.build(cache, section, pre, post)
    if active_only:
        if count := data['unplaced_problems']:
            announce(f'WARNING: {timeline_page.unplaced_warning(count)}')
        return [(max(0., a - pre), min(data['duration_s'], b + post)) for a, b in data['active']]
    choices = data['clips'] + data['highlights']
    if not 1 <= clip <= len(choices):
        raise ValueError(f'Invalid clip number. Timeline has {len(choices)} clips including highlights.')
    choice = choices[clip-1]
    return [(choice['start_s'], choice['end_s'])]


def _starts(start):
    """Extend the physical recording only. The comparison always starts at start."""
    for seconds in WARMUPS:
        if seconds >= start:
            break
        yield start - seconds
    yield 0.


@dataclass(frozen=True)
class _Clip:
    number: int
    start: float
    end: float
    target: Path

    def describe(self, first):
        warmup = f'warm-up {self.start - first:.6f} s' + (' from recording start' if first == 0 else '')
        return f'Clip {self.number} [{self.start:.6f}, {self.end:.6f}) s, {warmup}'


def _stage(clip, inputs, digest, full, tool, scratch, cleanup, progress, fraction, limit, cancel,
           *, no_cache, cache_root, anonymize, replay_priority, cut_off=None, room=None):
    clip.target.parent.mkdir(parents=True, exist_ok=True)
    for first in (_starts(clip.start) if full else [clip.start]):
        detail = clip.describe(first)
        progress(detail, fraction)
        replay.check_cancel(cancel)
        # Release the previous replay, extracted input and sidecar on each retry.
        with TemporaryFolder(dir=scratch) as attempt:
            folder = Path(attempt)
            packed = folder / 'clip.zip'
            origin, left_out = _capture(inputs, packed, first, clip.end, cancel, cut_off, room)
            # Validate the exact file that will be renamed. Never open the final
            # path for writing, even when scratch is on a different volume.
            with NamedTemporaryFile(dir=clip.target.parent, prefix='.walkthrough-', suffix='.zip', delete=False) as dest:
                staged = Path(dest.name)
                cleanup.callback(staged.unlink, missing_ok=True)
                with packed.open('rb') as source:
                    replay._copy(source, dest, cancel)
            replay.check_cancel(cancel)
            if staged.stat().st_size != packed.stat().st_size:
                raise OSError('Incomplete recording copy. Check available space and retry.')
            status = 'unvalidated'
            if full:
                # Leave room for the comparison and, if needed, a longer retry.
                before = fraction

                def checking(said, step):
                    nonlocal fraction
                    fraction = before + .9 * (limit - before) * replay.replay_fraction(step)
                    progress(said, fraction)

                selected = replay.intake(staged, scratch=folder, cancel=cancel)
                start, end = origin + clip.start, origin + clip.end
                try:
                    with _watch(full.trace, start, end, cancel) as check:
                        cut = replay.run(selected, folder, lhtool=tool, cancel=cancel, reuse_replay=not no_cache,
                                         cache_root=cache_root, anonymize=anonymize, replay_priority=replay_priority,
                                         progress=checking, check_trace=check if first else None)
                    status = parity(full.trace, cut.trace, start, end, cancel)
                except NoTracking as error:
                    # States already matched, so a longer warm-up cannot add a position.
                    raise NoTracking(f'{detail}. No tracked positions in this range. '
                                     'Choose a longer one.') from error
                except _Mismatch as error:
                    replay.check_cancel(cancel)
                    if first == 0:
                        raise ValueError(f'{detail}. Replay parity FAIL: {error}. Even from recording start '
                                         f'the tested range --from 0 --to {clip.end} failed.') from error
                    progress(f'{detail} did not match ({error}). Extending warm-up.', fraction)
                    staged.unlink()
                    continue
            result = f'{detail}. Replay parity {status}'
            with staged.open('r+b') as stream:
                with zipfile.ZipFile(stream, 'a') as archive:
                    _finish(inputs, archive, packed, first, clip.end, digest, cancel, origin, left_out, full is None)
                    archive.writestr(_member('validation.txt'), result + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            replay.check_cancel(cancel)
            return staged, clip.target, result


def _publish(outputs, cancel, cleanup):
    # Keep no-overwrite semantics even if another writer wins the race. A later
    # failure in an active-only batch rolls back only names we created.
    with ExitStack() as rollback:
        for staged, target, _ in outputs:
            replay.check_cancel(cancel)
            if os.name == 'nt':
                staged.rename(target)  # Windows refuses an existing target.
            else:
                os.link(staged, target)  # POSIX rename would replace it.
            rollback.callback(target.unlink, missing_ok=True)
            replay.check_cancel(cancel)
        # A scratch cleanup failure or cancellation still belongs to this job.
        cleanup.close()
        replay.check_cancel(cancel)
        rollback.pop_all()


def trim(source, out, *, start=None, end=None, clip=None, active_only=False, pre_roll=None,
         post_roll=None, no_validate=False, room=None, lhtool=None, scratch_dir=None,
         progress=lambda *_: None, cancel=None, expected_recording=None, expected_room=None,
         clip_number=None, announce=print,
         no_cache=False, cache_root=None, anonymize=False, replay_priority='normal'):
    """Stage every output privately and publish only after all checks succeed."""
    pre = (timeline.PRE if clip is not None else 0.) if pre_roll is None else pre_roll
    post = (timeline.POST if clip is not None else 0.) if post_roll is None else post_roll
    timeline.check_buffer(pre, post)
    if clip is not None and (clip < 1 or active_only):
        raise ValueError('Choose one positive clip number or --active-only.')
    if clip is not None or active_only:
        if end is not None or start is not None:
            raise ValueError('Choose one of --from/--to, --clip or --active-only.')
    elif start is None or end is None or not 0 <= start < end or not math.isfinite(end):
        raise ValueError('Use --from and --to with finite seconds and 0 <= from < to.')
    original = replay.local_path(source.recording if isinstance(source, replay.Inputs) else source)
    out = replay._scratch_location(replay.local_path(out))
    saved.check_output(out, cache_root)
    if not active_only and out.suffix.lower() != '.zip':
        raise ValueError('Choose a new .zip with --out.')
    if out.exists() and not (active_only and out.is_dir()):
        raise FileExistsError('Choose a new output path.')
    parent = replay._scratch_location(scratch_dir or gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    replay.check_cancel(cancel)
    if not original.is_file():
        raise FileNotFoundError(replay.NOT_FOUND)
    digest = extract.sha256(original, cancel)
    with ExitStack() as cleanup:
        temporary = cleanup.enter_context(TemporaryFolder(prefix='trim-', dir=parent))
        scratch = Path(temporary)
        full = cache = None
        if not no_validate or clip is not None or active_only:
            fits = None
            if clip is None and not active_only:
                # A range past the end fails here, before the replay. _window stays the judge of every cut.
                # The extra tail may pass the end: it is shortened below.
                def fits(seconds, cut):
                    _outside(max(0., start - pre), end, seconds, cut)

            run = analysis.analyze(source, scratch, lhtool, progress, cancel, room, anonymize=anonymize,
                                   no_cache=no_cache, cache_root=cache_root, need_arrays=clip is not None or active_only,
                                   expected_recording=expected_recording, expected_room=expected_room,
                                   replay_priority=replay_priority, duration_check=fits)
            inputs, lhtool, full, cache = run.inputs, run.tool, run.result, run.cache
        else:
            inputs = source if isinstance(source, replay.Inputs) else replay.intake(
                source, scratch=scratch, cancel=cancel, room_override=room)
        if not inputs.clip and inputs.recording.name.lower() not in replay.CLIP_NAMES:
            # Keep the original ZIP, member and uncompressed identities through subsequent cuts.
            member = extract.sha256(inputs.recording, cancel) if inputs.archive else digest
            content = extract.recording_content(inputs.recording, member, cancel)
            inputs = replace(inputs, clip=dict(sha256=member, start_s=0., content_sha256=content,
                                               archive_sha256=digest if inputs.archive else None))
        ranges = _ranges(cache, full, scratch, start, end, clip, active_only, pre, post, announce)
        if full:
            run.save(cancel)
        replay.check_cancel(cancel)
        if not ranges:
            announce('No non-quiet stretches.')
            return []
        outputs, skipped = [], 0
        room_map = clip_room(inputs.room, full.stdout if full else None)
        cut = set()  # every cut reads the source to its end and finds out
        for i, (a, b) in enumerate(ranges, 1):
            number = i - skipped
            target = out / f'active-{number:03}.zip' if active_only else out
            if target.exists() or target.is_symlink():
                raise FileExistsError('Output already exists. Choose a new destination.')
            selection = _Clip(clip or clip_number or number, a, b, target)
            fraction = .6 + .35 * (i-1) / len(ranges)
            limit = .6 + .35 * i / len(ranges)

            def part(said, step):
                progress(f'Part {i} of {len(ranges)}, {said}' if active_only else said, step)

            def stage(selection):
                return _stage(selection, inputs, digest, None if no_validate else full, lhtool,
                              scratch, cleanup, part, fraction, limit, cancel, no_cache=no_cache,
                              cache_root=cache_root, anonymize=anonymize, replay_priority=replay_priority,
                              cut_off=lambda: cut.add(True), room=room_map)

            try:
                try:
                    outputs.append(stage(selection))
                except PastEnd as late:
                    # Only the extra tail passes the end: stop there, as --clip and --active-only do.
                    if not (post and end is not None and end <= late.duration < b):
                        raise
                    outputs.append(stage(replace(selection, end=late.duration)))
            except NoTracking:
                if not active_only:
                    raise
                skipped += 1
        if skipped:
            announce(f"Skipped {skipped} part{'s' if skipped != 1 else ''} without tracked positions.")
        if cut:
            progress(replay.CUT_OFF_NOTE, .96)
        replay.check_cancel(cancel)
        if extract.sha256(original) != digest:
            raise ValueError('Source hash changed during the cut. No clips published.')
        if full:
            run.verify(cancel)
        _publish(outputs, cancel, cleanup)
    for _, target, result in outputs:
        announce(f'{result}\nPrivate recording: {target}')
    return [target for _, target, _ in outputs]


def add_command(commands):
    cmd = commands.add_parser('trim', help='cut private recording windows and verify by replay')
    cmd.add_argument('source', type=Path, metavar='recording|bug-report.zip')
    modes = cmd.add_mutually_exclusive_group(required=True)
    modes.add_argument('--from', dest='start', type=float, metavar='S')
    modes.add_argument('--clip', type=int, metavar='N', help='one-based Timeline number')
    modes.add_argument('--active-only', action='store_true', help='one zip per non-quiet stretch')
    cmd.add_argument('--to', dest='end', type=float, metavar='S', help='exclusive end for --from')
    cmd.add_argument('--pre-roll', type=float, metavar='S', help='visible context before (15 for --clip, otherwise 0)')
    cmd.add_argument('--post-roll', type=float, metavar='S', help='extra tail (10 for --clip, otherwise 0)')
    cmd.add_argument('--out', type=Path, required=True, help='new zip or directory for --active-only')
    cmd.add_argument('--room', type=Path)
    cmd.add_argument('--lhtool', type=Path)
    replay.add_priority_argument(cmd)
    cmd.add_argument('--scratch-dir', type=Path)
    cmd.add_argument('--no-validate', action='store_true', help='label cuts unvalidated and skip parity')
    cmd.add_argument('--no-cache', action='store_true', help='run without reading or saving private analyses')
