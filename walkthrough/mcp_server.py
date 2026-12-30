"""Local stdio adapter. Only the person launching the server can grant roots or select a replay tool."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from functools import wraps
from inspect import signature
from io import TextIOWrapper
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
import tempfile
from threading import Event, Lock, local
import time
from typing import Annotated, Literal
from uuid import uuid4

import anyio
import numpy as np
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent
from pydantic import ConfigDict, Field, ValidationError, create_model

from . import ab, anonymize, catalog, cli, compare, demo, findings, inventory, replay, report, safe_tree
from . import mcp_help, model_scale, radio_history, radio_page, saved
from . import timeline as activity, trim as cutting
from .report import REPORTS


Section = Literal[report.DATA_STEMS]  # every report data file, the optional pages included
ReplayPriority = Literal[replay.REPLAY_PRIORITIES]
# Keep indices and recording microseconds within the exact JSON client integer range.
Index = Annotated[int, Field(ge=1, le=2**53 - 1)]
Seconds = Annotated[float, Field(ge=0, le=(2**53 - 1) / 1e6, allow_inf_nan=False)]
REFUSED = 'Use a physical local path inside the allowed roots. Outputs must be under the output root.'
CLIPS = ('Write trims inside the clips folder of the output root, for example out=clips/new.zip, '
         'or out=clips/run1 with active_only.')
MOVED = 'An output or working folder moved or became a link during the job. Nothing was published there.'
UNVERIFIABLE = ('Unverifiable catalog. The catalog folder or sessions.json is a link, junction or hard link, '
                'or lies outside the output root. Ask the person running the server to check it.')
ANONYMIZED = ('An anonymized report cannot be linked to the catalog. Link a private report built while the server '
              'runs with --show-identifiers, or by walkthrough run without --anonymize.')
GENERIC = 'Invalid input or analysis failed. Check the arguments and rebuild incomplete reports.'
# The server's own messages. They name no path, recording or device.
FIXED = {REFUSED, CLIPS, MOVED, UNVERIFIABLE, ANONYMIZED, GENERIC, mcp_help.STILL_RUNNING, mcp_help.STOPPED}
MODE = {True: 'anonymized', False: 'show-identifiers'}
SHARED = 'Shared session'

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel32.SetStdHandle.argtypes = (wintypes.DWORD, wintypes.HANDLE)


@contextmanager
def _pinned(folder):
    """On Windows, nothing can rename, remove or replace the folder or any of its parents while it is open.

    The same held handle the temporary-folder remover uses: never a link, checked through the handle itself.
    """
    if os.name != 'nt':
        yield None
        return
    try:
        hold = safe_tree._Hold.at(folder)
    except OSError:
        raise replay.InputError(MOVED) from None
    try:
        yield hold.handle
    finally:
        hold.close()


def _remove_empty(folder):
    """Take away an empty folder. False if it stays: it holds something, or a program keeps it open for longer."""
    for attempt in range(21):
        try:
            folder.rmdir()
            return True
        except PermissionError:
            time.sleep(.005 * attempt)  # Windows: a virus scanner or the search index has it open for a moment.
        except OSError:
            return False
    return False


def _final(handle):
    try:
        text = safe_tree._final(handle)
    except OSError:
        raise replay.InputError(MOVED) from None
    if not text.startswith('\\\\?\\') or text.startswith('\\\\?\\UNC\\'):
        raise replay.InputError(MOVED)
    return Path(text[4:])


def _plain_tree(folder):
    """Refuse any link or junction below a working folder, without following one."""
    pending = [folder]
    while pending:
        try:
            entries = list(os.scandir(pending.pop()))
        except (FileNotFoundError, NotADirectoryError):
            continue  # Library code removed its own temporary folder.
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise replay.InputError(MOVED)
            if stat.S_ISDIR(info.st_mode):
                pending.append(entry.path)


class Watch:
    """A cancel callback for library code that also checks every folder it writes into, on every poll.

    Library code polls cancel before each chunk it copies, each replay second, and right before each
    rename that publishes a clip. A failed check stops the job there, through the library's own rollback.
    """
    def __init__(self, *checks, cancel=None):
        self.checks = checks
        self.cancel = cancel
        self.moved = False

    def __call__(self):
        if self.cancel is not None and self.cancel():
            return True
        if not self.moved:
            try:
                for check in self.checks:
                    check()
            except (replay.InputError, OSError):
                self.moved = True
        return self.moved

    def progress(self, *_):
        replay.check_cancel(self)

    @contextmanager
    def stopping(self):
        try:
            yield
        except replay.RunCancelled:
            if self.moved:
                raise replay.InputError(MOVED) from None
            raise


def _physical(path):
    """Reject links before resolve(), including dangling links above a new destination."""
    if (not path.is_absolute() or '..' in path.parts or path.anchor.startswith(('\\\\', '//'))
            or any(':' in part or part.endswith((' ', '.')) or (os.name == 'nt' and replay.reserved_name(part))
                   for part in path.parts[1:]) or replay._remote_drive(path)):
        raise replay.InputError(REFUSED)
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            break
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
            raise replay.InputError(REFUSED)
    return path.resolve()


class Paths:
    def __init__(self, args):
        self.out = _physical((args.output_root or catalog.default_folder().parent).absolute())
        self.roots = [self.out, *(_physical(p.absolute()) for p in args.root)]
        if any(not p.is_dir() for p in self.roots[1:]):
            raise replay.InputError('Choose existing input directories.')
        self.tool = _physical(args.lhtool.absolute()) if args.lhtool else None
        # Read before serving: the server then points LOCALAPPDATA at its own scratch.
        self.cache_root = saved.location()
        saved.check_output(self.out, self.cache_root)
        self.no_cache = getattr(args, 'no_cache', False)
        self.radio_history = radio_history.history_path()
        self.radio_settings = radio_history.settings_path()  # openhouse's channel settings, read only
        protected = [replay._real_room(), replay._local_appdata() / 'openhouse', replay._local_appdata() / 'openvr']
        protected.extend(Path(os.environ[k]) / suffix for k, suffix in (
            ('LH_STEAM_ROOT', 'config'), ('LH_STEAM_CONFIG_DIR', ''), ('STEAMVR_PATH', 'config'),
            ('ProgramFiles', 'Steam/config'), ('ProgramFiles(x86)', 'Steam/config')) if os.environ.get(k))
        if any(self.out.is_relative_to(root.absolute()) for root in protected):
            raise replay.InputError('Select an output folder outside live data directories.')
        self.out.mkdir(parents=True, exist_ok=True)
        # The catalog module's own writer checks this folder on every change.
        self.catalog = self.out / 'catalog'
        self.clips = self.out / 'clips'
        self.scratch = self.out  # serve() moves working files into its own held folder

    def check(self, name, *, output=False):
        # Reject Windows namespaces and traversal on every host before probing any paths.
        raw = os.fspath(name)
        if not raw or len(raw) > 32767 or '\0' in raw:
            raise replay.InputError(REFUSED)
        windows = PureWindowsPath(raw)
        if (raw.startswith(('\\\\', '//')) or '..' in windows.parts
                or (os.name != 'nt' and (windows.drive or '\\' in raw))):
            raise replay.InputError(REFUSED)
        path = Path(name)
        if not path.is_absolute():
            if path.anchor:
                raise replay.InputError(REFUSED)
            path = self.out / path
        roots = [self.out] if output else self.roots
        if not any(path.is_relative_to(root) for root in roots):
            raise replay.InputError(REFUSED)
        resolved = _physical(path)
        if not any(resolved.is_relative_to(root) for root in roots):
            raise replay.InputError(REFUSED)
        return resolved

    def granted(self, path):
        """Whether a file that the caller did not name lies in a folder that the server may read."""
        try:
            return bool(self.check(path))
        except (OSError, ValueError):
            return False

    @contextmanager
    def hold(self, folder):
        """Keep an output folder in place while writing into it. The result checks it again when called."""
        folder = Path(folder)
        with _pinned(folder) as handle:
            def verify():
                if (self.check(folder, output=True) != folder or not folder.is_dir()
                        or handle is not None and _final(handle) != folder):
                    raise replay.InputError(MOVED)

            verify()
            yield verify

    @contextmanager
    def folder(self, path):
        """Create a folder under the output root one level at a time, each inside a held, checked parent.

        Folders created here are taken away again if they are still empty at the end.
        """
        path = self.check(path, output=True)
        created = []
        try:
            with ExitStack() as stack:
                current = self.out
                verify = stack.enter_context(self.hold(current))
                for part in path.relative_to(self.out).parts:
                    current /= part
                    try:
                        current.mkdir()
                        created.append(current)
                    except FileExistsError:
                        pass
                    verify = stack.enter_context(self.hold(current))
                yield verify
        finally:
            for item in reversed(created):
                if not _remove_empty(item):
                    break

    @contextmanager
    def work(self):
        """A private working folder under the held server scratch, checked for links below it."""
        with safe_tree.TemporaryFolder(prefix='work-', dir=self.scratch) as name, self.hold(name) as verify:
            folder = Path(name)

            def check():
                verify()
                _plain_tree(folder)

            yield folder, check

    def clip(self, out):
        """Trims go only to new names inside clips/, never beside the catalog or at the top of the output root."""
        target = self.check(out, output=True)
        if target == self.clips or not target.is_relative_to(self.clips):
            raise replay.InputError(CLIPS)
        if target.exists() or target.is_symlink():
            raise FileExistsError()
        return target

    def granted(self, value):
        """Lexical only. A stored catalog path never extends a grant, so one outside the roots is never probed."""
        path = Path(value)
        return path.is_absolute() and '..' not in path.parts and any(path.is_relative_to(r) for r in self.roots)

    def executable(self):
        replay._check_steamvr()
        if not self.tool or _physical(self.tool) != self.tool or not self.tool.is_file():
            raise replay.InputError('Start the server with --lhtool pointing to a trusted offline replay tool.')
        return self.tool

    def capture(self, source, room, *, allow_missing_map=False):
        """Validate the entire search performed by replay.intake, including implicit log siblings."""
        path = self.check(source)
        if room is not None:
            room = self.check(room)
            if not room.is_file():
                raise replay.InputError('Missing room override. Select the matching roommap.json.')
        if not path.is_file():
            raise FileNotFoundError()
        if path.suffix.lower() == '.zip':
            if room is not None:
                raise replay.InputError('A zip uses its embedded room map.')
            return path, None
        stem = replay._capture_stem(path.name)
        if not stem:
            raise replay.InputError('Select a closed .lhraw, .lhraw.gz or report zip.')
        folder = path.parent
        logs = [folder / (stem + '.driver.jsonl.gz'), folder / 'vrserver.txt', folder / 'steamvr' / 'vrserver.txt']
        maps = [folder / 'roommap.json', folder / 'config' / 'roommap.json']
        if folder.name.lower() == 'recording':
            logs.append(folder.parent / 'steamvr' / 'vrserver.txt')
            maps.append(folder.parent / 'config' / 'roommap.json')
        for candidate in [*logs, folder / 'info.txt']:
            self.check(candidate)
        selected = room or next((p for p in map(self.check, maps) if p.is_file()), None)
        if not selected and not allow_missing_map:
            raise replay.InputError('Supply a matching copied roommap.json or a zip with an embedded map.')
        return path, selected

    def report_path(self, folder):
        path = self.check(folder)
        for name in sorted(inventory.DATA):
            self.check(path / name)
        return path

    def found(self, path, argument='report'):
        """A checked report path that holds no report file at all is a wrong name: answer with the reports that exist."""
        if not any(replay._physical_entry(path / name, stat.S_ISREG) for name in inventory.DATA):
            raise mcp_help.report_not_found(self.out, argument)
        return path

    def report(self, folder, argument='report'):
        return self.found(self.report_path(folder), argument)


class _Call(local):
    """Names one tool call must never echo in an anonymous error: its device arguments and private rosters."""
    def __init__(self):
        self.names = set()


_CALL = _Call()


def _names(arguments):
    # Paths are covered by the separator and drive rules. A bare file name is not a device name.
    names = set()
    for key in ('mappings', 'roles'):
        for item in arguments.get(key) or ():
            if isinstance(item, str):
                names.update(part.strip() for part in re.split('[:=]', item))
    return names


def _roster(data, names):
    if isinstance(data, dict):
        for key, value in data.items():
            if key in ('devices', 'receivers', 'stations', 'bases') and isinstance(value, dict):
                names.update(name for name in value if isinstance(name, str) and len(name) >= 3)
            elif key in ('device', 'serial', 'receiver', 'station', 'recording') and isinstance(value, str):
                names.add(value)
            _roster(value, names)
    elif isinstance(data, list):
        for item in data:
            _roster(item, names)


# Section reads accept edited files. Keep only fields written by the report builders, including inside
# rows and lists. A star denotes a map whose keys the anonymizer has already replaced or restricted.
def _fields(names='', **children):
    return dict.fromkeys(names.split()) | children


_HEADER = _fields('walkthrough_sha256 schema_version session_id run_id recording anonymized cut_off')
_FLOOR = _fields('y_m evidence device low_plateau_s weak')
_YAW = _fields('method controller_overlap_s agreement yaw_offset_deg axis usable')
_BODY = _fields('guess confirmed_role confidence score_type thirds alternatives model hardware_class '
                'interpretation demo_control not_received', recognized=_fields('part from looks'),
                paired_side_evidence=_fields('compared_with median_separation_m agreement_pct seconds'),
                evidence=_fields('height_p10_m height_m height_p90_m below_head_m radius_head_m forward_m '
                                 'right_m horizontal_swing_p80_m right_pct pose_s aligned_s accel_rms_g_from_1g '
                                 'gyro_rms_dps step_hz step_score step_windows position_spread_p95_m'))
_FIT = _fields('confidence reason bearing_deg opposite_deg fitted_best_to_worst_pp split_bearings_deg '
               'split_difference_deg bootstrap_90_abs_deg informative_minutes covered_sectors usable_bins usable_windows')
_WIRELESS = _fields(
    'model receiver receiver_source receiver_kind recorded_endpoints motion_measured received missing missing_pct '
    'first_half_pct second_half_pct mapped_missing long_gap_missing room_bearing_counts body_bearing_counts time_counts '
    'minute_counts floor_cells cell_median_pct hotspot_threshold_pct reference_missing reference_received '
    'motion_rate_hz',
    log_motion={'*': _fields('seconds rate low_rate low_start_s high_rate high_start_s')},
    direction=_FIT, receiver_curve_checks={'*': _fields('correlation windows')},
    later_receiver=_fields('dongle source others'),
    radio_exchange=_fields('window_s median_cadence_s mean_loss_pct floor_cells', receiver_directions={'*': _FIT},
                           windows=_fields('start_s end_s receiver_slot loss_pct rssi_dbm repeater_share_pct '
                                           'pose_s floor_cells_visited')))
_COVERAGE = ('pose_bins expected seen adjusted_expected adjusted_seen body_discount body_unseen_discount '
             'radio_discount expected_without_head_pose ')
_BASE = _fields('channel base_xyz_m active_s carved lit_voxels shadow_voxels rotation',
                devices=_fields(_COVERAGE + 'device excess_seen_in_eligible_bins not_worn'),
                cells=_fields(_COVERAGE + 'ijk centre_xyz_m seen_pct excess_seen classification time_blocks devices'),
                blockers=_fields('xyz_m height_m blocked_xyz_range_m shadow_rays lit_rays median_target_seen_pct '
                                 'devices confidence compatible_depth_range_m'))
_PAIR = _fields('device base channel sweeps doubled_sweeps doubled_sweeps_pct sensors doubled_sensors '
                'doubled_sensors_pct hits doubled_hits_pct lobes margins pair_lobes pairs gap_ms pair_verdict '
                'verdict near_half includes_unworn worn_only no_worn_light', phase=_fields('all first second'),
                predicted=_fields('result reason kept posed judged planes_pct other_pct map_check elevation_deg '
                                  'azimuth_deg predicted_gap_turns predicted_gap_ms station_tilt_deg station_roll_deg '
                                  'station_upright'),
                part_time=_fields('minutes judged_minutes worst_minute worst_pct position'))
_EVENT = _fields('device t kind base attempt contradicting primary previous')
_GROUP = _fields('device base reason count', runs=_fields('t frames rows correction_base correction unit limit'))
_LOG = _fields(
    'recording_offset_s light_window_clock clock_s not_received', timeline=_EVENT, recording_window=_fields('start_s end_s'),
    rejections=_fields('raw parsed counts_match', bases={'*': None}, groups=_GROUP),
    model_scale=_fields('available', used={'*': None}), no_position=_fields('device light_s live_s live_on_s'),
    events_per_minute=_fields('minute events'), slow_runframe=_fields('t total_ms stock_display_ms'),
    light_windows=_fields('device t seconds frames used unused_otherwise most_light_unused motion_samples'),
    losses=_fields('device start_s end_s duration_s disconnected_s reacquired_base full_windows frame_totals_note '
                   'frames used recording_s recorded_sweeps motion_before_pct motion_received motion_expected worn_s '
                   'not_received',
                   trigger=_EVENT, overlapping_windows=_fields('end_s note')),
    radio_link=_fields('device events events_after_gap before_pct rest_pct missing_pct active_missing_pct worn_only '
                       'worst_stretch silences pauses'),
    worn=_fields('duration_s', devices={'*': _fields('tracker pose_s joint judged', off=_fields('start_s end_s when'))}),
    jumps=_fields('jump_m', devices={'*': _fields('jumps large_jumps freezes path path_jump_s',
                                                  largest_jumps=_fields('recording_s distance_m'),
                                                  longest_freezes=_fields('recording_s duration_s light_share'))},
                  left_out=_fields(devices={'*': _fields('large_jumps freezes largest_jump_m')})))
_EPISODE = _fields('t duration_s')
_LIVE = _fields('failed span_s recording_offset_s uncovered_s complete pose_rows',
                not_received=_fields('device main'),
                room=_fields('solves largest_move_mm largest_turn_deg largest_rms_urad frame_changes'),
                devices={'*': _fields('pose_rows tracking_s coasting_s coasting_episodes longest_coasting_s lost_s '
                                      'lost_episodes starting_s off_s unknown_s jumps largest_jump_m',
                                      worn=_fields('coasting_s coasting_episodes lost_s lost_episodes jumps '
                                                   'largest_jump_m'),
                                      longest_coasting=_EPISODE, longest_lost=_EPISODE,
                                      largest_jumps=_fields('t distance_m'))})
_CLIP = _fields('start_s end_s severity',
                evidence=_fields('kind device start_s end_s recovered duration_s severity base frames channel '
                                 'minute sweeps doubled distance_m missing expected not_worn'))
_SECTIONS = {
    'body_roles': _fields('head_device head_reason live_openhouse', replay_tool=_fields('version file'),
                          floor=_FLOOR, head_yaw=_YAW, devices={'*': _BODY},
                          health=_fields('min_units', devices={'*': _fields(
                              'model sensors units layout_mm layout_max_mm limit_mm result')}),
                          battery=_fields('duration_s', devices={'*': _fields(
                              'first_s last_s start_pct end_pct lowest_pct power silent off heard_s levels worn_power worn_after '
                              'pace_pct_h faster others')})),
    'loss_map': _fields('cell_m bearing_step_deg time_bin_s duration_s motion_signal doorman_signal position_note',
                        head_yaw=_YAW, devices={'*': _WIRELESS}, stations={'*': None},
                        doorman_receivers={'*': _fields('trackers trackers_with_bearings', direction=_FIT)}),
    'occlusion_map': _fields('voxel_m min_facing_sensors base_hfov_deg base_vfov_deg body_radius_m head_reason '
                             'head_device minimum_expected shadow_max_pct lit_min_pct worn_only', floor=_FLOOR, bases={'*': _BASE},
                             two_stations=_fields('min_stations stations', devices={
                                 '*': _fields('counted_s two_s unworn_s unworn_two_s')})),
    'light_planes': _fields('worn_only', pairs=_PAIR),
    'driver_log': _fields('origin_one_keyframe origin_not_seen', current=_LOG, previous=_LOG, replay=_LOG,
                          while_recording=_LIVE, room_origin=_fields(
                              'rooms sharing same_room own_map', replay=_fields('room kind base heard stale_deg rooms_used'),
                              session=_fields('room base seen settled ever_settled waiting_level stale_deg knocked '
                                              'replaced resets rooms_used other_rooms'))),
    'timeline': _fields('duration_s pre_roll_s post_roll_s unplaced_problems quiet_pct quiet active',
                        clips=_CLIP, highlights=_CLIP, fastest=_fields('device start_s end_s score'),
                        devices={'*': _fields('kind', share_pct=dict.fromkeys(activity.CLASSES),
                                              bins=_fields('activity accel_g gyro_dps speed_mps angular_dps'))}),
    'role_map': _fields('cell_m bin_s min_bases min_rate_s base_count coverage_measured',
                        not_worn=_fields('losses seconds'),
                        stations={'*': None}, devices={'*': None},
                        roles={'*': _fields('known_bins body_roles_pose_s cells', devices={'*': None})},
                        losses=_fields('total', placed=_fields('device role recording_s last_known_s cell'),
                                       unplaced=_fields('device start_s reason'))),
}


def _project(value, fields):
    if fields is not None and '*' in fields:
        if not isinstance(value, dict):
            return None
        return {key: _project(row, fields['*']) for key, row in value.items()}
    if isinstance(value, list):
        return [_project(item, fields) for item in value]
    if isinstance(value, dict):
        if fields is None:
            return None
        return {key: _project(row, fields[key]) for key, row in value.items() if key in fields}
    return value if fields is None else None


def _station_text(value, names, field=None):
    """Use app labels on the way out, after anonymizing. Keep the stored keys for matching reports."""
    if isinstance(value, list):
        return [_station_text(item, names, field) for item in value]
    if isinstance(value, dict):
        keyed = field in ('bases', 'stations')
        return {(report.station_name(key, names) if keyed else key): _station_text(item, names, key)
                for key, item in value.items()}
    if isinstance(value, str) and field in ('base', 'primary', 'contradicting', 'previous', 'correction_base',
                                            'reacquired_base', 'origin_one_keyframe', 'origin_not_seen', 'stations',
                                            'observation', 'test'):
        return report.station_name(value, names)
    return value


@dataclass
class Snapshot:
    private: list
    reports: list
    optional: dict  # each optional report section by stem, or None when the report predates it

    @property
    def timeline(self):
        return self.optional['timeline']

    def shown(self, value):
        names = report.mapped_names(self.reports[2].get('bases'), self.reports[3].get('pairs', ()))
        return _station_text(value, names)


def _snapshot(directory, anonymous, *, verdict=False):
    """Copy the data files, then apply the report_set rules and, if anonymous, the CLI's file-mode anonymizer."""
    with safe_tree.TemporaryFolder(prefix='walkthrough-mcp-') as work:
        staging = Path(work)
        for name in sorted(inventory.DATA):
            source = directory / name
            if replay._physical_entry(source, stat.S_ISREG):
                shutil.copyfile(source, staging / name)
            elif source.exists() or source.is_symlink():
                raise report.OldReport()
        # Check all present stamps for comparisons. Section reads still replace untrusted labels.
        private = inventory.report_set(staging, stamps=verdict)
        _roster(private, _CALL.names)
        reports = private
        if anonymous:
            # As in run --anonymize and Share: roster names get fresh aliases, and only stamped files whose
            # digest still verifies keep their labels. apply() ends with its own identifier sweep.
            anonymize.apply(staging, {}, shared_recording=SHARED)
            for path in sorted(staging.iterdir()):
                if anonymize.SERIAL.search(path.read_text(encoding='utf-8', errors='replace')):
                    raise replay.InputError('A device or receiver identifier remains. Rebuild the report.')
            reports = inventory.report_set(staging, stamps=False)
        optional = {stem: report.load_optional(staging, stem) for stem in report.OPTIONAL}
        if anonymous:
            reports = [_project(data, _HEADER | _SECTIONS[stem]) for stem, data in zip(REPORTS, reports)]
            optional = {stem: _project(data, _HEADER | _SECTIONS[stem]) for stem, data in optional.items()}
        return Snapshot(private, reports, optional)


# The shared modules word some messages for the CLI. Name the MCP parameters and the server's own launch
# options instead. The catalog folder follows --output-root, so only the person running the server can move it.
WORDING = [
    (replay.TOOL_HELP, 'Ask the person running the server to start it with --lhtool set to lhtool.exe from a '
                       'matching or newer Windows release. ' + replay.RELEASES),
    (replay.EXTRACT_AGAIN, 'Ask the person running the server to extract the openhouse release zip again to a short folder '
                           'and restart it with --lhtool set to that lhtool.exe.'),
    (replay.SELECTED_ALTERNATIVE, 'Ask the person running the server to restart it with --lhtool set to that tool.'),
    (replay.DRIVER_HELP, 'Ask the person running the server to restart it with --lhtool set to the lhtool.exe '
                         'built with it, with the BUILD.json or VERSION.txt from that build beside it.'),
    (replay.VERSION_FILE_HELP, 'Ask the person running the server to put the BUILD.json or VERSION.txt from the '
                               'same build beside that lhtool.exe, then restart it.'),
    ('Replaying anyway because you selected it.', 'Replaying anyway because the server was started with it.'),
    ('Choose a new folder with --out.', 'Choose a new name for out.'),
    ('Supply --map "A:device=B:device" or --confirm-role ROLE.',
     'Supply mappings such as A:device=B:device, or a unique body role in roles.'),
    ('Use --map "A:device=B:device" for each pair.', 'Write each entry of mappings as A:device=B:device.'),
    ('Use --map for the exact pair.', 'Use mappings for the exact pair.'),
    ('Choose one positive clip number or --active-only.', 'Choose one positive clip number or active_only.'),
    ('Choose one of --from/--to, --clip or --active-only.', 'Choose one of start and end, clip or active_only.'),
    ('Use --from and --to with finite seconds and 0 <= from < to.',
     'Use start and end with finite seconds and 0 <= start < end.'),
    ('Choose a new .zip with --out.', 'Choose a new .zip name for out.'),
    ('Use --room only with a loose recording.', 'Use room only with a loose recording.'),
    ('roommap.json with --room.', 'roommap.json as room.'),
    ('Choose a drive with more space using --scratch-dir or Advanced.', 'Free space on the drive of the output root.'),
    ('Retry or choose another folder.', 'Retry shortly.'),
    ('Choose a supported catalog or rebuild in a new folder.', 'Ask the person running the server to check it.'),
    ('Choose another catalog folder.', 'Ask the person running the server to check it.'),
    ('Choose a new catalog folder.', 'Ask the person running the server to check it.'),
]
CONFLICT = 'Choose a separate catalog or comparison folder.'
TESTED = re.compile(r'--from (\S+) --to (\S+)')
# A path separator, a quote (Python echoes data in quotes), a drive or a serial: the text is not fixed.
UNSAFE = re.compile(r'''[\\/'"`]|(?<!\w)[A-Za-z]:(?!device\b)|''' + anonymize.SERIAL.pattern, re.IGNORECASE)


def _wording(text, tool):
    for old, new in WORDING:
        text = text.replace(old, new)
    text = TESTED.sub(r'start=\1 end=\2', text)
    if CONFLICT in text:
        text = text.replace(CONFLICT, 'Choose another folder for out.' if tool == 'compare_sessions' else
                            'Ask the person running the server to move it, or to choose another --output-root.')
    return text


def _public(text, names=()):
    """One rule for every anonymous error: fixed text without a path, drive, quote, serial or roster name."""
    text = text.replace(replay.RELEASES, '')
    lowered = text.lower()
    # Names shorter than three characters would match ordinary words.
    return not UNSAFE.search(text) and not any(name.lower() in lowered for name in names if len(name) >= 3)


def _message(error, anonymous, tool=None):
    if isinstance(error, mcp_help.ReportNotFound):
        return str(error)  # only names of report folders this server made itself
    if isinstance(error, replay.LHToolError):
        text = error.recovery if anonymous else str(error)
    elif isinstance(error, (OSError, replay.SteamVRRunning, replay.RoomChanged)):
        text = cli.error_message(error, anonymous) or cli.error_message(error, True)
    elif isinstance(error, ValueError):
        # InputError, OldReport and the trim, compare and catalog checks: fixed text written in this repository.
        text = str(error)
    else:
        text = ''
    if text in FIXED:
        return text
    text = _wording(text, tool)
    if not text or anonymous and not _public(text, _CALL.names):
        return GENERIC
    return text


def _json(data):
    return json.dumps(data, separators=(',', ':'), allow_nan=False)


class Responses:
    """One bounded text block, including JSON escaping on the wire. Page a stable snapshot."""
    def __init__(self, anonymous):
        self.mode = MODE[anonymous]
        self.pages = {}
        self.lock = Lock()

    def error(self, message):
        return CallToolResult(is_error=True, content=[TextContent(type='text', text=_json(
            dict(mode=self.mode, error=message[:600])))])

    def run(self, fn, args):
        cursor = args.pop('cursor', None)
        key = (fn.__name__, args)
        if cursor is None:
            data = fn(**args)
            text = _json(data)
            if len(text) <= 18500:
                encoded = _json(dict(mode=self.mode, data=data, next_cursor=None))
                if len(_json(encoded)) <= 18500:
                    return encoded
            offset = 0
            token = uuid4().hex
            with self.lock:
                if len(self.pages) >= 4:
                    self.pages.pop(next(iter(self.pages)))
                self.pages[token] = (key, text)
        else:
            token, _, index = cursor.partition('.')
            with self.lock:
                expected, text = self.pages.get(token, (None, ''))
            if expected != key or not re.fullmatch('[0-9]{1,12}', index) or int(index) >= len(text):
                raise replay.InputError('Invalid or expired cursor. Repeat the first request.')
            offset = int(index)
        end = min(offset + 15000, len(text))
        while True:
            more = f'{token}.{end}' if end < len(text) else None
            encoded = _json(dict(mode=self.mode, json_chunk=text[offset:end], next_cursor=more))
            if len(_json(encoded)) <= 18500:
                return encoded
            end = (offset + end) // 2


@dataclass
class Job:
    cancel: Event = field(default_factory=Event)
    begun: bool = False  # the worker has it, also before the first progress message
    status: dict = field(default_factory=lambda: dict(state='queued', progress=0.0))


class Jobs:
    def __init__(self, paths, anonymous):
        self.paths = paths
        self.anonymous = anonymous
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.jobs = {}
        self.lock = Lock()

    def close(self):
        with self.lock:
            for job in self.jobs.values():
                job.cancel.set()
        self.pool.shutdown(cancel_futures=True)

    def start(self, source, room, pre, post, replay_priority):
        if source != 'demo':
            self.paths.capture(source, room)
        elif room is not None:
            raise replay.InputError('The demo uses a synthetic room.')
        activity.check_buffer(pre, post)
        key = uuid4().hex
        with self.lock:
            job = self.jobs[key] = Job()
            self.pool.submit(self.run, job, key, source, room, pre, post, replay_priority)
        return dict(job_id=key)

    def status(self, key, cancel=False):
        with self.lock:
            if key not in self.jobs:
                raise replay.InputError('Unknown job ID.')
            job = self.jobs[key]
            if cancel and job.status['state'] in ('queued', 'running'):
                job.cancel.set()
                job.status['cancel_requested'] = True
                if not job.begun:  # Else the worker says it, once its folders are gone.
                    job.status.update(state='cancelled', stage='Cancelled')
            return dict(job.status, job_id=key)

    def run(self, job, key, source, room, pre, post, replay_priority):
        _CALL.names = _names(dict(source=source, room=room))

        def update(**fields):
            with self.lock:
                job.status.update(fields)

        with self.lock:
            job.begun = True
        watch = None
        try:
            replay.check_cancel(job.cancel.is_set)
            out = self.paths.check('report-' + key, output=True)
            if out.exists() or out.is_symlink():
                raise FileExistsError()
            # The report folder exists, held and empty, from the start. Every stage, every replay second and
            # the step right before publication check it and the working folder again.
            with self.paths.folder(out) as verify, self.paths.work() as (scratch, check):
                watch = Watch(verify, check, cancel=job.cancel.is_set)
                messages = []  # fixed sentences: the recording was cut off, or only its driver log is incomplete

                def progress(label, fraction):
                    if fraction < 1:
                        replay.check_cancel(watch)
                    update(state='running', stage=_wording(label, 'run_report')[:512], progress=fraction)
                    if label == replay.DRIVER_LOG_NOTE:
                        messages.append(label)  # the next stage replaces it in a moment

                if source == 'demo':
                    demo.run(out, progress, watch, scratch_dir=scratch, no_cache=self.paths.no_cache,
                             cache_root=self.paths.cache_root)
                else:
                    path, selected = self.paths.capture(source, room)
                    ran = cli.run_all(path, out, self.anonymous, progress, watch, room=selected,
                                      lhtool=self.paths.executable(), scratch_dir=scratch, pre_roll=pre,
                                      post_roll=post, no_cache=self.paths.no_cache, cache_root=self.paths.cache_root,
                                      replay_priority=replay_priority, granted=self.paths.granted)
                    if ran.recording_note == replay.CUT_OFF_NOTE:
                        messages.append(ran.recording_note)
            update(state='complete', report=out.name, index=f'{out.name}/index.html', progress=1.0, messages=messages)
        except replay.RunCancelled:
            if watch is not None and watch.moved:
                update(state='failed', error=MOVED)
            else:
                update(state='cancelled', stage='Cancelled')
        except Exception as error:
            update(state='failed', error=_message(error, self.anonymous, 'run_report'))


def _read_plain(path):
    """The bytes of one regular file with a single link, read from that same file. None if absent."""
    for _ in range(41):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise replay.InputError(UNVERIFIABLE)
        try:
            with path.open('rb') as stream:
                if os.path.samestat(os.fstat(stream.fileno()), info):
                    return stream.read()
        except (PermissionError, FileNotFoundError):
            pass  # Windows briefly denies access while a writer replaces the file.
        time.sleep(.025)
    raise replay.InputError('Unverifiable sessions.json. File locked or inaccessible. Retry when available.')


class Library:
    """Read and add through the catalog module, the same functions and lock as walkthrough catalog."""
    def __init__(self, paths, anonymous):
        self.paths = paths
        self.anonymous = anonymous

    def entries(self):
        """Read sessions.json only as a plain file inside the held catalog folder, never through a link."""
        folder = self.paths.catalog
        try:
            folder.lstat()
        except FileNotFoundError:
            return {}
        try:
            with self.paths.hold(folder):
                data = _read_plain(folder / 'sessions.json')
        except replay.InputError as error:
            raise replay.InputError(UNVERIFIABLE) from error
        return {} if data is None else catalog.parse(data)['sessions']

    def masked(self, entries):
        """Turn stored paths outside the allowed roots into relative stand-ins the catalog reader never probes."""
        hidden = {}

        def mask(value):
            return value if self.paths.granted(value) else hidden.setdefault(value, f'unverifiable-{len(hidden) + 1}')

        result = {}
        for key, entry in entries.items():
            copies = []
            for item in entry['copies']:
                item = dict(item, source=mask(item['source']))
                if 'report' in item:
                    item['report'] = mask(item['report'])
                copies.append(item)
            result[key] = dict(entry, copies=copies)
        return result, {v: k for k, v in hidden.items()}

    def detail(self, key, entry, masked, restore):
        # The same projection as walkthrough catalog show, with the original stored paths.
        state = catalog.status(key, masked)
        state['stale_sources'] = [restore.get(p, p) for p in state['stale_sources']]
        state['unverifiable_reports'] = [restore.get(p, p) for p in state['unverifiable_reports']]
        row = entry.copy()
        row.update(state)
        if message := catalog.warning(state):
            row['warning'] = message
        row['bindings'] = entry['copies']
        return row

    def read(self, session=None):
        entries = self.entries()
        if session is not None:
            if not 1 <= session <= len(entries):
                raise replay.InputError('Use a session number from catalog_list.')
            key = list(entries)[session - 1]
            entries = {key: entries[key]}
        masked, restore = self.masked(entries)
        if self.anonymous:
            rows = json.loads(catalog.summary(masked, session or 1))
        else:
            rows = [dict(session=number, sha256=key, **self.detail(key, entries[key], masked[key], restore))
                    for number, key in enumerate(entries, 1)]
        if session is not None:
            return dict(rows[0], session=session)
        return rows

    def add(self, source, room, report_dir):
        path, _ = self.paths.capture(source, room, allow_missing_map=True)
        room = self.paths.check(room) if room is not None else None
        stem = replay._capture_stem(path.name) or path.stem
        # catalog.add also links a report beside the source when none was supplied.
        candidate = (self.paths.report(report_dir) if report_dir is not None
                     else self.paths.report_path(path.with_name(stem + '-walkthrough')))
        if report_dir is not None and inventory.report_set(candidate)[0].get('anonymized'):
            raise replay.InputError(ANONYMIZED)
        # Refuse a linked catalog before writing, then keep the folder held through the CLI's writer.
        self.entries()
        with self.paths.folder(self.paths.catalog) as verify:
            watch = Watch(verify)
            with watch.stopping():
                key, entry, duplicate = catalog.add(self.paths.catalog, path, room=room, cancel=watch,
                                                    report_dir=candidate if report_dir is not None else None)
        number = list(self.entries()).index(key) + 1
        masked, _ = self.masked({key: entry})
        # The same warnings, in the same order, as walkthrough catalog add.
        warnings = []
        if entry['map_mismatch']:
            warnings.append('WARNING: map mismatch. This recording has been seen with different room maps.')
        if catalog.invalid_map(entry):
            warnings.append('WARNING: this recording has an invalid room map on file. ' + catalog.map_reason(entry))
        missing = any(item['map_source'] == 'missing' for item in entry['copies'])
        if missing:
            warnings.append('A copy lacks a matching room map. Supply one before replay.')
        state = catalog.status(key, masked[key])
        if message := catalog.warning(state):
            warnings.append(message)
        if state.get('cut_off'):
            warnings.append(replay.CUT_OFF_CARD)
        result = dict(session=number, duplicate=duplicate, map_mismatch=entry['map_mismatch'],
                      map_invalid=catalog.invalid_map(entry), map_missing=missing, warnings=warnings)
        if not self.anonymous:
            result['sha256'] = key
        return result


def _prompts(server):
    # The wheel maps the source docs directory to walkthrough.prompts.
    package = Path(__file__).parent
    doc = package / 'prompts' / 'ai-prompts.md'
    if not doc.is_file():
        doc = package.parent / 'docs' / 'ai-prompts.md'
    text = doc.read_text(encoding='utf-8')
    safety = text.split('## Shared safety block', 1)[1].split('```text', 1)[1].split('```', 1)[0].strip()
    sections = re.findall(r'^### (P\d\d) ([^\n]+)\n.*?```text\n(.*?)\n```', text, re.M | re.S)
    tools = [
        'catalog_list catalog_show get_findings', 'catalog_list catalog_show',
        'preflight catalog_add compare_sessions', 'compare_sessions catalog_show', 'timeline suggest_clips trim',
        'get_findings get_section', 'disk_inventory', 'catalog_list disk_inventory preflight',
        'get_findings get_section timeline', 'get_section compare_sessions', 'ab_compare compare_sessions',
        'get_section', 'timeline get_section', 'get_section', 'get_section',
        'timeline suggest_clips', 'get_section timeline', 'get_findings get_section',
        'compare_sessions catalog_show', 'get_section', 'get_section compare_sessions',
    ]
    if [p for p, _, _ in sections] != [f'P{i:02}' for i in range(1, 22)]:
        raise ValueError('Check the numbered prompts in ai-prompts.md.')

    def register(name, title, body, related):
        @server.prompt(name=name, description=title)
        def prompt() -> str:
            return f'{safety}\n\n{name} {title}\n{body}\n\nRelevant tools: {related}. Ask before writing.'

    for (name, title, body), related in zip(sections, tools, strict=True):
        register(name, title, body, related)


def _clip_result(message, start, end):
    # Only the first line of the successful CLI announcement is public. The second
    # contains the private destination. A retry may have extended the final cut.
    detail = message.partition('\n')[0]
    match = re.fullmatch(r'Clip (\d+) \[([\d.]+), ([\d.]+)\) s, warm-up ([\d.]+) s'
                         r'(?: from recording start)?\. Replay parity (PASS|unvalidated).*', detail)
    if not match:
        raise replay.InputError('Clip written. Check validation.txt inside the private zip for cut details.')
    first, last, warmup = map(float, match.group(2, 3, 4))
    visible = dict(start_s=first, end_s=last)
    requested = visible if start is None else dict(start_s=start, end_s=end)
    return dict(clip=int(match[1]), requested=requested, comparison=visible,
                actual=dict(start_s=round(first - warmup, 6), end_s=last),
                warmup_s=warmup, parity=match[5], details=detail)


def _sampling(run, number):
    # As in ab.compare, count distinct polls across all devices, including invalid poses.
    times = np.unique(np.concatenate([device['t'] for device in run.values()]))
    duration = float(times[-1] - times[0])
    hz = (len(times) - 1) / duration if duration else 0.
    warning = ab.rate_warning(hz)
    summary = f'Run {number}: {duration:.1f} s, polled at {hz:.1f} Hz, devices {len(run)}{warning}'
    return dict(duration_s=duration, hz=hz, warning=warning, summary=summary)


def _inventory(roots, cancel):
    return inventory.inventory(list(roots), cancel)


def _request_cancelled():
    """Raise inside a tool's worker thread once the client has cancelled that request."""
    from anyio import from_thread

    try:
        from_thread.check_cancelled()
    except (AttributeError, RuntimeError):
        pass  # an older SDK stack, or a direct call outside the SDK's worker thread


def _server(paths, anonymous, jobs, wire=None, scans=None):
    scans = scans or mcp_help.Scans(_inventory, listing=inventory.listing)
    responses = Responses(anonymous)
    library = Library(paths, anonymous)
    schemas = {}

    class Server(MCPServer):
        async def run_stdio_async(self):
            if wire is None:
                return await super().run_stdio_async()
            # As the SDK does, but JSON-RPC goes to the private duplicate of the original stdout.
            stream = anyio.wrap_file(TextIOWrapper(os.fdopen(wire, 'wb', closefd=False), encoding='utf-8'))
            async with stdio_server(stdout=stream) as (read_stream, write_stream):
                await self._lowlevel_server.run(read_stream, write_stream,
                                                self._lowlevel_server.create_initialization_options())

        async def call_tool(self, name, arguments, context=None):
            try:
                # Check the wire types before the SDK can coerce strings to lists, numbers or booleans.
                if name in schemas:
                    schemas[name].model_validate(arguments)
                return await super().call_tool(name, arguments, context)
            except (ToolError, ValidationError) as error:
                # SDK validation errors can contain the raw argument, even on anonymous calls. Name only
                # this server's own tools, arguments and limits.
                return responses.error(mcp_help.argument_error(name, schemas, error))

    server = Server('Walkthrough', log_level='WARNING', instructions=(
        f'Results use {responses.mode} mode. Use closed copies only. Relative paths start at the output root. '
        'For json_chunk repeat the same tool and arguments with cursor=next_cursor until null, '
        'then join the fragments and parse JSON. Ask before running jobs or writing files.'))

    def tool(fn):
        params = signature(fn).parameters
        schemas[fn.__name__] = create_model(
            fn.__name__, __config__=ConfigDict(extra='forbid', strict=True, str_max_length=32767),
            **{key: (p.annotation, ... if p.default is p.empty else p.default) for key, p in params.items()})

        # The 2.x SDK executes synchronous tools in worker threads, including encoding and hashing.
        @wraps(fn)
        def run(**args):
            _CALL.names = _names(args)
            try:
                return responses.run(fn, args)
            except Exception as error:
                return responses.error(_message(error, anonymous, fn.__name__))

        return server.tool(structured_output=False)(run)

    def load(folder, timeline=False):
        data = _snapshot(paths.report(folder), anonymous)
        if timeline and data.timeline is None:
            raise replay.InputError('No matching Timeline. Build a fresh report.')
        return data

    @tool
    def preflight(source: str, room: str | None = None, cursor: str | None = None):
        """Check a closed recording and paired map without replay. Use source='demo' for synthetic input."""
        if source == 'demo' and room is None:
            return dict(synthetic=True, duration_s=demo.DURATION_S, replay_required=False)
        path, selected = paths.capture(source, room)
        stages = []
        with paths.work() as (work, check):
            watch = Watch(check)
            with watch.stopping():
                inputs, _, duration = replay.preflight(path, work, paths.executable(),
                                                       lambda label, _: stages.append(_wording(label, 'preflight')), watch,
                                                       room_override=selected, anonymize=anonymous)
            return dict(duration_s=duration, scratch_bytes=replay.scratch_needed(inputs, duration), checks=stages)

    @tool
    def run_report(source: str, room: str | None = None, pre_roll: Seconds = activity.PRE,
                   post_roll: Seconds = activity.POST, replay_priority: ReplayPriority = 'normal'):
        """Start a report in a fresh directory. Use 'demo' for the fixed synthetic session. Poll job_status."""
        return jobs.start(source, room, pre_roll, post_roll, replay_priority)

    @tool
    def job_status(job_id: str):
        """Return state, stage, fractional progress, final paths relative to the output root, and messages about the recording, such as that it was cut off."""
        return jobs.status(job_id)

    @tool
    def cancel_job(job_id: str):
        """Request cancellation at the next safe stage. Poll job_status for the final outcome."""
        return jobs.status(job_id, cancel=True)

    @tool
    def get_findings(report: str, cursor: str | None = None):
        """Read the symptom-first index findings with roles and evidence links from report JSON."""
        data = load(report)
        return data.shown([[asdict(row), role, link] for row, role, link in findings.summarize(*data.reports)])

    @tool
    def get_section(report: str, section: Section, cursor: str | None = None):
        """Page one JSON report section. Pass the stem without .json. No HTML is read."""
        data = load(report, section == 'timeline')
        if section in REPORTS:
            return data.shown(data.reports[REPORTS.index(section)])
        if data.optional[section] is None:
            raise replay.InputError(f'This report has no {section} section. Build a fresh report.')
        return data.shown(data.optional[section])

    @tool
    def timeline(report: str, cursor: str | None = None):
        """Page the recording-clock timeline, including quiet intervals and per-device activity bins."""
        data = load(report, True)
        return data.shown(data.timeline)

    @tool
    def suggest_clips(report: str, cursor: str | None = None):
        """Read ranked Timeline clips, then highlights. Clip numbers start at one across both lists. unplaced_problems counts problems without a recording time."""
        data = load(report, True)
        keys = ('duration_s', 'pre_roll_s', 'post_roll_s', 'unplaced_problems', 'clips', 'highlights')
        return data.shown({k: data.timeline[k] for k in keys if k in data.timeline})

    @tool
    def trim(source: str, out: str, start: Seconds | None = None, end: Seconds | None = None,
             clip: Index | None = None, active_only: bool = False, pre_roll: Seconds | None = None,
             post_roll: Seconds | None = None, room: str | None = None, no_validate: bool = False,
             replay_priority: ReplayPriority = 'normal', cursor: str | None = None):
        """Create private raw clips inside clips/ under the output root. Give [start,end) seconds or clip and a new out such as clips/new.zip, or active_only and a new directory such as clips/run1. Check actual bounds for extra warm-up, and read messages. Raw files contain identifiers even in anonymous mode."""
        path, selected = paths.capture(source, room)
        target = paths.clip(out)
        tool_path = paths.executable() if not no_validate or active_only or clip is not None else None
        messages = []
        # The destination folder stays held and is checked on every poll, including right before each rename.
        with paths.folder(target if active_only else target.parent) as verify, paths.work() as (work, check):
            watch = Watch(verify, check)

            def progress(label, fraction):
                watch.progress(label, fraction)
                if label == replay.CUT_OFF_NOTE:
                    messages.append(label)  # the command line prints it too

            with watch.stopping():
                result = cutting.trim(path, target, start=start, end=end, clip=clip, active_only=active_only,
                                      pre_roll=pre_roll, post_roll=post_roll, room=selected, no_validate=no_validate,
                                      scratch_dir=work, lhtool=tool_path, progress=progress, cancel=watch,
                                      announce=messages.append, anonymize=anonymous, no_cache=paths.no_cache,
                                      cache_root=paths.cache_root, replay_priority=replay_priority)
        clips = [_clip_result(message, start, end) for message in messages if message.startswith('Clip ')]
        # Other CLI lines, such as the active-only warning about untimed problems: fixed text and counts.
        other = [message for message in messages
                 if not message.startswith('Clip ') and (not anonymous or _public(message))]
        return dict(private_recordings=len(result), parity_checked=bool(result) and not no_validate,
                    clips=clips if result else [], messages=other)

    @tool
    def catalog_list(cursor: str | None = None):
        """List catalog sessions. Unavailable stored paths count as unverifiable."""
        return library.read()

    @tool
    def catalog_show(session: Index, cursor: str | None = None):
        """Read one numbered catalog session, including copy and report checks."""
        return library.read(session)

    @tool
    def catalog_add(source: str, room: str | None = None, report: str | None = None):
        """Index a closed source without replay through the CLI's catalog writer. A loose recording without a map is added with a warning. A linked report must be private, not anonymized."""
        return library.add(source, room, report)

    @tool
    def compare_sessions(a: str, b: str, mappings: list[str] | None = None, roles: list[str] | None = None,
                         out: str | None = None, cursor: str | None = None):
        """Compare report directories. Confirm each pair as A:device=B:device or a unique role. Never infer identity from alias order. Optional out saves compare.json and compare.html in a new folder."""
        folders = [paths.report_path(folder) for folder in (a, b)]
        target = paths.check(out, output=True) if out is not None else None
        # Only after every path has passed its checks.
        for folder, argument in zip(folders, 'ab'):
            paths.found(folder, argument)
        sides = [_snapshot(folder, anonymous, verdict=True) for folder in folders]
        pairs = mappings or []
        if anonymous and pairs:
            # Translate only explicitly confirmed aliases, exactly as get_section shows them. Keep private
            # room and build evidence intact for compare.analyze; never infer a physical pair from labels.
            names = [dict(zip(side.reports[0]['devices'], side.private[0]['devices'], strict=True))
                     for side in sides]
            confirmed = compare.pairs(*[dict.fromkeys(side, {}) for side in names], pairs, ())
            pairs = [f'A:{names[0][x]}=B:{names[1][y]}' for x, y, _ in confirmed]
        data = compare.analyze(sides[0].private, sides[1].private, pairs, roles or ())
        for pair in data['pairs']:
            for station in pair['bases']:
                station['base'] = report.station_name(station['base'])
        if target is not None:
            # Check the parent again after the analysis, and hold the new folder while both files are written.
            with paths.folder(target.parent):
                compare.write(data, target, hold=paths.hold)
            return dict(data, saved=target.relative_to(paths.out).as_posix())
        return data

    @tool
    def disk_inventory(folders: Annotated[list[str], Field(min_length=1)], cursor: str | None = None):
        """Dry run only. Group equal file and capture contents. Never delete or move anything. Reads every file, so a large folder takes minutes: an identical call joins the pass that is already running or reuses its result for a minute, and cancelling the request stops the pass."""
        rows = scans.rows([paths.check(folder) for folder in folders], _request_cancelled)
        groups = {}

        def group(digest):
            return groups.setdefault(digest, len(groups) + 1) if digest else None

        # As in catalog disk, an unreadable file has no hash and never matches another file.
        files = [dict(file=i if anonymous else str(path), kind=kind, bytes=size,
                      file_group=group(digest), capture_group=group(capture),
                      physical_group=group(inventory.identity(path)) if digest else None)
                 for i, (path, kind, size, digest, capture) in enumerate(rows, 1)]
        return dict(dry_run=True, listed_bytes=sum(row[2] for row in rows),
                    unique_bytes=sum({row[3]: row[2] for row in rows if row[3] is not None}.values()),
                    unreadable=sum(row[3] is None for row in rows), files=files)

    @tool
    def ab_compare(files: Annotated[list[str], Field(min_length=1)], still: bool = False,
                   cursor: str | None = None):
        """Score pose CSVs. Keep each run's sampling warning with its metrics. Use still for stationary jitter."""
        checked = [paths.check(path) for path in files]
        runs = [ab.load(path) for path in checked]
        sampling = [_sampling(run, i) for i, run in enumerate(runs, 1)]
        devices = sorted({key for run in runs for key in run}, key=lambda k: (k[1], k[0]))
        _CALL.names.update(name for name, _ in devices if len(name) >= 3)
        labels = anonymize.device_labels(name for name, _ in devices)
        score = ab.still_metrics if still else ab.motion_metrics
        rows = []
        for name, kind in devices:
            values = []
            for run in runs:
                poses = run.get((name, kind))
                values.append(None if poses is None else
                              {k: v if math.isfinite(v) else None for k, v in score(poses).items()})
            rows.append(dict(device=name, kind=kind if kind in ab.CLASS_NAMES.values() else 'unknown', runs=values))
        if anonymous:
            rows = anonymize.apply(None, labels, data=rows)
        # A device name in the CSV must never rewrite the CLI's sampling warning.
        for row in rows:
            for metrics, rate in zip(row['runs'], sampling):
                if metrics is not None:
                    metrics.update(rate)
        return rows

    @tool
    def radio_summary(cursor: str | None = None):
        """Read Walkthrough's saved radio history the way its app and page show it (the newest 90 days): readings, days with readings, per receiver the day and evening channel readings and sync health, and per period whether a channel split can be suggested, with the reason when not. Read only: never reads openhouse logs or changes the history."""
        events, limited = radio_history.view_events(paths.radio_history)
        data = radio_history.summary(events)
        names = radio_page.names_for(events, anonymous)
        data['receivers'] = {names[serial]: row for serial, row in data['receivers'].items()}
        # The same call as radio suggest, the app and the page. Settings problems are fixed text, never the file.
        split, error = radio_page.suggestion(events, paths.radio_settings)
        if error is None and split is None:
            error = 'No channel-loss readings yet, so there is no suggestion.'
        reasons = split['reasons'] if split is not None else dict.fromkeys(('day', 'evening'), error)
        data['enough_for_split'] = {period: reason is None for period, reason in reasons.items()}
        data['split_reasons'] = reasons
        data['split'] = radio_page.split_details(split, names) if split is not None else None
        data['limited_to_days'] = radio_history.VIEW_DAYS if limited else None
        data['note'] = (radio_page.NO_ROWS + '. ' + radio_page.NO_ROWS_HELP) if not data['channel_readings'] else None
        if not anonymous and events:
            data['first'], data['last'] = (radio_history.stamp(events[i]['time']) for i in (0, -1))
        if anonymous and anonymize.SERIAL.search(_json(data)):
            raise RuntimeError('An identifier remains in the radio summary.')
        return data

    _prompts(server)
    return server


@contextmanager
def _isolated(folder):
    # Serve is a dedicated stdio process. Keep implicit CLI lookups and temporary files
    # (including catalog.inspect) inside a fresh directory, even if the client sets HOME.
    # Each replay finds SteamVR through STEAMVR_PATH, so it takes its size corrections from the copy made here.
    env = replay._offline_env(folder, model_scale.read())
    keys = ('APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR', 'LH_STEAM_ROOT', 'LH_STEAM_CONFIG_DIR',
            'STEAMVR_PATH', 'LH_NO_STOCK_HMD', 'LH_TELEMETRY_PORT', 'LH_NO_BASESTATION_POWER')
    saved = {k: os.environ.get(k) for k in keys}
    old_temp = tempfile.tempdir
    try:
        os.environ.update({k: env[k] for k in keys})
        tempfile.tempdir = env['TEMP']
        yield
    finally:
        tempfile.tempdir = old_temp
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _divert_stdout():
    """Give JSON-RPC a private copy of stdout and point fd 1 at stderr for the rest of the process.

    Library prints from jobs, worker threads and child processes then never reach the wire, also after
    a client disconnects while a job is still finishing. The SDK alone restores fd 1 when it stops serving.
    """
    sys.stdout.flush()
    wire = os.dup(1)
    try:
        os.dup2(2, 1)
    except OSError:
        sink = os.open(os.devnull, os.O_WRONLY)
        os.dup2(sink, 1)
        os.close(sink)
    if os.name == 'nt':
        _kernel32.SetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF), msvcrt.get_osfhandle(1))
    return wire


def serve(args):
    paths = Paths(args)
    anonymous = not args.show_identifiers
    jobs = Jobs(paths, anonymous)
    wire = _divert_stdout()
    try:
        with ExitStack() as stack:
            scratch = Path(stack.enter_context(safe_tree.TemporaryFolder(dir=paths.out, anonymize=anonymous)))
            stack.enter_context(paths.hold(scratch))
            stack.enter_context(_isolated(scratch))
            # Snapshots and other temporary files go to the held scratch, and working folders below it.
            stack.enter_context(paths.hold(Path(tempfile.gettempdir())))
            paths.scratch = scratch
            scans = mcp_help.Scans(_inventory, listing=inventory.listing)
            try:
                _server(paths, anonymous, jobs, wire, scans).run(transport='stdio')
            finally:
                scans.close()
                jobs.close()
    except KeyboardInterrupt:
        return 130
    return 0
