"""Reopen the last finished report in place. Only the headline is provisional."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from dataclasses import replace
from functools import cache, partial
import json
import os
from pathlib import Path
import re

from walkthrough import catalog, cli, extract, inventory, replay, report, safe_tree, saved, timeline, tool_identity, video
from . import first_look, motion, safety

CHECKING = 'Checking that the recording is unchanged'


@cache
def build():
    """Hash the installed code once, on the first recording worker."""
    root = Path(__file__).parents[1]
    try:
        files = {p.relative_to(root).as_posix(): extract.sha256(p) for p, _ in inventory.files([root])
                 if p.suffix in ('.py', '.html', '.js', '.txt') or 'templates' in p.parts}
        return saved.key(files) if files else None
    except (OSError, ValueError):
        return None


def _verify(path, digest, cancel):
    try:
        return extract.sha256(path, cancel) == digest
    except OSError as error:
        raise replay.InputError(replay.INPUT_CHANGED) from error


def _watch(inputs, reflections):
    """Catch edits undone during rendering. The ZIP covers its own logs."""
    paths = [reflections]
    if not inputs.archive:
        paths.extend((inputs.driver_log, inputs.openhouse_log, inputs.previous_log, inputs.info,
                      inputs.openhouse_previous_log))
    paths.extend(tool_identity._logs(replace(inputs, openhouse_log=None, openhouse_previous_log=None)))
    return [(p, video._signature(p)) if p else None for p in paths]


def _find(root, key):
    for entry in root.iterdir():
        if saved._ENTRY.fullmatch(entry.name):
            with suppress(OSError, ValueError, KeyError, TypeError, RecursionError):
                with safe_tree.held(entry), saved._reader(entry / saved.ANSWER) as stream:
                    answer = json.loads(stream.read(65536))
                    if answer['key'] == key and answer.pop('stamp') == saved.stamp(entry, answer):
                        return entry, answer


def _motion(entry, labels, data, cancel):
    # Only motion needs the replay bytes.
    with saved._directory(entry.parent), safe_tree.held(entry), ExitStack() as stack:
        _, digests, _ = saved._inspect(entry)
        for name in ('cache.npz', 'trace.jsonl'):
            stack.enter_context(saved._reader(entry / name))
            if extract.sha256(entry / name, cancel) != digests[name]:
                return None
        return motion.read(entry / 'cache.npz', entry / 'trace.jsonl', labels, data.activity, cancel)


class Pages:
    pending = None

    def __init__(self, app, source, library, remembered):
        self.app, self.source, self.library, self.remembered = app, source, library, remembered

    def _key(self, inputs, tool, entries, cancel):
        signature = replay.file_signature((inputs.archive or inputs.recording).stat())
        replay_id = saved.replay_key(signature, extract.sha256(inputs.room, cancel), tool, extract.sha256(tool, cancel),
                                     replay.FULL_OPTIONS, self.app.anonymize, inputs.model_scale)
        watch = _watch(inputs, self.app.reflections)
        files = [(str(item[0]), extract.sha256(item[0], cancel)) if item else None for item in watch]
        return saved.key(build(), safety.VERSION, replay_id, replay.lhtool_build(tool).suffix, inputs.recording.name,
                         inputs.original_name, inputs.clip, inputs.room_note, bool(inputs.archive), files, entries,
                         timeline.PRE, timeline.POST, str(self.app.reports)), watch

    def capture(self, run, entries, cancel):
        """Use the inputs actually passed to the renderer."""
        with suppress(OSError):
            key, watch = self._key(run.inputs, run.tool, entries, cancel)
            digest = run.inputs.archive_hash or report.load(run.cache)[0]['inputs']['recording']['sha256']
            self.pending = run.identity, run.inputs, watch, dict(key=key, digest=digest)

    def prepare(self, result, data, target, cancel):
        if not self.pending:
            return
        identity, inputs, watch, answer = self.pending
        if _watch(inputs, self.app.reflections) != watch:
            return
        answer.update(folder=target.name, headline=data.cards['Tracking'].headline, note=result.recording_note,
                      files={n: extract.sha256(result.out / n, cancel) for n in cli.OUTPUT_FILES})
        root = saved.location()
        with saved._directory(root):
            entry, = (p for p in root.glob(identity[:20] + '-*') if saved._ENTRY.fullmatch(p.name))
            with safe_tree.held(entry):
                answer['stamp'] = saved.stamp(entry, answer)
            return partial(saved.remember, entry, identity, json.dumps(answer).encode())

    def restore(self, progress, cancel, again):
        from .panels import PanelData

        root, checks, showing = saved.location(), [], False
        hidden = self.app.anonymize
        try:
            with saved._directory(root), ExitStack() as stack:
                parent = replay._scratch_location(self.app.scratch)
                parent.mkdir(parents=True, exist_ok=True)
                scratch = Path(stack.enter_context(safe_tree.TemporaryFolder(prefix='walkthrough-', dir=parent)))
                inputs, tool = replay.prepare(self.source, scratch, self.app.lhtool, lambda *args: checks.append(args),
                                              cancel, anonymize=hidden, remembered=self.remembered, metadata_only=True)
                entries = catalog.read(self.library) if self.library else None
                key, watch = self._key(inputs, tool, entries, cancel)
                if not (found := _find(root, key)):
                    return
                entry, answer = found
                if not re.fullmatch(r'session-[0-9a-f]{16}', answer['folder']):
                    return
                folder = catalog.physical_path(self.app.reports) / answer['folder'] / 'report'
                for path in (entry, folder.parent, folder):
                    stack.enter_context(safe_tree.held(path))
                if {p.name for p in folder.iterdir()} != set(cli.OUTPUT_FILES):
                    return
                for name in cli.OUTPUT_FILES:
                    stack.enter_context(saved._reader(folder / name))
                    if extract.sha256(folder / name, cancel) != answer['files'][name]:
                        return
                if bool(json.loads((folder / 'body_roles.json').read_bytes()).get('anonymized')) != hidden:
                    return
                source = inputs.archive or inputs.recording
                stack.enter_context(saved._reader(source))
                info, _ = report.load(stack.enter_context(saved._reader(entry / 'cache.npz')))
                showing = True
                progress(CHECKING, .55)
                self.app.events.put(('preview', answer['headline']))
                first_look.publish(self.app, self.source, again, background=True)
                result = cli.RunResult(folder, folder / 'index.html', None, room_note=inputs.room_note,
                                       recording_note=answer['note'], anonymized=hidden, source=None if hidden else self.source)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    checked = pool.submit(_verify, source, answer['digest'], cancel)
                    data = PanelData.load(result)
                    if not checked.result():
                        self.app.events.put(('preview', None))
                        return
                progress('New output folder selected' if hidden else f'New output folder {folder}', .005)
                for check in checks:
                    progress(*check)
                progress('Using saved analysis', .55)
                replay.check_cancel(cancel)
                replay._check_steamvr()
                if not inputs.archive:
                    paired = isinstance(self.source, replay.Inputs)
                    found = replay.intake(source, cancel=cancel, room_override=inputs.room if paired else None)
                    if paired and not inputs.driver_log and found.driver_log and found.driver_log.suffix == '.txt':
                        found = replace(found, driver_log=None)
                    if (found.driver_log, found.room) != (inputs.driver_log, inputs.room):
                        raise replay.InputError(replay.INPUT_CHANGED)
                entries = catalog.read(self.library) if self.library else None
                if (self._key(replay.with_scales(inputs), tool, entries, cancel) != (key, watch)
                        or os.name != 'nt' and not _verify(source, answer['digest'], cancel)):
                    raise replay.InputError(replay.INPUT_CHANGED)
                labels = cli.privacy.build_mapping(info, data.radio)
                progress('Reports ready', 1.)
                result = replace(result, share_labels=None if hidden else labels)
                return result, data, partial(_motion, entry, labels if hidden else {})
        except (OSError, ValueError, KeyError, TypeError, replay.SteamVRRunning, replay.LHToolError):
            if showing:
                raise
