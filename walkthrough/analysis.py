"""The full replay shared by reports, clip selection and trim validation."""

from contextlib import nullcontext
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import numpy as np

from . import extract, replay, report, saved


FILES = saved.ANALYSIS_FILES


@dataclass
class Analysis:
    inputs: replay.Inputs
    tool: Path
    result: replay.ReplayResult
    cache: Path | None
    pending: tuple | None = None
    identity: str | None = None
    anonymize: bool = False

    def verify(self, cancel):
        if self.identity:
            saved.verify_replay(self.identity, self.inputs, self.tool, replay.FULL_OPTIONS, self.anonymize, cancel)
        if self.inputs.archive_hash:
            try:
                if extract.sha256(self.inputs.archive, cancel) != self.inputs.archive_hash:
                    raise replay.InputError(replay.INPUT_CHANGED)
            except OSError as error:
                raise replay.InputError(replay.INPUT_CHANGED) from error

    def save(self, cancel):
        if self.pending:
            replay.validate_result(self.result, cancel)
            root, identity = self.pending
            saved.save(root, identity, self.result.trace.parent, FILES if self.cache else saved.REPLAY_FILES, cancel)


def _restore(root, identity, scratch, inputs, recording_hash, cancel):
    result = replay.restore_result(root, identity, FILES, scratch, cancel)
    if not result:
        result = replay.restore_result(root, identity, saved.REPLAY_FILES, scratch, cancel)
        return (result, None) if result else None

    folder = result.trace.parent
    cache = folder / 'cache.npz'
    try:
        info, fields = report.load(cache, 'states', 'light_planes', 'split_counts')
        for value in fields.values():
            json.loads(str(value))
        source = info['inputs']['recording']
        if source['sha256'] != recording_hash or 'stations' not in info['inputs']['replay_events']:
            return None
        # A renamed loose file or a repacked zip can have the same capture. Its current
        # display name belongs in reports. Only change the verified private scratch copy.
        name = inputs.recording.name
        if name != source['file']:
            source['file'] = name
            info['recording'] = name.removesuffix('.lhraw')
            with np.load(cache, allow_pickle=False) as arrays:
                data = dict(arrays)
            data['info'] = json.dumps(info)
            cache = folder / 'renamed.npz'
            np.savez_compressed(cache, **data)
    except (KeyError, TypeError, ValueError, OSError, EOFError, zipfile.BadZipFile):
        return None
    return result, cache


def _check_decoded(cache, recording_hash):
    info, _ = report.load(cache)
    if info['inputs']['recording']['sha256'] != recording_hash:
        raise replay.InputError(replay.INPUT_CHANGED)


def _noted(inputs, cache):
    """Carry the cut-off notice with the inputs. The decoder left it in the cache, so a saved analysis has it too."""
    if cache is not None and report.load(cache)[0].get('cut_off'):
        return replace(inputs, recording_note=replay.CUT_OFF_NOTE)
    return inputs


def analyze(source, scratch, tool, stage, cancel, room, *, anonymize=False, remembered=False,
            keep_scratch=False, no_cache=False, cache_root=None, need_arrays=True, expected_recording=None,
            expected_room=None, replay_priority='normal', duration_check=None):
    # Reading the recording and the replay takes a while too. One app runs several analyses.
    replay.full_speed(on=replay_priority != 'background')
    archive_hash = None
    if not isinstance(source, replay.Inputs) and not replay.local_path(source).is_file():
        raise FileNotFoundError(replay.NOT_FOUND)  # before hashing, so a typo gets the plain message
    if not isinstance(source, replay.Inputs) and Path(source).suffix.lower() == '.zip':
        archive_hash = extract.sha256(replay.local_path(source), cancel)
    inputs, tool = replay.prepare(source, scratch, tool, stage, cancel, room, anonymize=anonymize,
                                  remembered=remembered)
    # Kept scratch promises the actual replay copies, command logs and inventory.
    reuse = not (no_cache or keep_scratch)
    signature = replay.file_signature(inputs.recording.stat())
    recording_hash = extract.sha256(inputs.recording, cancel)
    room_hash = extract.sha256(inputs.room, cancel)
    if ((expected_recording and recording_hash != expected_recording)
            or (expected_room and room_hash != expected_room)):
        raise replay.InputError(replay.INPUT_CHANGED)
    inputs = replace(inputs, room_hash=room_hash, archive_hash=archive_hash, recording_signature=signature)
    tool_hash = extract.sha256(tool, cancel)
    identity = saved.replay_key(recording_hash, room_hash, tool, tool_hash, replay.FULL_OPTIONS, anonymize)
    pending = None
    if reuse:
        root = cache_root or saved.location()
        hit = _restore(root, identity, scratch, inputs, recording_hash, cancel)
        if hit:
            saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
            replay._check_steamvr()
            if (inputs.room_note and not inputs.archive
                    and inputs.room.stat().st_mtime_ns > inputs.recording.stat().st_mtime_ns):
                print(replay.NEWER_ROOM_WARNING, file=sys.stderr, flush=True)
            stage('Using saved analysis', .55)
            result, cache = hit
            if need_arrays and cache is None:
                # A previous manual trim needed only the trace. Upgrade without another native replay.
                stage('Extracting tracking data', .55)
                try:
                    cache = extract.build(inputs.recording, result, cancel)
                except (ValueError, KeyError, IndexError, TypeError, OverflowError):
                    # The decoder could not consume this trace. Retry once through the normal path.
                    hit = None
                else:
                    _check_decoded(cache, recording_hash)
                saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
                pending = root, identity
            if hit:
                return Analysis(_noted(inputs, cache), tool, result, cache, pending, identity, anonymize)

    room_digest = hashlib.sha256()
    cut = []  # found by the scan, and said later, once, by whoever shows the result
    seconds = replay.measure(inputs, scratch, stage, cancel, lambda: cut.append(True))
    if duration_check is not None:
        duration_check(seconds, bool(cut))  # may refuse before the replay starts
    # Join on every exit and preserve replay-first error ordering, including trim retries.
    with extract.decoding(inputs.recording, cancel) if need_arrays else nullcontext() as decoded:
        result = replay.run(inputs, scratch, lhtool=tool, cancel=cancel, duration=seconds, progress=stage,
                            keep_scratch=keep_scratch, anonymize=anonymize, room_digest=room_digest,
                            replay_priority=replay_priority)
        cache = None
        if need_arrays:
            stage('Extracting tracking data', .55)
            cache = extract.build(inputs.recording, result, cancel, decoded)
            _check_decoded(cache, recording_hash)
    # The solver may rewrite its room map. Compare the bytes copied before it started.
    if (room_digest.hexdigest() != room_hash
            or extract.sha256(result.trace.with_name('capture.lhraw'), cancel) != recording_hash):
        raise replay.InputError(replay.INPUT_CHANGED)
    saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
    if reuse:
        pending = root, identity
    return Analysis(_noted(inputs, cache), tool, result, cache, pending, identity, anonymize)
