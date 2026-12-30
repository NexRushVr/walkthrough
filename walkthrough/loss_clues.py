"""What the tracker could still report just before a replay interruption."""
import math

import numpy as np

from . import radio_link, wear
from .gaps import LINK_DOORMAN, LINK_STOCK, motion_measured


def _pause(received, end, i):
    """A gap in arriving data can affect every device. That does not prove a radio fault."""
    recent = received[end - 5:end]
    if recent[:, i].any():
        return None
    active = received[max(0, end - 105):end - 5].any(axis=0)  # reporting in the preceding ten seconds
    if active[i]:
        return 'shared_pause' if not recent.any() and active.sum() > 1 else 'data_gap'


def disconnects(info, received, section):
    from .verdicts import disconnects as events

    offset = section.get('recording_offset_s')
    if offset is None or info.get('bin_s') != .1:
        return
    for event in events(section):
        device = event['device']
        if event.get('t') is None or device not in info['devices']:
            continue
        t = event['t'] + offset
        end = math.floor(t / .1)
        if end < 5 or end >= len(received) or wear.off_at(section, device, t):
            continue
        if any(a < t and b > (end - 5) * .1 for a, b, _ in wear.spans(section, device)):
            continue
        if pause := _pause(received, end, info['devices'].index(device)):
            event['before_loss'] = pause


def _mismatch(section, loss):
    """The driver said so, on this device, with no intervening recovery."""
    start = loss['start_s']
    for event in reversed(section.get('timeline', [])):
        t = event.get('t')
        if t is None or t >= start or event['device'] != loss['device']:
            continue
        if start - t > .5 or event['kind'] in ('tracking', 'reacquired', 'disconnected', 'lost', 'reset'):
            break
        if event['kind'] == 'no matching light':
            return True
    return False


def measure(info, seen, kind, received, missing, section):
    """Keep only a measured clue, never infer a blockage from an old or interpolated pose."""
    from .extract import SOB_PERIOD_TICKS
    from .reach import RADIO, STEADY

    step = info.get('bin_s')
    if step != .1 or kind.shape != received.shape or seen.ndim != 3 or seen.shape[:2] != kind.shape:
        return
    channels = info.get('channels') or []
    used = [i for i, c in enumerate(channels) if 1 <= c <= len(SOB_PERIOD_TICKS)]
    enough = np.array([STEADY * 2 * 48e6 * step / SOB_PERIOD_TICKS[channels[i] - 1] for i in used])
    link = radio_link.rows(section)
    for loss in wear.counted(section):
        device, t = loss['device'], loss.get('recording_s')
        if t is None or device not in info['devices'] or radio_link.follows(link.get(device)):
            continue  # Keep the existing wireless warning and advice.
        i = info['devices'].index(device)
        if i >= len(info.get('metadata') or ()):
            continue
        meta = info['metadata'][i]
        rate = radio_link.nominal_hz(meta)
        links = {link for link, *_ in meta.get('endpoints') or ()}
        if not rate or not motion_measured(meta) or not links or links - {LINK_STOCK, LINK_DOORMAN}:
            continue
        if not radio_link.starved(loss):
            loss['before_loss'] = 'unknown'
        # Five whole bins before the one containing the loss. A glimpse as tracking returns cannot count.
        end = math.floor(t / step)
        if end < 5 or end >= len(kind) or wear.off_at(section, device, t):
            continue
        if any(a < t and b > (end - 5) * step for a, b, _ in wear.spans(section, device)):
            continue
        window = slice(end - 5, end)
        got, gone = received[window, i], missing[window, i]
        expected = rate * step
        if radio_link.gap_before(loss):
            # Silence on its own could mean that the device was switched off.
            if gone.sum() >= expected and got.sum() <= 4 * expected:
                loss['before_loss'] = 'radio'
            elif pause := _pause(received, end, i):
                loss['before_loss'] = pause
            continue
        if (radio_link.starved(loss) or not used or len(channels) != seen.shape[2]
                or (got < RADIO * expected).any() or not seen[:end - 5, i].any()):
            continue
        steady = seen[window, i][:, used] >= enough
        if steady.any() and _mismatch(section, loss):
            loss['before_loss'] = 'mismatch'
        elif not steady.any():
            loss['before_loss'] = 'weak'
        elif (kind[window, i] == 1).any():
            continue  # Light with a fresh position is ordinary tracking.
        elif steady.any(axis=0).sum() == 1 and steady.all(axis=0).any():
            loss.update(before_loss='one', only_channel=channels[used[steady[0].argmax()]])
        elif (steady.sum(axis=1) >= 2).sum() >= 4 and steady.any(axis=1).all():
            loss['before_loss'] = 'light'


def detached(section, events):
    """Only a live receiver message at this very gap can identify the connection that ended."""
    offset = section.get('recording_offset_s')
    if offset is None:
        return
    for row in (*section['losses'], *section['timeline']):
        if row.get('before_loss') != 'data_gap':
            continue
        t = row['t'] + offset if 't' in row else row['recording_s']
        if any(name == row['device'] and abs(t - when) <= .1 for name, when in events):
            row['before_loss'] = 'receiver'


def group_text(group):
    """A sentence on a shared disconnect must hold for the whole group."""
    if group and all(e.get('before_loss') in ('shared_pause', 'data_gap', 'receiver') for e in group):
        if all(e['before_loss'] == group[0]['before_loss'] for e in group):
            return text(group[0])
        return text({'before_loss': 'data_gap'})


def text(loss):
    """One sentence and one experiment. Older reports keep their original answer."""
    clue = loss.get('before_loss')
    if clue == 'receiver':
        return ('The live log shows the receiver connection ended at this moment.',
                'Check that the receiver is firmly plugged in.')
    if clue == 'shared_pause':
        return ('Just before the gap, motion data stopped arriving from all devices.',
                'Check that the receivers stayed connected to the PC.')
    if clue == 'data_gap':
        return ('Motion data stopped arriving just before the gap.',
                'Check the receiver connections at the PC.')
    if clue == 'mismatch':
        return ("The replay couldn't match the incoming light to the device's position.",
                'Repeat the move away from mirrors and shiny surfaces.')
    if clue == 'weak':
        return ('Just before the gap, motion data kept coming but no base station gave steady light.',
                'Repeat the move facing another way.')
    if clue == 'one':
        channel = loss.get('only_channel')
        if type(channel) is int and 1 <= channel <= 16:
            return (f'Only base station {channel} gave steady light before the gap, but the cause is unclear.',
                    'Try the move where two base stations can see the tracker.')
    if clue == 'light':
        return ("Light from several base stations still reached the device, but the replay can't tell why tracking stopped.",
                'Compare this replay with another version under Overview.')
    if clue == 'radio':
        return ('Some motion data was missing from the radio link just before the gap.',
                'Try the same move with the receiver closer.')
    if clue == 'unknown':
        return ("The replay can't tell why tracking stopped here.",
                'Record the same move again to see if the gap repeats.')
