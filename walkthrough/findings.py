"""Build the index from the same structured data as the two diagnostic pages."""
from collections import defaultdict
from html import escape
import json

from .light_planes import base_name
from .report import STYLE


PAGES = (('body_roles.html', 'Body roles'), ('loss_map.html', 'Wireless loss'),
         ('occlusion_map.html', 'Base-station coverage'), ('room3d.html', '3D room viewer'),
         ('light_planes.html', 'Laser planes'), ('driver_log.html', 'Driver log and tracking losses'))


def recovery_text(loss):
    text = ''
    if trigger := loss['trigger']:
        text = f" The driver announced a restart on {trigger['base']}"
        if trigger.get('contradicting') == trigger['base']:
            text += f", the contradicting base, after it disagreed with {trigger['primary']}"
        text += '.'
    if station := loss.get('reacquired_base'):
        text += f" The device reacquired tracking on {station}."
    return text


def findings(planes, driver):
    """Yield evidence, observation and limit. Keep the index short for large sessions."""
    splits = defaultdict(list)
    spread = 0
    for pair in planes['pairs']:
        if pair['verdict'] == 'plane_split':
            splits[base_name(pair)].append(pair['device'])
        elif pair['verdict'] == 'spread_doubles':
            spread += 1
    if splits:
        pairs = ' and '.join(f"{b} ({', '.join(sorted(devices))})" for b, devices in sorted(splits.items()))
        yield ('Recording + openhouse source',
               f'Timed pairs match two peaks in one half turn on {pairs}. This suggests both laser planes '
               'land in that half. '
               'openhouse 1.0.5 labels planes by half turn, so it drops repeated sensors and can mislabel lone hits.',
               'This says nothing about how the stock driver handles that light.')
    if spread:
        subject = 'One pair has' if spread == 1 else f'{spread} pairs have'
        yield ('Recording', f'{subject} frequent repeats. The timing or peak evidence is inconclusive.',
               'This alone cannot identify a reflection or a second emitter.')
    if not splits and not spread and any(p['verdict'] for p in planes['pairs']):
        yield ('Recording', 'No tested pair crossed the doubled-hit thresholds.',
               'This does not rule out short episodes or blocked light.')

    current = driver['current']
    for name, key in [('Log', 'current'), ('Previous log', 'previous'), ('Replay', 'replay')]:
        if driver[key] and not driver[key]['rejections']['counts_match']:
            yield (name, 'Some rejection messages could not be parsed.', 'Treat the breakdown as incomplete.')
    if current:
        r = current['rejections']
        if r['counts_match'] and r['parsed']:
            station = max(r['bases'], key=r['bases'].get)
            yield ('Log', f"{station} accounts for {r['bases'][station]} of {r['parsed']} rejection runs.",
                   'The log can cover more than the recording and cannot establish the cause.')

    replay = driver['replay']
    if replay and replay['losses']:
        loss = max(replay['losses'], key=lambda l: l['duration_s'] or 0)
        if loss['duration_s'] is not None:
            text = f"{loss['device']} was lost for {loss['duration_s']:.2f} s"
            source = 'Replay'
            if loss.get('recorded_sweeps'):
                source += ' + recording'
                text += f" while receiving light ({loss['recorded_sweeps']:,} recorded sweeps)"
            text += '.' + recovery_text(loss)
            if loss['trigger']:
                source += ' + openhouse source'
            yield (source, text, 'Replay timing cannot prove what an app saw live or what caused the loss.')
    if current:
        triggered = [l for l in current['losses'] if l['trigger'] and l['duration_s'] is not None]
        if triggered:
            loss = max(triggered, key=lambda l: l['duration_s'])
            yield ('Log', f"{loss['device']} was lost for {loss['duration_s']:.2f} s." + recovery_text(loss),
                   'Log and replay clocks and recovery times can differ.')
    if driver['origin_one_keyframe']:
        yield ('Log + openhouse source', ', '.join(driver['origin_one_keyframe']) +
               ' anchors the room. One keyframe at 0.0 mm is normal for the origin.',
               'It does not measure tracking quality.')
    if current and current['slow_runframe']:
        slow = current['slow_runframe']
        yield ('Log', f"Across {len(slow)} slow RunFrame calls, the stock display driver took "
               f"{sum(s['stock_display_ms'] for s in slow):g} of {sum(s['total_ms'] for s in slow):g} ms.",
               'Time in the display driver does not measure openhouse tracking cost.')


def write_index(path, recording, note=None):
    links = ''.join(f'<li><a href="{name}">{title}</a></li>' for name, title in PAGES)
    warning = f'<p class="warn">{escape(note)}</p>\n' if note else ''
    rows = ''
    planes, driver = (path.with_name(name + '.json') for name in ('light_planes', 'driver_log'))
    if planes.exists() and driver.exists():
        for source, observation, limit in findings(json.loads(planes.read_bytes()), json.loads(driver.read_bytes())):
            rows += (f'<li><strong>{escape(source)}</strong> &middot; {escape(observation)}'
                     f'<p class="sub">{escape(limit)}</p></li>')
    summary = f'<section><h2>Session findings</h2><ul>{rows}</ul></section>' if rows else ''
    path.write_text(f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Walkthrough</title><style>{STYLE}a{{color:var(--blue)}}section li{{margin:12px 0}}</style></head>
<body><main><h1>Walkthrough</h1><p class="sub">{escape(recording)}</p>
{warning}<nav aria-label="Analysis pages"><ul>{links}</ul></nav>{summary}</main></body></html>
''', encoding='utf-8')
