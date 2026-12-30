"""The Overview answer as five plain lines for a chat. The same text with device IDs shown or hidden.

Every line is written here from numbers, ratings, body parts and fixed advice. No name, path or headline is copied,
so no serial, tracker name or receiver can come along. There is no time of day either: whoever reads
the chat may live in another time zone.
"""
from . import jump_verdict, jumps, radio_link, verdicts as v, wear
from .anonymize import SERIAL
from .report import recording_time


def _clock(t):
    return recording_time(t, 2).removesuffix('.00')


def _part(result, body):
    """The body part of the leading device, or of all in a headline about several. Only the known placements can come
    through."""
    parts = [v._role(body['devices'].get(device)) for device in result.devices or (result.device,)]
    named = [role if sure else f'possibly {role}' for role, sure in parts if role]
    if named and len(named) < len(parts):
        named.append(f'{len(parts) - len(named)} not known')
    return radio_link.names(named) or 'not known'


def _kind(result, losses):
    if result.rating == v.UNKNOWN:
        return 'unknown'
    if result.live:
        return 'live'
    if result.kind:
        return 'disconnected' if result.kind == 'disconnect' else result.kind  # else a jump or a freeze leads
    if losses and result.moment is not None:
        return 'lost'
    if result.radio:
        return 'radio'
    if result.rating == v.GOOD:
        return 'good'
    if result.headline.endswith('never started tracking.'):
        return 'silent'
    return 'good' if result.also and not losses else 'other'  # only the live log shows a jump


HAPPENED = {
    'unknown': "The recording can't show how well tracking worked.",
    'live': 'There were long tracking interruptions outside the recorded minutes.',
    'radio': 'A device kept slipping out of tracking after its radio data went missing.',
    'good': 'No tracking interruptions in the replay.',
    'worn': 'No tracking interruptions while the trackers were worn.',
    'other': 'The check found something to look at.',
}


def _stopped(losses):
    devices = len({row['device'] for row in losses})
    return ('There was 1 tracking interruption.' if len(losses) == 1 else
            f'There were {len(losses)} tracking interruptions on {devices} device{"s" if devices > 1 else ""}.')


def _moved(row, result, losses):
    """A jump or a freeze, in the words of the headline but without the device."""
    said, _, worst = jump_verdict.statement(row, 'A device', live=result.same_live, only=result.only_replay).partition(' The ')
    said += ' The worst one did not happen while you recorded.' if worst and result.only_replay else ''
    return f'{said} {_stopped(losses)}' if losses else said


def _also_moved(kind, result, rows):
    """The jump that comes second, behind lost tracking, a disconnect or what the live log shows."""
    return (' ' + jump_verdict.statement(rows[0][1], 'A device', also=True).partition(' The ')[0]
            if kind in ('lost', 'disconnected', 'live') and result.also and rows else '')


def _happened(kind, losses, silent):
    if kind == 'lost':
        return _stopped(losses)
    if kind == 'silent':
        return f'{silent} connected device{"s" if silent > 1 else ""} never started tracking.'
    return HAPPENED[kind]


def _warned(kind, warning):
    """The warning is not copied: it can hold names and clock times.

    With long losses outside the recording, it also repeats what the recording showed. Good news there is no warning."""
    calm = kind == 'live' and warning.endswith(('No tracking interruptions were detected.', HAPPENED['worn']))
    return ' Walkthrough also shows a warning.' if warning and not calm else ''


def _when(kind, result, losses, length, section, times=1):
    whole = f'recording of {recording_time(length)} minutes' if v._valid(length) and length else 'recording'
    if kind == 'lost':
        lead = next((row for row in losses if row['device'] == result.device
                     and abs(row['at'] - result.moment) < .00001), {})
        duration, lengths = lead.get('duration_s'), [wear.lost_seconds(row) for row in losses]
        longest = None not in lengths and wear.lost_seconds(lead) == max(lengths)
        which = '' if len(losses) == 1 else f'The {"longest" if longest else "main one"} was '
        part = wear.part(section, lead)
        lasted = (f'It lasted {v.seconds(duration)}' + (f', {part}' if part else '.') if duration is not None else
                  ' '.join(filter(None, ('The recording does not show when tracking returned.', part))))
        return f'{which}{_clock(result.moment)} into a {whole}. {lasted}'
    if kind in ('jump', 'freeze'):
        which = {'jump': 'worst', 'freeze': 'longest'}[kind] if times > 1 else ''
        return f'{f"The {which} was " if which else ""}{jump_verdict.when(result.moment)} into a {whole}.'
    if kind == 'live':
        return f'Outside this {whole}.'
    if kind == 'disconnected' and (at := dict(result.facts).get('Disconnected at', 'Unknown')) != 'Unknown':
        return f'{at.removesuffix(".00")} into a {whole}.'
    return f'The whole {whole}.'


def _advice(result, data):
    """Fixed sentences. Should one ever name a device, the name goes."""
    text = result.attempt
    names = {result.device, *data.body['devices'], *data.radio['devices']} - {''}
    for name in sorted(names, key=len, reverse=True):  # "Tracker 11" before "Tracker 1"
        text = text.replace(name, 'the device')
    return SERIAL.sub('the device', text)


def text(data, version):
    """data is an opened report (app.panels.PanelData)."""
    result = data.cards['Tracking']
    losses = [dict(row, at=v._time(row, data.replay)) for row in data.losses]
    length = (data.activity or {}).get('duration_s')
    kind = _kind(result, losses)
    silent = len(v.never_tracked(data.replay, length))
    driver = dict(replay=data.replay, while_recording=data.live or None)
    rows, times = jump_verdict.told(driver, data.replay, length) if jumps.devices(data.replay) else [], 1
    if kind in ('jump', 'freeze'):
        row = rows[0][1]
        happened, times = _moved(row, result, losses), row['jumps' if kind == 'jump' else 'freezes']
    elif kind == 'disconnected':
        happened = v.told_disconnect(data.replay, data.body, v.together(data.replay, length), hidden=True)
        happened += f' {_stopped(losses)}' if losses else ''
        happened += _also_moved(kind, result, rows)
    else:
        longer = v.passed_over(data.losses, data.replay, length) if kind == 'lost' else ''
        happened = _happened(kind, losses, silent) + f' {longer}' * bool(longer) + _also_moved(kind, result, rows)
    lost = len(v._without_position(data.replay) or ())
    if kind == 'good' and result.rating != v.GOOD and lost:
        happened += f" The replay never found a position for {lost} device{'' if lost == 1 else 's'}."
    if kind != 'unknown' and result.also and (live := jump_verdict.while_recording(driver, data.replay, length)):
        happened += f' {live}'
    held = 'no device lost tracking in the replay'
    if result.left_out and kind == 'good':
        happened, held = HAPPENED['worn'], 'no device lost tracking while it was worn'
    elif result.left_out and kind != 'live':
        happened += ' Time when a tracker was not worn does not count.'
    part = (held if kind == 'good' else
            'not known' if kind == 'unknown' else _part(result, data.body))
    wireless = data.cards.get('Wireless')
    link = f'Wireless: {wireless.rating}. ' if wireless and not wireless.detail_only else ''
    return '\n'.join((
        f'Tracking: {result.rating}. {happened}{_warned(kind, result.warning)}',
        f'When: {_when(kind, result, losses, length, data.replay, times)}',
        f'Body part: {part}.',
        f'What to try: {_advice(result, data)}',
        f'{link}Checked with Walkthrough {version}.'))
