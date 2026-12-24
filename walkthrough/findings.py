"""One evidence summary for the offline index and desktop Overview."""
from dataclasses import dataclass, replace
from html import escape

from . import role_map, verdicts as v
from .body_roles import placement
from .light_planes import LH2_REQUIRED, MIN_PAIRS, MIN_SWEEPS, base_name
from .occlusion_map import INCOMPLETE, MIN_EXPECTED, SHADOW_MAX, ranked_stations
from .report import SCHEMA_TAG, STYLE, load_optional, load_report_set, load_reports, recording_time, write_page
from .timeline_page import summary as timeline_summary


PAGES = (('body_roles.html', 'Tracker placement'), ('loss_map.html', 'Wireless details'),
         ('occlusion_map.html', 'Base-station coverage'), ('room3d.html', '3D room viewer'),
         ('light_planes.html', 'Laser planes'), ('driver_log.html', 'Driver log and tracking interruptions'),
         ('timeline.html', 'Timeline'), ('role_map.html', 'Body-part map'))

FINDING = 'Finding'
CLEAR = 'No finding'
UNKNOWN = 'Insufficient evidence'
CLOCKS = ('Recording time starts at the first captured report. Each live log starts at its own first minute. '
          'Do not align them without a shared marker. Replay cannot prove what a game saw.')
LIMITS = f'Timing needs {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs per device and base.'
ANONYMOUS_COMPARISON = ('To compare, restart Walkthrough without --anonymize. Reopen your private original recordings '
                        'one at a time. For each, choose Advanced > Compare sessions > Add open recording to library.')


@dataclass(frozen=True)
class Finding:
    source: str
    observation: str
    test: str
    target: str
    device: str = ''
    state: str = FINDING


def role(body, device):
    row = body['devices'].get(device)
    if not row:
        return f'{device} (role unknown)', None
    confirmed = row.get('confirmed_role')
    name = placement(confirmed or row.get('guess'))
    if name == 'unknown':
        label = 'role unknown'
    else:
        label = f"{name}, {'confirmed' if confirmed else 'guessed'}"
    index = list(body['devices']).index(device)
    return f'{device} ({label})', f'body_roles.html#role-{index}'


def recovery_text(loss, plain=False):
    text = ''
    if trigger := loss.get('trigger'):
        text = f" The driver announced a restart on {trigger['base']}"
        if trigger.get('contradicting') == trigger['base'] and trigger.get('primary'):
            text += f", the contradicting base, after it disagreed with {trigger['primary']}"
        text += '.'
    if station := loss.get('reacquired_base'):
        if plain:
            station = station.replace('Base ch ', 'base station ').replace('Base ', 'base station ')
            text += f' Tracking returned using {station}.'
        else:
            text += f" The device reacquired tracking on {station}."
    return text


def clock(key, section, t, plain=False):
    if plain and t is not None:
        if key == 'replay' and section.get('recording_offset_s') is not None:
            return f"Recording {recording_time(section['recording_offset_s'] + t, 2)} (replay)"
        source = {'current': 'Live log', 'previous': 'Previous log', 'replay': 'Replay'}[key]
        return f'{source} +{recording_time(t, 2)}'
    if key == 'replay':
        offset = section.get('recording_offset_s')
        if offset is None:
            return 'Replay' if t is None else f'Replay +{t:.3f} s'
        return 'Replay' if t is None else f'Recording {offset+t:.3f} s (replay)'
    name = 'Live log' if key == 'current' else 'Previous log'
    return name if t is None else f'{name} +{t:.3f} s'


def tracking(key, section, plain=False):
    target = f'driver_log.html#{key}'
    replay = key == 'replay'
    if not section:
        return Finding('Replay' if replay else 'Live log', 'No trace.' if replay else 'No logs/openhouse.txt.',
                       'Save a report with a recording and driver log just after the symptom.', target, state=UNKNOWN)
    if (not isinstance(section.get('losses'), list) or not all(map(v.valid_loss, section['losses']))
            or (plain and replay and v.tracking(section).rating == v.UNKNOWN)):
        return Finding(clock(key, section, None), 'Not enough data to verify the tracking intervals.',
                       'Check the original driver events and repeat the recording.', target, state=UNKNOWN)
    if not section['losses']:
        if not any(e['kind'] == 'tracking' for e in section['timeline']):
            return Finding(clock(key, section, None), 'No confirmed tracking interval in this stream.',
                           'Record the device tracking before repeating the movement.', target, state=UNKNOWN)
        if any(e['kind'] == 'lost' and e['t'] is None for e in section['timeline']):  # not a startup state
            return Finding(clock(key, section, None), 'Tracking losses appear without timestamps. '
                           'Insufficient timing evidence to measure them.',
                           'Save a report whose driver log has timestamps.', target, state=UNKNOWN)
        if idle := v.never_tracked(section):
            return Finding(clock(key, section, None), f'{idle[0]} never started tracking.',
                           'If you wore it, check that it can see a base station.', target, idle[0], state=UNKNOWN)
        return Finding(clock(key, section, None), 'No tracking interruptions were detected.' if plain else
                       'No timed transition from tracking into loss.',
                       'Check the recording covers the symptom and the device was connected.', target, state=CLEAR)

    i, loss = max(enumerate(section['losses']), key=lambda item: v.lasted(item[1], section))
    source = clock(key, section, loss.get('start_s'), plain)
    target += f'-loss-{i}'
    device = loss['device']
    if loss['duration_s'] is None:
        end = 'a disconnect' if 'disconnected_s' in loss else 'the end of the data'
        return Finding(source, f'Tracking was lost before {end}. Recovery time is unknown.',
                       'Repeat while connected through recovery. A second loss without disconnect rules out '
                       'disconnect as a necessary condition.', target, device)

    text = f"Tracking was lost for {loss['duration_s']:.3f} s."
    if plain:
        brief = ' briefly' if loss['duration_s'] < 1 else ''
        text = f"Tracking stopped{brief} and returned after {v.seconds(loss['duration_s'])}."
    test = ('Repeat the same motion facing another way, then return to the first direction. '
            'A similar loss in both directions weakens a viewing-angle explanation.')
    if replay:
        sweeps = loss.get('recorded_sweeps')
        if sweeps is None:
            text += ' Insufficient evidence to count light in this interval.'
        else:
            unit = 'sweep' if sweeps == 1 else 'sweeps'
            text += f' {sweeps:,} recorded {unit} in complete bins.'
    elif loss.get('full_windows'):
        text += f" The driver used about {loss['used']:,} of {loss['frames']:,} frames in fully contained windows."
    return Finding(source, text + recovery_text(loss, plain), test, target, device)


def light_use(key, section, plain=False):
    if not section:
        return
    target = f'driver_log.html#{key}'
    r = section['rejections']
    if not r['counts_match']:
        yield Finding(clock(key, section, None), 'The rejection breakdown is incomplete.',
                      'Compare parsed runs with the raw warning count before ranking bases.', target, state=UNKNOWN)
    elif r['groups']:
        base = max(r['bases'], key=r['bases'].get)
        i, group = next((i, g) for i, g in enumerate(r['groups']) if g['base'] == base)
        yield Finding(clock(key, section, group['runs'][0]['t'], plain),
                      f"{base} accounts for {r['bases'][base]} of {r['parsed']} rejected-light runs. "
                      f"This device had {group['count']} for {group['reason']} on that base.",
                      'Compare the same turn on a second tracker. If rejections follow one tracker across bases, '
                      'that weakens a single-base explanation.', f'{target}-reject-{i}', group['device'])
    flags = [(i, w) for i, w in enumerate(section['light_windows']) if w['most_light_unused']]
    if flags:
        i, w = max(flags, key=lambda pair: pair[1]['unused_otherwise'])
        yield Finding(clock(key, section, w['t'], plain),
                      f"The driver marked {w['unused_otherwise']:,} of {w['frames']:,} frames unused otherwise "
                      f"in the {w['seconds']:g} s window ending here.",
                      'Compare a healthy hold. A similar unused share during stable tracking weakens this lead.',
                      f'{target}-unused-{i}', w['device'])


def plane_findings(planes):
    pairs = planes['pairs']
    if not pairs:
        yield Finding('Laser planes', 'No raw Lighthouse 2.0 sweeps.', LH2_REQUIRED, 'light_planes.html', state=UNKNOWN)
        return
    for verdict in ('plane_split', 'spread_doubles', 'no_finding', None):
        group = [(i, p) for i, p in enumerate(pairs) if p['verdict'] == verdict]
        if not group:
            continue
        i, p = max(group, key=lambda pair: pair[1]['doubled_sweeps_pct'])
        prefix = (f"{base_name(p)} had {p['doubled_sweeps']:,} doubled sweeps out of {p['sweeps']:,} "
                  f"and {p['pairs']:,} timed pairs. ")
        count = f'{len(group)} device/base ' + ('pair' if len(group) == 1 else 'pairs')
        state = FINDING
        if verdict == 'plane_split':
            text = f'Plane split on {count}. Two distinct peaks fit both laser planes in one half turn.'
            test = ('Repeat at a different angle. If the loss persists without a split, '
                    'a split is not necessary for the loss.')
        elif verdict == 'spread_doubles':
            text = 'Frequent repeats, but the timing or peak evidence is inconclusive.'
            test = 'Repeat at a different angle. A broad spread again argues against a stable split.'
            state = UNKNOWN
        elif verdict is None:
            text = f'Limited evidence for {count}. {LIMITS}'
            test = 'Try a longer recording in view of that base. Rare repeats can leave too few pairs.'
            state = UNKNOWN
        else:
            text = f'{count} stayed below 10% doubled sweeps.'
            test = 'Check a shorter capture around the symptom for a brief burst.'
            state = CLEAR
        yield Finding('Laser planes, whole recording', prefix + text, test,
                      f'light_planes.html#plane-{i}', p['device'], state)


def coverage(optical, *, has_sweeps=True):
    rows = [(i, j, name, d) for i, (name, base) in enumerate(optical['bases'].items())
            for j, d in enumerate(base['devices']) if v.measured_passes(d)]
    source = 'Coverage, whole recording'
    if not rows:
        if not has_sweeps:
            return Finding(source, 'No raw Lighthouse 2.0 sweeps.', LH2_REQUIRED, 'occlusion_map.html', state=UNKNOWN)
        return Finding(source, f'No device/base combination reached {MIN_EXPECTED} adjusted expected sweeps.',
                       'Record more motion in view of the bases using the matching room map.',
                       'occlusion_map.html', state=UNKNOWN)
    i, j, name, row = min(rows, key=lambda x: x[3]['adjusted_seen']/x[3]['adjusted_expected'])
    seen, expected = row['adjusted_seen'], row['adjusted_expected']
    weak = seen / expected <= SHADOW_MAX
    rank, station_index, station, note = ranked_stations(optical)[0]
    if not weak and rank < INCOMPLETE:
        return Finding(source, f'{station}. {note}.', 'Repeat the route facing the station and compare coverage.',
                       f'occlusion_map.html#station-{station_index}', state=FINDING)
    if not weak and rank == INCOMPLETE:
        return Finding(source, 'Not enough data to verify coverage at every station.',
                       'Record more movement in view of the stations.', 'occlusion_map.html', state=UNKNOWN)
    label = 'Low coverage' if weak else 'Lowest sampled coverage'
    return Finding(source, f'{label} on {name}. {seen:,} sweeps seen out of {expected:,} expected after adjustments. '
                   'Expected counts depend on poses and the room model.',
                   'Repeat the route facing the base. If coverage stays low, body blocking alone looks less likely.',
                   f'occlusion_map.html#base-{i}-{j}', row['device'], FINDING if weak else CLEAR)


def summarize(body, radio, optical, planes, driver, *, plain=False):
    """Keep source clocks independent. Never assign a whole-session pattern to a timed loss."""
    rows = [tracking('replay', driver['replay'], plain), tracking('current', driver['current'], plain),
            *plane_findings(planes), coverage(optical, has_sweeps=bool(planes['pairs']))]
    for key in ('replay', 'current'):
        rows.extend(light_use(key, driver[key], plain))
    previous = driver['previous']
    if previous and not previous['rejections']['counts_match']:
        rows.append(Finding('Previous log', 'The previous rejection count is incomplete.',
                            'Compare with the raw warning count.', 'driver_log.html#previous', state=UNKNOWN))
    if origins := driver['origin_one_keyframe']:
        rows.append(Finding('Room origin', ', '.join(origins) + ' anchors the room. One keyframe at 0.0 mm is normal.',
                            'Check tracking separately.', 'driver_log.html#origin', state=CLEAR))
    if driver['current'] and (slow := driver['current']['slow_runframe']):
        rows.append(Finding('Live log', f"Across {len(slow)} slow RunFrame calls, the stock display driver took "
                            f"{sum(s['stock_display_ms'] for s in slow):g} of {sum(s['total_ms'] for s in slow):g} ms.",
                            'Compare tracking transitions separately from display cost.', 'driver_log.html#current-slow-0'))
    for device, entry in body['devices'].items():
        if entry.get('demo_control'):
            message = (f'Planted example. {rows[0].observation} The left foot ({device}) stayed tracked '
                       'as a control. Compare both feet on Laser planes.')
            rows[0] = replace(rows[0], observation=message)
    rows.sort(key=lambda f: (FINDING, UNKNOWN, CLEAR).index(f.state))
    if plain:
        labels = {FINDING: 'Worth checking', UNKNOWN: "Can't tell from this recording", CLEAR: 'No issue detected'}
        rows = [replace(row, state=labels[row.state], observation=row.observation
                        .replace('Tracking losses', 'Tracking interruptions')
                        .replace('Insufficient evidence to count light', 'Too little data to count light')
                        .replace('sweeps seen', 'laser passes detected')) for row in rows]
    return [(row, *role(body, row.device)) if row.device else (row, '', None) for row in rows]


def load_summary(folder):
    return summarize(*load_reports(folder))


def index_header(body):
    session = ''
    if body.get('inputs') and not body.get('anonymized') and body.get('session_id'):
        session = f'<meta name="walkthrough-session-id" content="{escape(body["session_id"])}">'
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">{SCHEMA_TAG}{session}'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Walkthrough</title>')


def notices(driver, planes, optical, roles):
    warnings = []
    if not driver.get('current'):
        warnings.append('No live driver log was included. Only replay tracking is shown.')
    if not planes.get('pairs'):
        warnings.append(LH2_REQUIRED)
    elif len(optical.get('bases', {})) == 1:
        warnings.append('With one base station, all measured time counts as limited coverage.')
    if any((driver.get(k) or {}).get('rejections', {}).get('counts_match') is False
           for k in ('current', 'previous', 'replay')):
        warnings.append('Some driver events could not be counted. See the driver log.')
    if roles is not None:
        if not role_map.usable(roles):
            warnings.append('Not enough data to show the body map.')
        elif any('Does not match' in line for line in role_map.checks(roles)):
            warnings.append('The body map totals disagree. Check the map before using these positions.')
    return warnings


def _intro(result, timeline, body, roles=None):
    symbol, color = {v.GOOD: ('&#10003;', 'var(--lit)'), v.CHECK: ('&#9888;', 'var(--hot)'),
                     v.PROBLEM: ('&#10006;', '#e34545'), v.UNKNOWN: ('&minus;', 'var(--muted)')}[result.rating]
    facts = ''.join(f'<div><dt>{escape(key)}</dt><dd>{escape(value)}</dd></div>' for key, value in result.facts)
    who = ''
    if result.device:
        link = role(body, result.device)[1]
        check = f' <a href="{link}">Check tracker placement</a>' if link else ''
        label = f' &middot; {escape(result.placement)}' if result.placement else ''
        who = f'<p><strong>{escape(result.device)}</strong>{label}{check}</p>'
    actions = []
    if timeline:
        link = f'#clip-{result.clip}' if result.clip else ''
        actions.append(f'<a href="timeline.html{link}">Show on timeline</a>')
    if result.spot:
        target = role_map.spot_id(roles, result.device, result.moment) if roles else None
        actions.append(f'<a href="role_map.html#{target or "role-" + escape(result.spot)}">See last known spot</a>')
    warning = f'<p class="warn">{escape(result.warning)}</p>' if result.warning else ''
    return f"""<section class="answer">
<span class="badge" style="color:{color}">{symbol} {result.rating}</span> &nbsp; Replay tracking
<h1>{escape(result.headline)}</h1>{who}<dl>{facts}</dl>{warning}
<h2>What this means</h2><p>{escape(result.meaning)}</p>
<h2>What to try</h2><p>{escape(result.attempt)}</p><div class="actions">{''.join(actions)}</div></section>"""


def write_index(path, recording, note=None, recording_note=None):
    from .glossary import annotate, section

    reports, timeline = load_report_set(path.parent)
    layer = load_optional(path.parent, 'role_map')
    body, radio, optical, planes, driver = reports
    usable = layer if role_map.usable(layer) else None
    result = v.overview(body, driver, timeline, usable)
    line = f'<p>{timeline_summary(timeline)}</p>' if timeline else ''
    if usable:
        line += f'<p>{escape(role_map.summary(usable))}</p>'
    absent = {'timeline.html': timeline is None, 'role_map.html': layer is None}
    links = ''.join(f'<li><a href="{name}">{title}</a></li>' for name, title in PAGES if not absent.get(name))
    warning = ''.join(f'<p class="warn">{escape(text)}</p>\n' for text in (note, recording_note) if text)
    warning += ''.join(f'<p class="warn">{escape(w)}</p>' for w in notices(driver, planes, optical, layer))
    rows = []
    for finding, device, role_link in summarize(*reports, plain=True):
        who = f'<a href="{role_link}">{escape(device)}</a>' if role_link else escape(device)
        heading = f'{who} &middot; ' if who else ''
        rows.append(f'<article><strong>{heading}{escape(finding.source)}</strong>'
                    f'<p>{escape(finding.observation)} <a href="{finding.target}">Show what happened</a></p>'
                    f'<p class="sub"><b>What to try</b> &middot; {escape(finding.test)}</p>'
                    f'<p class="status">{escape(finding.state)}</p></article>')
    tests = ''.join(f'<details><summary>{escape(name)}</summary><ol>'
                    + ''.join(f'<li>{escape(step)}</li>' for step in steps)
                    + '</ol></details>' for name, steps in v.TESTS.items())
    comparison = (escape(ANONYMOUS_COMPARISON) if body.get('anonymized') else
                  'Open each recording in Walkthrough and choose <strong>Did my change help?</strong> '
                  'on Home to add it to your private library.')
    page = f'''{index_header(reports[0])}<style>{STYLE}
a{{color:var(--blue)}}nav ul{{display:flex;flex-wrap:wrap;gap:8px 24px;padding:0;list-style:none}}
article{{display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--line);padding:16px 0}}
article p{{margin:0}}.status{{order:-1;font-weight:650;color:var(--muted);font-size:.9rem}}
.warn{{color:var(--hot)}}strong{{font-size:1.13rem}}
.answer{{padding:clamp(16px,4vw,36px)}}h1{{font-size:clamp(26px,4vw,36px)}}h2{{font-size:1.2rem;margin-bottom:0}}
.answer p{{margin:6px 0 19px}}.badge,.actions a{{display:inline-block;font-weight:bold;border-radius:10px;
border:1px solid;padding:7px 14px}}.actions{{display:flex;gap:12px;flex-wrap:wrap}}.actions a{{text-decoration:none}}
.actions a:first-child{{background:var(--blue);color:var(--card)}}dl{{display:grid;gap:18px;background:var(--bg);
grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));padding:18px;border-radius:12px}}
dt{{color:var(--muted)}}dd{{font-size:1.4rem;font-weight:600;margin:0}}main{{overflow-wrap:anywhere}}
#glossary dl{{display:block}}#glossary dt{{font-weight:bold}}#glossary dd{{font-size:1rem;margin:0 0 12px}}
</style></head><body><main><header><p class="sub">{escape(recording)}</p></header>
{annotate(_intro(result, timeline, body, usable))}{warning}
<nav aria-label="Analysis pages"><ul>{links}</ul></nav>
<details><summary>Try this test</summary>
<p>Keep the same trackers and room map. {comparison}</p>{tests}</details>
<details><summary>Details &middot; Other checks and recording information</summary>
{line}<p>Missing motion samples are gaps in movement data. Failed radio exchanges are reported by the receiver.
Neither count measures tracking interruptions.</p>{annotate(''.join(rows))}</details>
<details><summary>Expert &middot; Driver events and laser timing</summary>
<p>{CLOCKS} Check guessed placements against what you wore.</p>
<p><a href="driver_log.html">Driver log and precise times</a> &middot;
<a href="light_planes.html">Laser timing by device</a></p></details>{section()}</main></body></html>
'''
    write_page(path, page, reports[0].get('session_id', ''))
