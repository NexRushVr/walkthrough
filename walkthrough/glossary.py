"""Shared, offline help for tracking measurements and report labels."""

from html import escape
import re


GROUPS = {
    'Tracking and recording': {
        'Lighthouse': "A tracking system that uses light from base stations to work out where your VR devices are.",
        'Base station': "A fixed unit that sends out infrared laser light for your trackers to detect.",
        'Tracker': "A device that reports its movement so VR software can follow part of your body.",
        'Sensor': "A small light-sensitive part of a tracker that detects passing laser light.",
        'Pose': "The estimated position and rotation of a tracked device.",
        'Fresh pose': "A newly calculated, usable position that passes Walkthrough's position checks.",
        'Tracking interruption': "A period when the tracking software can no longer provide a tracked position for a device.",
        'Recovery / reacquisition': "The moment the tracking software finds a usable position again.",
        'Coasting': "The software temporarily estimates movement from earlier tracking and motion information.",
        'Replay': "A reconstruction of tracking using a saved recording and room information.",
        'Live log': "A record of events written while the original VR session was running.",
        'Driver': "The software that interprets tracker measurements and supplies tracking information to VR applications.",
        'openhouse': "The tracking software whose recordings and diagnostic information Walkthrough analyzes.",
        'lhtool': "The openhouse replay program Walkthrough uses to reconstruct a recording.",
        'Trace': "A time-ordered record of the tracking states and positions produced during replay.",
        'Recording clock': "Time measured from the beginning of the saved recording.",
        'Replay clock': "Time measured from the first tracking information produced during replay.",
        'Log clock': "Time measured from the beginning of the first recorded minute in that particular log.",
        'Alignment marker': "An identifiable event shared by two recordings or logs that lets their times be compared.",
        'Room map': "The file where openhouse keeps the places of your base stations. It can hold several saved rooms.",
        'Saved room': "One layout of base stations in the room map. openhouse picks one when it sees the first station.",
        'Room origin': "The base station that openhouse measures the whole room from. It is the station the room was "
                       "first learned from, and it always shows 0.0 mm and 1 keyframe.",
        'Keyframe': "A stored reference used when establishing the tracking system's room coordinates.",
        'Preflight': "Checks performed before replay to see whether the required files and tools are available.",
        'Scratch folder': "Temporary storage used while processing a recording.",
        '.lhraw': "A file containing recorded tracking measurements that can be replayed later.",
        'Report ZIP': "A package that can contain the recording, its room map and diagnostic logs.",
    },
    'Base stations, light and reflections': {
        'Optical coverage': "How well your trackers could see the base stations around the room.",
        'Line of sight': "A clear path between a base station and a tracker sensor.",
        'Occlusion': "Something blocking the light between a base station and a tracker.",
        'Sweep': "One half-turn of a base station's rotating laser system.",
        'Sweep seen': "A laser pass that the coverage check counted because at least two sensors detected light.",
        'Expected sweeps': "An estimate of how many laser passes the tracker should have been able to detect.",
        'Adjusted coverage': "Coverage recalculated after excluding likely body blocking and severely impaired wireless intervals.",
        'Field of view / FOV': "The range of directions in which a base station is expected to provide tracking light.",
        'FOV frustum': "A three-dimensional guide showing the approximate area a base station points toward.",
        'Station channel': "The numbered operating setting used to distinguish a Lighthouse 2.0 base station's laser timing.",
        'Laser plane': "One of the sheets of laser light that sweeps across the sensors as a base station rotates.",
        'Laser timing': "The times when a sensor detects laser passes. The gaps between detections help identify repeated or unexpected readings.",
        'Doubled sweep': "A half-turn in which at least one sensor detected light more than once.",
        'Timed pair': "Two readings from the same sensor in a sweep whose time difference can be measured.",
        'Plane split': "A repeat-reading pattern whose timing suggests that two laser planes may have been grouped into the same half-turn.",
        'Spread doubles': "Repeated readings that lack a sufficiently consistent timing pattern to explain them confidently.",
        'Disambiguation': "The process of deciding which station and laser pass a light measurement belongs to.",
        'Sync word / beam word': "A recognizable timing signal used as a reference for the station's rotating laser cycle.",
        'OOTX': "A slow optical data stream through which a base station transmits information such as its calibration.",
        'Lobe': "A cluster of light readings arriving at a similar point during the laser's rotation.",
        'Peak': "A point in a graph where unusually many measurements occur together.",
        'Voxel': "A small three-dimensional cube used to divide the room into measurable areas.",
        'Lit voxel': "A small part of the room where enough expected light was detected to classify it as well lit.",
        'Shadow voxel': "A repeatedly observed part of the room where much less light arrived than expected.",
        'Shadow ray': "An estimated light path between a station and an area where little light was detected.",
        'Clear ray': "An estimated path to an area that received enough light to suggest the path was open.",
        'Blocker': "A possible obstruction inferred from several affected light paths.",
        'Carved blocker': "A possible obstruction location remaining after ruling out space that appears clear or occupied.",
        'Body capsule': "A simplified shape representing where your body may have blocked base station light.",
        'Reflection': "Laser light reaching a sensor after bouncing off another surface.",
        'Fitted surface': "A surface position estimated from a collection of possible reflected-light observations.",
        'Residual': "The remaining difference between measurements and the model fitted to them.",
        'Calibration': "Measurements used to account for how a particular device or station is physically aligned.",
    },
    'Wireless and receiver diagnostics': {
        'Receiver / dongle': "The wireless device that communicates with your trackers and passes information to the computer.",
        'Receiver slot': "A numbered connection on a receiver used to distinguish its connected trackers.",
        'Doorman': "A supported receiver system that can provide additional wireless diagnostics.",
        'Motion sample': "One recorded measurement of a device's movement.",
        'Missing sample': "A movement measurement was missing. Your tracker may still have kept its position.",
        'JSONL': "A log file with one reading per line. Import the file as it was saved.",
        'Motion loss': "The percentage of expected movement samples that appear to be missing.",
        'Radio exchange': "One communication attempt between a tracker and its receiver.",
        'Failed radio exchange': "A communication attempt that did not succeed. A later attempt may still deliver the movement data.",
        'Radio loss': "The percentage of communication attempts reported as failed during the measured period.",
        'Radio channel': "One frequency used for wireless communication between a tracker and receiver.",
        'Per-channel loss': "The reported communication failure rate on one particular wireless frequency.",
        'MHz': "A unit used to identify the frequency of a wireless channel.",
        'RSSI': "An indication of received radio power. A scan can include signals from multiple sources.",
        'Ambient noise': "Radio activity a receiver hears on a channel, including transmissions it cannot identify.",
        'All-channel scan': "One set of readings across the receiver's radio channels, including unused channels.",
        'Phone hotspot': "A Wi-Fi network provided by a phone. For a scan check, use a fixed 2.4 GHz channel.",
        'Noise floor': "Background radio power indicated by one receiver. Receivers can have different offsets.",
        'Channel baseline': "The median reading on that channel for this receiver across the displayed scan period.",
        'dB': "Decibels express a relative change in power. A positive change means the reading rose.",
        'Missed reply': "The receiver did not return a scan. This leaves a gap in the measurements.",
        'Unvalidated': "There is no passing check with a known source on file for this receiver.",
        'Validated': "This receiver responded repeatedly on the expected channels in a known-source check.",
        'dBm': "A signal-power unit where a value closer to zero generally represents a stronger received signal.",
        'Signal at receiver': "How strongly the receiver detected the tracker's transmissions.",
        'Signal at tracker': "How strongly the tracker detected the receiver's transmissions.",
        'Sync': "The shared timing that helps receivers coordinate their wireless communication.",
        'Sync loss': "An event where a receiver loses the timing it was following.",
        'Sync window': "A measured period for which the receiver reported timing information.",
        'Cycle restart': "An event where the receiver restarted its communication schedule after falling behind.",
        'Repeater': "A device that helps relay wireless communication.",
        'Repeater share': "The proportion of reported replies that arrived through a repeater.",
        'Mask': "A compact number that records which entries in a set are selected or active.",
        '0x22': "A hexadecimal value whose meaning depends on the field, such as a coded set of active repeaters.",
        'Home channels': "The group of wireless frequencies assigned to a receiver.",
        'Channel split': "A proposed distribution of frequencies among receivers so they have separate groups to use.",
        'Bearing': "A direction expressed as an angle around the room or the player.",
        'Receiver bearing fit': "An estimated receiver direction based on how communication quality changes as you move and turn.",
        'Fit confidence': "How consistently the available evidence supports the estimated direction.",
        'Hotspot': "An area where this tracker missed unusually many movement samples compared with its own typical results.",
        'Radio window': "A period of time covered by one reported set of wireless measurements.",
        'Interference': "Other radio activity that may make communication between devices more difficult.",
    },
    'Body measurements, maps and statistics': {
        'Body role': "The body part where a device is believed to have been worn.",
        'Role confidence': "A matching score based on how closely the device's movement resembles a particular body placement.",
        'IMU': "The internal sensors that measure acceleration and rotation.",
        'Gyroscope / gyro': "A sensor that measures how quickly the device turns.",
        'Acceleration': "A measurement of how the device's movement changes over time.",
        'RMS': "An average-like measurement that gives greater weight to larger movement values.",
        'Gyro RMS': "A summary of the device's rotation speed over the measured interval.",
        'Degrees per second': "A measure of how quickly something turns.",
        'g': "A unit of acceleration based on the strength of gravity.",
        'Hz': "The number of times something repeats per second.",
        'Step frequency': "An estimate of how often a device's height repeats in a step-like pattern.",
        'Horizontal swing': "How much a device moves sideways or forwards relative to its usual position around your head.",
        'Yaw': "The direction a device faces as it turns left or right.",
        'Median': "The middle value after the measurements are placed in order.",
        'P10 / P90': "Values below which 10% or 90% of the measurements fall.",
        'P95 position spread': "The distance from the device's usual room position that contains 95% of its measured positions.",
        'Dwell': "The combined time devices spent in a particular part of the room.",
        'Cell': "A small square on the floor map used to group nearby observations.",
        'Bin': "A short interval used to group measurements together.",
        'Device-minute': "One minute of usable position information from one device.",
        'Position age': "How long before the event the displayed position was last known.",
        'Weak coverage': "An interval when fewer than two base stations contributed usable light in this check.",
        'Weak share': "The fraction of measured time during which fewer than two stations contributed usable light.",
        'Unplaced event': "An event that lacks enough timing or position information to put it on the corresponding display.",
        'Percentage point': "The difference between two percentages, such as the one-point change from 3% to 2%.",
        'Bootstrap spread': "An estimate of how much a result changes when the analysis is repeated with different selections of the recorded data.",
        'Correlation': "A measurement of how closely two patterns change together.",
        'Threshold': "The value a measurement must reach before the app flags it for attention.",
        'Tracker health': "A check of whether one tracker differs from your others. A swap test then helps to tell whether a problem comes from the tracker or from where you wear it.",
        'Stored sensor layout': "The positions of a tracker's own sensors, as kept inside the tracker. The tracking software uses them to work out where the tracker is.",
        'Swap test': "Wearing two trackers in each other's place for one song, to see whether a problem moves with the tracker or stays with the body part.",
        'Charging': "The device gets power, from a cable or a power pack. Its battery report does not say which.",
        'Power pack': "A small battery you wear that charges a tracker while you play. Many have a button that switches them on.",
        'Drain per hour': "How much charge a device lost per hour on its own battery, measured while it had no power.",
        'Position jump': "A moment when a tracker's position ended up 5 cm or more away from where its own speed led.",
        'Freeze': "A moment when a tracker's position stood still for half a second or longer while its motion sensors were moving.",
        'Other side': "The tracker worn on the matching body part of your other side, such as the other foot.",
    },
    'Driver events, clips and streaming': {
        'Rejected light': "Light measurements the tracking software decided were unsuitable for updating the device's position.",
        'Rejection run': "A warning about consecutive light measurements that the tracking software rejected.",
        'Correction': "A proposed change to the estimated position or rotation based on new measurements.",
        'Primary base': "The station the tracking software was using as its main reference at that moment.",
        'Contradicting base': "A station whose measurements disagreed with the current tracking estimate.",
        'Restart': "An attempt by the tracking software to establish a reliable position again.",
        'Frame': "One update processed by the relevant tracking or display system.",
        'RunFrame': "A software update step that can include work from both tracking and display components.",
        'Pre-roll': "Extra recording time included before the selected event.",
        'Post-roll': "Extra recording time included after the selected event.",
        'Replay warm-up': "Earlier recording data included so the replay can establish tracking before the visible clip starts.",
        'Parity check': "A comparison that checks whether the trimmed recording reproduces the full recording's tracking results closely enough.",
        'Quiet stretch': "A period of little measured movement with no timed problem marker.",
        'OBS Browser source': "An OBS input that displays the overlay using a local web address.",
        'FPS': "The number of picture updates displayed each second.",
        'Telemetry': "Live measurements received from the tracking software.",
        'Floor fit': "An estimate of the floor position based on your tracked body positions.",
        'Catalog': "A private local library that keeps track of saved recordings and associated reports.",
        'Anonymize': "Replace identifying device information with generic labels while retaining useful tracking measurements.",
        'JSON': "A structured data file that software can read and process.",
    },
}

DEFINITIONS = {term: copy for group in GROUPS.values() for term, copy in group.items()}
# Include alternative spellings and the plain labels shown alongside expert terms.
ALIASES = {
    'Tracking loss': 'Tracking interruption', 'Tracking losses': 'Tracking interruption',
    'Missing motion sample': 'Missing sample', 'Movement sample': 'Motion sample',
    'Failed exchange': 'Failed radio exchange',
    'Receiver direction': 'Receiver bearing fit', 'Direction estimate': 'Receiver bearing fit',
    'Hot spot': 'Hotspot', 'Limited coverage': 'Weak coverage', 'Light coverage': 'Optical coverage',
    'Room coverage': 'Optical coverage', 'Base station coverage': 'Optical coverage',
    'Possible obstruction': 'Blocker', 'Fitted reflection surface': 'Fitted surface',
    'Laser pass': 'Sweep', 'Laser passes': 'Sweep', 'Expected passes': 'Expected sweeps',
    'Adjusted seen': 'Adjusted coverage', 'Placement confidence': 'Role confidence',
    'Typical rotation speed': 'Gyro RMS', '°/s': 'Degrees per second', 'deg/s': 'Degrees per second',
    'Time spent here': 'Dwell', 'Last known position': 'Position age',
    'Last known spot': 'Position age', 'Quiet stretches': 'Quiet stretch',
    'Sync losses': 'Sync loss', 'Timing interruption': 'Sync loss', 'Parity': 'Parity check',
    'Rejected-light': 'Rejected light', 'Rejection': 'Rejection run', 'Split activity': 'Plane split',
    'Browser source': 'OBS Browser source', 'Bug-report ZIP': 'Report ZIP',
    'Body placement': 'Body role', 'Station channels': 'Station channel',
    'Home channel': 'Home channels', 'Suggested channels': 'Channel split',
    'Recording library': 'Catalog', 'Anonymized': 'Anonymize',
    'Sensor layout': 'Stored sensor layout', 'Jumped': 'Position jump', 'Froze': 'Freeze',
    'Origin': 'Room origin', 'Origin station': 'Room origin', 'Origin base station': 'Room origin',
}
for term in DEFINITIONS:
    for spelling in (term, *term.split(' / ')):
        ALIASES[spelling] = term
_LOOKUP = {key.casefold(): value for key, value in ALIASES.items()}
for key, value in list(_LOOKUP.items()):
    if not key.endswith('s') and len(key) > 1:
        _LOOKUP.setdefault(key + 's', value)
_PATTERN = re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, sorted(_LOOKUP, key=len, reverse=True))) + r')(?!\w)')


def search(query):
    """Include the same aliases and plural labels used by hover help."""
    query = query.strip().casefold()
    if not query:
        return DEFINITIONS.keys()
    matches = {term for spelling, term in _LOOKUP.items() if query in spelling}
    matches.update(term for term, copy in DEFINITIONS.items() if query in (term + ' ' + copy).casefold())
    return matches


def terms(text):
    """Prefer the most specific phrase, e.g. gyro RMS over two separate hints."""
    return tuple(dict.fromkeys(_LOOKUP[m[0]] for m in _PATTERN.finditer(text.casefold())))


def tooltip(text):
    found = terms(text)
    if text.strip().casefold() not in ('tracker', 'trackers'):
        found = [term for term in found if term != 'Tracker']  # nearly every sentence has this word
    return '\n\n'.join(f'{term} - {DEFINITIONS[term]}' for term in found)


def section(markup):
    """The words of this page only. The whole list is four times as long as a report and stays in the app."""
    found, groups = set(terms(re.sub(r'<style>.*?</style>|<[^>]*>', ' ', markup, flags=re.S))), []
    for name, entries in GROUPS.items():
        rows = ''.join(f'<dt>{escape(term)}</dt><dd>{escape(copy)}</dd>' for term, copy in entries.items() if term in found)
        if rows:
            groups.append(f'<h3>{name}</h3><dl>{rows}</dl>')
    return ('<details id="glossary"><summary>Words on this page</summary>'
            '<p>Walkthrough explains more words under Help &amp; glossary.</p>' + ''.join(groups) + '</details>')


# Only match report markup we generate. Preserve code, SVG, embedded data and existing titles.
_ELEMENT = re.compile(r'<(?:script|style|svg|code)\b.*?</(?:script|style|svg|code)>'
                      r'|<(?P<tag>th|td|h[1-3]|summary|p|li|label|button|dt|span|strong|b)\b'
                      r'(?P<attrs>[^>]*)>(?P<input><input [^>]+>)?'
                      r'(?P<text>(?:[^<>]|</?(?:a|b|strong|span)\b[^>]*>)+)</(?P=tag)>', re.S)


def annotate(markup):
    """Keep prose and evidence links intact. Underline short labels with native help."""
    def label(match):
        tag = match['tag']
        if not tag or 'title=' in match['attrs'] or not match['text'].strip():
            return match[0]
        text = match['text']
        if not any(c.isalpha() for c in text):
            return match[0]
        # Never match a term from an href, class, or other inline attribute.
        hint = tooltip(re.sub(r'<[^>]*>', '', text))
        if not hint:
            return match[0]
        title = f' title="{escape(hint)}"'
        start = f'<{tag}{match["attrs"]}'
        if tag in ('th', 'label', 'dt'):
            return f'{start}>{match["input"] or ""}<abbr{title}>{text}</abbr></{tag}>'
        return f'{start}{title}>{match["input"] or ""}{text}</{tag}>'

    return _ELEMENT.sub(label, markup)
