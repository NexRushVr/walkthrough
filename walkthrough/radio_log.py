"""Doorman diagnostics and SteamVR driver-log receiver assignments."""
from collections import defaultdict
from dataclasses import dataclass, field
import datetime
from datetime import datetime as DateTime, timedelta
import json
import os
import re


LOG_INTERVAL = timedelta(seconds=30)
CHANNEL_LOG_DELAY = timedelta(seconds=1)
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) \[\w+\] (.*)")
DONGLE = r"OHDG-[\w-]+"
COUNT, NUMBER = r"\d{1,9}", r"\d{1,9}(?:\.\d+)?"  # a longer number is damage
DEVICE = re.compile(
    rf"(LHR-[0-9A-F]{{8}}): (connected on|disconnected from) Doorman Dongle ({DONGLE}) slot ({COUNT})",
    re.IGNORECASE,
)
TELEMETRY = re.compile(rf"Doorman Dongle ({DONGLE}) (link|channels) \(30 s\): (.*)")
DONGLE_EVENT = re.compile(rf"Doorman Dongle ({DONGLE}): (.*)")
FIRMWARE = re.compile(r"firmware 0x([0-9A-Fa-f]+)")
RESET_DONGLE = re.compile(rf"Doorman Dongle ({DONGLE}) (opened|closed)$")
SESSION = re.compile(r"openhouse .+: liblh session started\b")
REPEATERS = re.compile(r"(main, )?repeaters in use 0x([\dA-Fa-f]+)(?:, (.+))?")
REPEATER = re.compile(rf"repeater ({COUNT}) \(([\w-]+)\)(?: (joined|left))?")
LEADING = re.compile(r"in step, leading \(.+\)")
FOLLOWING = re.compile(r"in step, following the dongle with network base ([\dA-Fa-f]+) \(.+\)")
LOST_TIMING = "lost the leading dongle's timing"
CYCLE_RESTART = "its cycle fell behind and restarted"
SLOT = re.compile(
    rf"\s*slot ({COUNT}): loss ({NUMBER})%"
    rf"(?:, ({NUMBER}) kB/s(?:, drops ({NUMBER})/s(?:, rssi (-?{COUNT})/(-?{COUNT}) dBm)?)?)?"
)
RELAY_SUFFIX = re.compile(rf", ({COUNT}) answers from a repeater \(({NUMBER})%\)\s*$")
CHANNELS = re.compile(r"home ([0-9A-F]{4}), mask ([0-9A-F]{4}) \((\d+)/(\d+) on\), avg loss%:(.*)")
HOP = re.compile(r"(\d{4})=(off|\d{1,3})")


@dataclass(frozen=True)
class Sample:
    slot: int
    tracker: str | None
    loss: float
    kbps: float | None
    drops: float | None
    dongle_hears: int | None
    tracker_hears: int | None
    repeater_answers: int | None = None
    repeater_pct: float | None = None
    complete: bool = True


@dataclass(frozen=True)
class ChannelFrame:
    timestamp: DateTime
    dongle: str
    home_mask: int
    last_mask: int
    loss_by_mhz: dict[int, int | None]


@dataclass
class LinkFrame:
    timestamp: DateTime
    dongle: str
    slots: tuple[Sample, ...]
    channels: ChannelFrame | None = None
    relay_reporting: bool = False


@dataclass(frozen=True)
class RepeaterEntry:
    index: int
    serial: str
    change: str | None


@dataclass(frozen=True)
class DongleEvent:
    timestamp: DateTime
    kind: str
    mask: int | None = None
    repeaters: tuple[RepeaterEntry, ...] = ()
    mode: str | None = None
    leader_base: str | None = None


@dataclass
class SyncSpan:
    start: DateTime
    end: DateTime


@dataclass
class Telemetry:
    links: list[LinkFrame]
    channels: list[ChannelFrame]
    events: dict[str, list[DongleEvent]] = field(default_factory=lambda: defaultdict(list))
    sync_spans: dict[str, list[SyncSpan]] = field(default_factory=lambda: defaultdict(list))
    firmware: dict[str, list[tuple[DateTime, int]]] = field(default_factory=lambda: defaultdict(list))


def _link_samples(payload, dongle, assignments):
    for field in payload.split(";"):
        match = SLOT.match(field)
        if match is None:
            continue
        slot, loss, kbps, drops, dongle_hears, tracker_hears = match.groups()
        slot = int(slot)
        tail = field[match.end():]
        relay = RELAY_SUFFIX.fullmatch(tail)
        yield Sample(
            slot, assignments.get(dongle, {}).get(slot), float(loss),
            float(kbps) if kbps is not None else None,
            float(drops) if drops is not None else None,
            int(dongle_hears or 0) or None, int(tracker_hears or 0) or None,
            int(relay[1]) if relay else None, float(relay[2]) if relay else None,
            drops is not None and (not tail.strip() or relay is not None),
        )


def _channel_frame(timestamp, dongle, payload):
    match = CHANNELS.fullmatch(payload)
    if match is None:
        return None
    home, mask, _, _, fields = match.groups()
    measurements = {}
    for field in fields.split():
        hop = HOP.fullmatch(field)
        if hop is None:
            break  # An older logger can cut off the end of a long line.
        mhz, loss = hop.groups()
        measurements[int(mhz)] = None if loss == "off" else int(loss)
    if measurements:
        return ChannelFrame(timestamp, dongle, int(home, 16), int(mask, 16), measurements)
    return None


def _dongle_event(timestamp, payload):
    if match := REPEATERS.fullmatch(payload):
        startup, mask, details = match.groups()
        entries, mode = [], None
        for part in details.split(", ") if details else ():
            if entry := REPEATER.fullmatch(part):
                entries.append(RepeaterEntry(int(entry[1]), entry[2].upper(), entry[3]))
            elif part in ("relaying", "standby"):
                mode = part
        return DongleEvent(timestamp, "main" if startup else "repeaters", int(mask, 16), tuple(entries), mode)
    if LEADING.fullmatch(payload):
        return DongleEvent(timestamp, "leading")
    if match := FOLLOWING.fullmatch(payload):
        return DongleEvent(timestamp, "following", leader_base=match[1])
    if payload.startswith(LOST_TIMING):
        return DongleEvent(timestamp, "lost timing")
    if payload.startswith(CYCLE_RESTART):
        return DongleEvent(timestamp, "cycle restart")
    return None


def parse_logs(lines):
    """Read lines in log order, oldest file first. Keep unresolved slots visible."""
    assignments = defaultdict(dict)
    last_link = {}
    session_links = []
    relay_reporting = False
    active_sync = {}
    seen_dongles = set()
    logs = Telemetry([], [])
    for line in lines:
        match = LINE.match(line.rstrip("\r\n"))
        if match is None:
            continue
        stamp, message = match.groups()
        if SESSION.match(message):
            for frame in session_links:
                frame.relay_reporting = relay_reporting
            session_links.clear()
            relay_reporting = False
            for dongle in seen_dongles:
                logs.events[dongle].append(DongleEvent(DateTime.fromisoformat(stamp), "session reset"))
            seen_dongles.clear()
            active_sync.clear()
            assignments.clear()
            last_link.clear()
        if reset := RESET_DONGLE.fullmatch(message):
            dongle = reset[1].upper()
            assignments.pop(dongle, None)
            last_link.pop(dongle, None)
            timestamp = DateTime.fromisoformat(stamp)
            logs.events[dongle].append(DongleEvent(timestamp, reset[2]))
            span = active_sync.pop(dongle, None)
            if span and reset[2] == "closed":
                span.end = timestamp
            seen_dongles.add(dongle)
        if device := DEVICE.fullmatch(message):
            tracker, event, dongle, slot = device.groups()
            slots = assignments[dongle.upper()]
            slot, tracker = int(slot), tracker.upper()
            if event.lower() == "connected on":
                slots[slot] = tracker
            elif slots.get(slot) == tracker:
                del slots[slot]
        if match := TELEMETRY.fullmatch(message):
            dongle, kind, payload = match.groups()
            dongle = dongle.upper()
            timestamp = DateTime.fromisoformat(stamp)
            seen_dongles.add(dongle)
            if dongle in active_sync:
                active_sync[dongle].end = timestamp
            if kind == "link":
                slots = tuple(_link_samples(payload, dongle, assignments))
                if slots:
                    frame = LinkFrame(timestamp, dongle, slots)
                    logs.links.append(frame)
                    session_links.append(frame)
                    relay_reporting |= any(sample.repeater_pct is not None for sample in slots)
                    last_link[dongle] = frame
            elif channels := _channel_frame(timestamp, dongle, payload):
                logs.channels.append(channels)
                previous = last_link.pop(dongle, None)
                if previous and timedelta(0) <= timestamp - previous.timestamp <= CHANNEL_LOG_DELAY:
                    previous.channels = channels
        if match := DONGLE_EVENT.fullmatch(message):
            dongle = match[1].upper()
            timestamp = DateTime.fromisoformat(stamp)
            if firmware := FIRMWARE.fullmatch(match[2]):
                logs.firmware[dongle].append((timestamp, int(firmware[1], 16)))
                seen_dongles.add(dongle)
            if event := _dongle_event(timestamp, match[2]):
                seen_dongles.add(dongle)
                logs.events[dongle].append(event)
                if event.kind != "main":
                    relay_reporting = True
                if event.kind not in ("main", "repeaters") and dongle not in active_sync:
                    span = SyncSpan(timestamp, timestamp)
                    active_sync[dongle] = span
                    logs.sync_spans[dongle].append(span)
                if dongle in active_sync:
                    active_sync[dongle].end = timestamp
    for frame in session_links:
        frame.relay_reporting = relay_reporting
    return logs


LOG_LINE = re.compile(r'^\w{3} (\w{3}) +(\d{1,2}) (\d{4}) (\d\d):(\d\d):(\d\d)\.(\d+) \[\w+\] - (.*)$')
OPENHOUSE_LINE = re.compile(r'^lighthouse: (?:lh: )?\[(?:DEBUG|INFO|WARN|WARNING|ERR|ERROR)\] (.*)$')
MONTHS = {m: i + 1 for i, m in enumerate(['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'])}


def parse_driver_log(paths, rec_name):
    """Dongle mapping and settings from Openhouse's bracketed-level vrserver.txt lines."""
    info = {'files': [], 'recording_start': None, 'recording_stop': None, 'connections': [], 'dongle_lists': [],
            'smoothing_lines': [], 'plug_lines': [], 'all_dongles': []}
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        info['files'].append(path)
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                m = LOG_LINE.match(line.rstrip('\n'))
                if not m:
                    continue
                mon, day, year, hh, mm, ss, frac, rest = m.groups()
                try:
                    when = datetime.datetime(int(year), MONTHS.get(mon, 1), int(day), int(hh), int(mm), int(ss),
                                             int(frac[:6].ljust(6, '0')))
                except ValueError:
                    continue
                driver = OPENHOUSE_LINE.match(rest)
                if not driver:
                    continue
                text = driver.group(1)
                ts = when.isoformat(sep=' ', timespec='milliseconds')
                if text.startswith('recording to ') and rec_name in text:
                    info['recording_start'] = ts
                elif text.startswith('recording stopped: ') and rec_name in text:
                    info['recording_stop'] = ts
                mc = re.match(r'(LHR-[0-9A-F]{8}): connected to receiver (\S+)', text)
                if mc:
                    info['connections'].append({'time': ts, 'device': mc.group(1), 'dongle': mc.group(2), 'source': 'connected to receiver'})
                md = re.match(r'(LHR-[0-9A-F]{8}): connected on Doorman Dongle (?:(\S+) )?slot (\d+)', text)
                if md:
                    info['connections'].append({'time': ts, 'device': md.group(1), 'source': 'connected on Doorman Dongle',
                                                'dongle': '%s slot %s' % (md.group(2) or 'Doorman Dongle', md.group(3))})
                if text.startswith('pairing: dongles '):
                    try:
                        j = json.loads(text[len('pairing: dongles '):])
                        lst = [{'dongle': x.get('serial', ''), 'device': x.get('connectedSerial', '')} for x in j.get('dongles', [])]
                        info['dongle_lists'].append({'time': ts, 'dongles': lst})
                        for x in lst:
                            if x['device']:
                                info['connections'].append({'time': ts, 'device': x['device'], 'dongle': x['dongle'],
                                                            'source': 'pairing dongle list'})
                    except ValueError:
                        pass
                if text.startswith('smoothing:'):
                    info['smoothing_lines'].append({'time': ts, 'text': text})
                if 'plugged in (' in text or 'unplugged' in text:
                    info['plug_lines'].append({'time': ts, 'text': text})
    if info['dongle_lists']:
        info['all_dongles'] = [x['dongle'] for x in info['dongle_lists'][-1]['dongles']]
    return info


def dongle_mapping(log, explicit):
    """device serial -> {'dongle', 'source', 'time', 'changes'}"""
    out = {}
    if explicit:
        for dev, dongle in explicit.items():
            out[dev] = {'dongle': dongle, 'source': 'mapping file', 'time': None, 'others': []}
        return out
    stop = log.get('recording_stop')
    for c in log.get('connections', []):
        if stop and c['time'] > stop:
            continue
        cur = out.get(c['device'])
        if cur is None:
            out[c['device']] = {'dongle': c['dongle'], 'source': 'driver log: ' + c['source'], 'time': c['time'], 'others': []}
        else:
            if cur['dongle'] != c['dongle']:
                cur['others'].append((cur['time'], cur['dongle']))
            cur.update({'dongle': c['dongle'], 'source': 'driver log: ' + c['source'], 'time': c['time']})
    return out
