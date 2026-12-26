"""The size corrections that SteamVR keeps for trackers, controllers and headsets, for a replay as right as the live driver.

SteamVR's lighthouse_scale.json says how much larger or smaller a model really is than its stored sensor layout, such as
1.0034 for a VIVE Tracker 3.0. The live driver applies that, and lhtool looks for the file in the same place. A replay never
sees the real SteamVR folder. It gets a copy of this one file for each SteamVR driver that has one, and nothing else.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from . import replay, safe_tree

FILE = 'lighthouse_scale.json'
BYTES = 1_000_000  # the real one has 14 kB
DRIVERS = 64
MISSING = ('Size corrections: none. The live driver corrects the size of some trackers and headsets with a file from SteamVR. '
           'Walkthrough could not read that file on this PC, so positions in this replay can be up to about a centimeter off.')
ONE_SIDE = ("Only report {side} has SteamVR's size corrections for trackers and headsets. That alone moves positions by up to "
            'about a centimeter, and an interruption or a jump can start or end at another moment. Open both recordings again to rule it out.')
# What lhtool writes for each device it corrects.
APPLIED = re.compile(r'applying scale (\d{1,2}\.\d{1,6}) from reference object (.*\S)')
# The file can have been edited, and a name in it can be anybody's. A report keeps only the names of SteamVR's own file.
MODELS = frozenset(('HTC Wand (all)', 'HTC Tracker 1/2', 'HTC Tracker 3', 'Vive Knuckles Left (MP)', 'Vive Knuckles Right (MP)',
                    'Vive Pro HMD', 'Vive HMD', 'Valve Index HMD', 'Tundra Tracker'))
OTHER = 'another model'


def _runtimes():
    """The folders that can be the user's SteamVR, in the order in which openhouse looks."""
    if root := os.environ.get('STEAMVR_PATH'):
        return [root]
    found = replay._vrpaths()
    if found is None:
        default = replay._steam_default()
        return [str(default)] if default else []
    return found[0]


def _content(path):
    """The bytes of one correction file, or None when it is missing, a link, too large or not a JSON object."""
    data = path and replay._read_small(path, BYTES)
    try:
        return data if data and isinstance(json.loads(data.decode('utf-8-sig')), dict) else None
    except (ValueError, RecursionError):
        return None


def read():
    """{driver folder: content} of the correction files in the user's SteamVR. Empty without SteamVR or a usable file."""
    for root in _runtimes():
        try:
            names = sorted(os.listdir(replay.local_path(Path(root, 'drivers'))))[:DRIVERS]
        except (OSError, ValueError, RuntimeError):
            continue
        found = {name: data for name in names
                 if (data := _content(replay._driver_in(root, ('drivers', name, 'resources', FILE)))) is not None}
        if found:
            return found
    return {}


def places(files, steamvr):
    """Where each file belongs below a SteamVR folder."""
    return {steamvr / 'drivers' / name / 'resources' / FILE: data for name, data in files.items()}


def put(files, steamvr):
    """Write the files into a replay's private SteamVR folder."""
    for path, data in places(files, steamvr).items():
        safe_tree.make_dir(path.parent)
        path.write_bytes(data)


def digests(files):
    """What a saved replay is known by, besides the recording, the room map and the tool."""
    return [[name, hashlib.sha256(data).hexdigest()] for name, data in sorted(files.items())]


def watch(rows, used):
    """Hand a replay's events on, and note in used what lhtool says it corrected: {the model's name in the file: factor}."""
    for row in rows:
        if 'applying scale' in row[2] and (match := APPLIED.search(row[2])):
            used[match[2] if match[2] in MODELS else OTHER] = float(match[1])
        yield row


def line(section):
    """One line for the details of a report, from its replay section, or None when there is nothing to say."""
    kept = section.get('model_scale') if section else None
    return MISSING if isinstance(kept, dict) and kept.get('available') is False else None


def differ(a, b):
    """A warning when only one of two reports has corrections, from their replay sections, or None.

    A report from before they were kept was made without. One whose lhtool found no device to correct can be either.
    """
    def corrected(section):
        kept = section.get('model_scale') if section else None
        return bool(kept.get('used')) or (None if kept.get('available') else False) if isinstance(kept, dict) else False

    sides = corrected(a), corrected(b)
    return ONE_SIDE.format(side='AB'[sides.index(True)]) if set(sides) == {True, False} else None
