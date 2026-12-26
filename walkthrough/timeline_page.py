"""Self-contained Timeline report, rendered only from structured measurements."""

from html import escape
from itertools import groupby

from .jump_verdict import cm
from .report import recording_time as clock, station_name, table
from .timeline import CLASSES
from .verdicts import seconds, worn_clip

TITLE = 'Timeline'
COLORS = dict(zip(CLASSES, ('var(--line)', 'var(--lit)', 'var(--blue)', 'var(--block)', 'var(--visited)')))


def unplaced_warning(count):
    """The CLI and app warning for problem events without a time on the recording clock."""
    events = '1 problem event has' if count == 1 else f'{count} problem events have'
    return f'{events} no time on the recording clock. A quiet stretch may still contain one.'


def unplaced_note(data):
    count = data.get('unplaced_problems', 0)
    if not count:
        return ''
    return (f' <strong>{count} problem event{"s" if count != 1 else ""} could not be placed on the recording '
            'clock, so a quiet stretch may still contain one. Check Overview before skipping.</strong>')


def clip_times(start, end):
    digits = 2 if end - start < 1 else 0
    while start < end and digits < 6 and clock(start, digits) == clock(end, digits):
        digits += 1
    return clock(start, digits), clock(end, digits)


def summary(data):
    clips = data['clips']
    total = sum(c['end_s'] - c['start_s'] for c in clips)
    unit = 'clip' if len(clips) == 1 else 'clips'
    count = data.get('unplaced_problems', 0)
    unplaced = f' {count} problem event{"s" if count != 1 else ""} could not be placed in time.' if count else ''
    off = sum(not worn_clip(clip) for clip in clips)
    off = f' {off} of them {"is" if off == 1 else "are"} from time when the tracker was not worn.' if off else ''
    return (f'{data["quiet_pct"]:.0f}% of this session was quiet. '
            f'{len(clips)} suggested {unit}, total {clip_times(0, total)[1]}.{off}{unplaced}')


def weight(event):
    """What to name first of the marks in one clip. One from time when the tracker was not worn comes last."""
    return not event.get('not_worn'), event['severity']


def evidence(row, names=None):
    """names: report.station_names() of a private report, which stores serials."""
    kind = row['kind']
    if kind == 'loss':
        kind = 'tracking interruption'
        duration = row.get('duration_s')
        detail = seconds(duration) if row['recovered'] and duration is not None else 'recovery time unknown'
    elif kind == 'disconnect':
        kind = 'disconnected'
        detail = f"no tracking for {seconds(row['duration_s'])}" if row.get('duration_s') is not None else 'did not come back'
    elif kind == 'jump':
        detail = cm(row['distance_m'])
    elif kind == 'freeze':
        detail = seconds(row['duration_s'])
    elif kind == 'sample gap':
        kind = 'missing motion samples'
        detail = f'{row["missing"]} of {row["expected"]} missing'
    elif kind == 'rejection':
        detail = f'{row["frames"]} frames, {station_name(str(row["base"]), names)}'
    elif kind == 'split activity':
        detail = (f'Base station {row["channel"]}, {row["doubled"]}/{row["sweeps"]} doubled sweeps '
                  f'in minute {row["minute"] + 1}')
    else:
        detail = f'{row["severity"]:.2f} times fast threshold'
    worn = ', not worn' if row.get('not_worn') else ''
    return f'{row["device"]} at {clock(row["start_s"], 2)}, {kind} ({detail}{worn})'


def _bands(data, *, markers=False, names=None):
    duration = data['duration_s'] or 1
    scale = 1000 / duration
    parts = ['<div class="tracks"><span>Recording time</span><div class="ticks">']
    parts.extend(f'<span>{clock(i * duration / 4)}</span>' for i in range(5))
    parts.append('</div><b>Problems</b><div class="lane">')
    for number, clip in enumerate(data['clips'], 1):
        for row in clip['evidence']:
            left = 100 * row['start_s'] / duration
            width = 100 * (row['end_s'] - row['start_s']) / duration
            title = escape(evidence(row, names))
            parts.append(f'<a href="#clip-{number}" aria-label="{title}" title="{title}" '
                         f'style="left:{left:.4f}%;width:{width:.4f}%"></a>')
    parts.append('</div>')
    if markers:
        return ''.join(parts) + '</div>'
    for name, device in data['devices'].items():
        parts.append(f'<span>{escape(name)}<br><small>{escape(device["kind"])}</small></span>'
                     '<svg viewBox="0 0 1000 24" preserveAspectRatio="none">')
        # One block per run of equal seconds: a tracker at rest for an hour is one block, not 3,600.
        for level, run in groupby(enumerate(device['bins']), key=lambda item: item[1]['activity']):
            run = list(run)
            first, count = run[0][0], len(run)
            measured = []
            for field, unit in (('accel_g', 'g'), ('gyro_dps', 'deg/s gyro'),
                                ('speed_mps', 'm/s'), ('angular_dps', 'deg/s replay')):
                values = [b[field] for _, b in run if b[field] is not None]
                if values:
                    measured.append(f'{max(values):.3f} {unit}')
            if count == 1:
                title = ', '.join([f'{clock(first)}, {level}', *measured])
            else:
                title = f'{clock(first)} to {clock(min(first + count, duration))}, {level}'
                if measured:
                    title += ', highest ' + ', '.join(measured)
            parts.append(f'<rect x="{first * scale:.4f}" width="{count * scale + .05:.4f}" height="24" '
                         f'fill="{COLORS[level]}"><title>{title}</title></rect>')
        parts.append('</svg>')
    return ''.join(parts) + '</div>'


def _clips(data, clips, first, names=None):
    parts = []
    for number, clip in enumerate(clips, first):
        start, end = clip['start_s'], clip['end_s']
        first_time, last_time = clip_times(start, end)
        rows = sorted(clip['evidence'], key=weight, reverse=True)
        command = (f'python -m walkthrough trim report.zip --clip {number} --pre-roll {data["pre_roll_s"]} '
                   f'--post-roll {data["post_roll_s"]} --out clip-{number}.zip')
        parts.append(f'<article id="clip-{number}"><h3 title="{start:.3f} to {end:.3f} s">#{number} &nbsp; {first_time} to {last_time}</h3>'
                     f'<p>{escape(evidence(rows[0], names))}</p>')
        parts.extend(f'<p>{escape(evidence(row, names))}</p>' for row in rows[1:] if row['kind'] in ('loss', 'disconnect'))
        parts.append('<details><summary>Expert · Trim this clip</summary>'
                     '<p>Run this in the folder with pyproject.toml. Replace report.zip with your original file.</p>'
                     f'<code>{escape(command)}</code></details>')
        other = [row for row in rows[1:] if row['kind'] not in ('loss', 'disconnect')]
        if other:
            items = ''.join(f'<li>{escape(evidence(e, names))}</li>' for e in other)
            parts.append(f'<details><summary>{len(other)} more markers</summary><ul>{items}</ul></details>')
        parts.append('</article>')
    return ''.join(parts) or '<p>None found.</p>'


def render(data, names=None):
    key = ' '.join(f'<span class="key" style="background:{color}"></span> {level}'
                   for level, color in COLORS.items())
    shares = table(['Device', *(x.title() + ' %' for x in CLASSES)],
                   ([name, *['-' if row['share_pct'][x] is None else f'{row["share_pct"][x]:.1f}'
                             for x in CLASSES]] for name, row in data['devices'].items()))
    fastest = table(['Device', 'Start', 'End', 'Times fast threshold'],
                    ([r['device'], clock(r['start_s'], 2), clock(r['end_s'], 2), f'{r["score"]:.2f}']
                     for r in data['fastest']))
    quiet = table(['Skip from', 'To', 'Length'],
                  ([clock(a), clock(b), clock(b-a)] for a, b in data['quiet']))
    return f"""<style>
.tracks{{display:grid;grid-template-columns:minmax(7em,18%) 1fr;align-items:center;gap:6px 12px;
font-size:.86rem;overflow-wrap:anywhere}}.tracks svg,.lane{{width:100%;height:24px}}
.ticks{{display:flex;justify-content:space-between;font-variant-numeric:tabular-nums}}
.lane{{position:relative;background:var(--bg)}}.lane a{{position:absolute;height:100%;min-width:4px;
background:var(--hot);border-radius:3px}}.lane a:hover,.lane a:focus{{outline:2px solid var(--ink)}}
article{{padding:10px 0;border-top:1px solid var(--line)}}code{{display:block;user-select:all;
overflow-wrap:anywhere;background:var(--bg);padding:10px}}a{{color:var(--blue)}}
</style><p><strong>{summary(data)}</strong> <a href="#suggestions">Problems</a> &middot;
<a href="#fast">Fast movement</a> &middot; <a href="#quiet">Skip quiet stretches</a></p>
<section id="suggestions"><h2>Suggested problem clips</h2>
{_bands(data, markers=True, names=names)}
<p>Select an orange marker to see its clip. Only timed problems appear here.{unplaced_note(data)}</p>
{_clips(data, data['clips'], 1, names)}
<details><summary>Details · How to trim and verify a clip</summary>
<p>Ranked by strongest evidence. Overlapping windows include {data['pre_roll_s']:g} s before
and {data['post_roll_s']:g} s after events where available. Replace <b>report.zip</b> with the original input.
Trim checks the entire displayed range. It adds 15 s of replay warm-up where available and extends it
back to the recording start if needed. The command reports the warm-up saved in the private ZIP.
This extra time does not change clip numbers or merge clips.</p>
</details></section>
<section><h2>Motion by second</h2><p>{key}</p>{_bands(data)}
<p class="sub">Hover for sensor and replay measurements. A block of equal seconds shows its highest values.
Split markers show peak doubled sweeps in a minute
on a pair flagged by Laser timing.</p>
<details><summary>Time in each class</summary>{shares}</details></section>
<section id="fast"><h2>Fast movement</h2><p>Highlights are ranked separately and can overlap problem clips.</p>
<details><summary>Fastest one-second windows</summary>{fastest}</details>
{_clips(data, data['highlights'], len(data['clips']) + 1, names)}</section>
<section id="quiet"><h2>Longest quiet stretches</h2><p>All measured devices were still,
allowing light headset motion, and no timed problem evidence fell in them.</p>{quiet}</section>"""
