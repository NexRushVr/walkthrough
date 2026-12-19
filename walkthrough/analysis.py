"""The full replay shared by reports, clip selection and trim validation."""

from contextlib import nullcontext
from dataclasses import dataclass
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
        if source['sha256'] != recording_hash:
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


def analyze(source, scratch, tool, stage, cancel, room, *, anonymize=False, remembered=False,
            keep_scratch=False, no_cache=False, cache_root=None, need_arrays=True, expected_recording=None,
            replay_priority='normal'):
    inputs, tool = replay.prepare(source, scratch, tool, stage, cancel, room, anonymize=anonymize,
                                  remembered=remembered)
    # Kept scratch promises the actual replay copies, command logs and inventory.
    reuse = not (no_cache or keep_scratch)
    recording_hash = extract.sha256(inputs.recording, cancel) if reuse or expected_recording else None
    if expected_recording and recording_hash != expected_recording:
        raise ValueError('The recording changed. Open it again to rebuild the Timeline.')

    identity = pending = room_digest = None
    if reuse:
        root = cache_root or saved.location()
        room_hash = extract.sha256(inputs.room, cancel)
        tool_hash = extract.sha256(tool, cancel)
        identity = saved.replay_key(recording_hash, room_hash, tool, tool_hash, replay.FULL_OPTIONS, anonymize)
        hit = _restore(root, identity, scratch, inputs, recording_hash, cancel)
        if hit:
            saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
            replay._check_steamvr()
            if inputs.room_note and inputs.room.stat().st_mtime_ns > inputs.recording.stat().st_mtime_ns:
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
                saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
                pending = root, identity
            if hit:
                return Analysis(inputs, tool, result, cache, pending, identity, anonymize)
        room_digest = hashlib.sha256()

    seconds = replay.measure(inputs, scratch, stage, cancel)
    # Join on every exit and preserve replay-first error ordering, including trim retries.
    with extract.decoding(inputs.recording, cancel) if need_arrays else nullcontext() as decoded:
        result = replay.run(inputs, scratch, lhtool=tool, cancel=cancel, duration=seconds, progress=stage,
                            keep_scratch=keep_scratch, anonymize=anonymize, room_digest=room_digest,
                            replay_priority=replay_priority)
        cache = None
        if need_arrays:
            stage('Extracting tracking data', .55)
            cache = extract.build(inputs.recording, result, cancel, decoded)
    if reuse:
        # The solver may rewrite its room map. Compare the bytes copied before it started.
        if (room_digest.hexdigest() != room_hash
                or extract.sha256(result.trace.with_name('capture.lhraw'), cancel) != recording_hash):
            raise replay.InputError('The recording or room map changed during replay. Run the analysis again.')
        saved.verify_replay(identity, inputs, tool, replay.FULL_OPTIONS, anonymize, cancel)
        pending = root, identity
    return Analysis(inputs, tool, result, cache, pending, identity, anonymize)
