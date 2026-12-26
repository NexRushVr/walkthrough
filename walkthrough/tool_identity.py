"""Which lhtool made a report, and which openhouse version was running live in that session.

The two are not the same: a report shows what lhtool computes from the recording, not what the live driver did. The
same recordings replayed with two versions can differ by many interruptions, so a report has to name its tool.
"""
import re
import stat

from . import log_stretch, replay

NUMBER = re.compile(r'\d{1,6}\.\d{1,6}\.\d{1,6}')
LIVE = re.compile(rf'{NUMBER.pattern}(?:-[0-9a-f]{{7,40}})?(?:-dirty)?')
# What a shared copy says instead of the part after the release number, which is one person's own build.
OWN = ', own build'
KEPT = re.compile(rf'{LIVE.pattern}|{NUMBER.pattern}{OWN}')
CODE = re.compile(r'[0-9a-f]{8}')
# The driver's own first lines in each session, since release 1.0.2.
STARTED = re.compile(rf'\] openhouse ({LIVE.pattern}): ')
LOGS = 'openhouse.txt', 'openhouse.previous.txt'

SAME_VERSION = ('Both files say version {version}, but they are different files. They can hold different code, or the same code '
                'built with other options.')
TWO_TOOLS = 'Two different replay tools made these reports'
AGAIN = 'The difference can come from the tools. Open both recordings again with the same replay tool.'
NOT_KNOWN = 'We cannot verify that the same replay tool made both reports. {why} Compare the private originals.'
ONE_VERSION = 'Both say version {version}, but a shared copy does not keep the file code.'
NO_VERSION = 'A shared copy keeps only the version, and it is not known here.'
OWN_LIVE = ('Both recordings come from an own build of openhouse {number}. A shared copy does not say whether it was the '
            'same one.')


def about_tools(line):
    """Whether this line of a comparison says that two replay tools made the reports, or may have made them."""
    return line.startswith((TWO_TOOLS, NOT_KNOWN.partition(' {')[0]))


def file_version(tool):
    """The X.Y.Z that the lhtool.exe itself carries in its Windows version details, or None. Never starts it."""
    info = replay._physical_entry(tool, stat.S_ISREG)
    if not info or info.st_size > replay.DRIVER_BYTES:
        return None
    data = tool.read_bytes()
    found = set()
    for key in ('ProductVersion', 'FileVersion'):
        # Pairs of zero-ended UTF-16 texts, each padded with zeros to four bytes.
        for match in re.finditer(re.escape(f'{key}\0'.encode('utf-16le')), data):
            text = data[match.end():match.end() + 80].decode('utf-16le', 'replace').lstrip('\0').partition('\0')[0]
            if NUMBER.fullmatch(text):
                found.add(text)
    return found.pop() if len(found) == 1 else None


def tool(path, digest):
    """What a report keeps about its replay tool: the version it says and the start of its SHA-256. Never its path."""
    beside = replay.lhtool_build(path)
    version = file_version(path) or beside.version
    # Only the file beside the tool says which build it is. It is not believed when it names another release.
    return dict(version=version + beside.suffix if version and version == beside.version else version, file=digest[:8])


def live(inputs, granted=None):
    """The openhouse version that made this recording, or None. Only a driver log that names this very recording says it:
    a report zip names the version that saved it, and that can be after an update. granted(path): whether this run may
    read a log that nobody chose. Without it, it may."""
    stem = replay._capture_stem(inputs.recording.name)
    names = {name for name in (stem and f'{stem}.lhraw', inputs.original_name) if name}
    for log in _logs(inputs, granted):
        if version := _logged(log, names):
            return version
    return None


def _logs(inputs, granted=None):
    yield from filter(None, (inputs.openhouse_log, inputs.openhouse_previous_log))
    folder = inputs.recording.parent
    homes = [folder.parent] if folder.name.lower() in ('recording', 'recordings') else []
    for home in (*homes, replay._local_appdata() / 'openhouse'):
        for name in LOGS:
            if granted is not None and not granted(home / 'logs' / name):
                continue
            try:
                path = replay.local_path(home / 'logs' / name)
            except (OSError, ValueError, RuntimeError):
                continue
            if replay._physical_entry(path, stat.S_ISREG):
                yield path


def _logged(log, names):
    version = None
    try:
        with replay.open_text(log) as stream:
            for line in stream:
                if match := STARTED.search(line):
                    version = match[1]
                elif version and (log_stretch.STARTED in line or log_stretch.SAVED in line) and log_stretch.named(line, names):
                    return version
    except OSError:
        pass
    return None


def _version(value):
    return value if isinstance(value, str) and KEPT.fullmatch(value) else None


def said(body):
    """(version, file code) of the replay tool, or None in a report from before they were kept. A shared copy has no code."""
    kept = body.get('replay_tool')
    if not isinstance(kept, dict) or 'version' not in kept:
        return None
    code = kept.get('file')
    return _version(kept['version']), code if isinstance(code, str) and CODE.fullmatch(code) else None


def said_live(body):
    return _version(body.get('live_openhouse'))


def saved_with(body):
    """The version that saved the bug report. The recording in it can come from the version before."""
    inputs = body.get('inputs')
    return _version(inputs.get('build')) if isinstance(inputs, dict) else None


def plain(version):
    """The release number, and only that a build is someone's own. Its commit would make their copies recognisable."""
    match = NUMBER.match(version) if version else None
    return match and match[0] + (OWN if version != match[0] else '')


def share(body):
    """An anonymous report keeps versions only. The file code of a private build is as recognisable as its commit."""
    if 'replay_tool' in body:
        kept = said(body)
        body['replay_tool'] = kept and dict(version=plain(kept[0]))
    if 'live_openhouse' in body:
        body['live_openhouse'] = plain(said_live(body))


def line(body):
    """One line for the details of a report, or None."""
    if not (kept := said(body)):
        return None
    version, code = kept
    ran, saved = said_live(body), saved_with(body)
    live = f'Running live: openhouse {ran}.' if ran else 'Which openhouse version ran live is not known.'
    if saved and not ran:
        live += f' The bug report was saved with openhouse {saved}.'
    return f'Replay tool of this report: version {version or "unknown"}{f", file {code}" if code else ""}. {live}'


def differ(a, b):
    """Why two reports cannot be compared because of their replay tools, or None. A report from before says nothing.

    A comparison can be shared, so this names no file code and no commit.
    """
    if not (said(a) and said(b)):
        return None
    versions, codes = zip(*((plain(version), code) for version, code in (said(a), said(b))))
    one = versions[0] if versions[0] == versions[1] else None
    if None in codes and (one or None in versions):
        return NOT_KNOWN.format(why=ONE_VERSION.format(version=one) if one else NO_VERSION)
    if codes[0] and codes[0] == codes[1]:
        return None
    if one:
        return f'{TWO_TOOLS}. {SAME_VERSION.format(version=one)} {AGAIN}'
    which = ' and '.join(f'version {version}' if version else 'an unknown version' for version in versions)
    return f'{TWO_TOOLS}: {which}. {AGAIN}'


def live_builds(a, b, known):
    """A warning about the versions that ran live, or None. known is what each report says, a version or None."""
    if any(side.get('anonymized') for side in (a, b)):
        known = [plain(version) for version in known]
    if not all(known):
        return None
    if known[0] != known[1]:
        return 'Recorded builds differ.'
    return OWN_LIVE.format(number=known[0].removesuffix(OWN)) if known[0].endswith(OWN) else None
