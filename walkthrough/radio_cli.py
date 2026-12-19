"""Radio history commands. The desktop app has the same controls under Advanced > Radio history."""

from datetime import datetime, time as clock_time
import json
import math
from pathlib import Path
import sys
from threading import Event

from . import catalog, radio_ambient, radio_history, radio_page, replay


def _date(value):
    if len(value) != 10:
        raise ValueError('Use YYYY-MM-DD.')
    return datetime.strptime(value, '%Y-%m-%d')


def _clock(value):
    if len(value) != 5:
        raise ValueError('Use HH:MM.')
    return clock_time.fromisoformat(value)


def add_command(commands):
    radio = commands.add_parser('radio', help='Doorman receiver readings over time (history, page, channel split)')
    radio.set_defaults(action=run)
    actions = radio.add_subparsers(dest='operation', required=True)
    report = actions.add_parser('report', help='build the radio history page')
    suggest = actions.add_parser('suggest', help='compare day and evening channel splits')
    for command in (report, suggest):
        command.add_argument('sources', type=Path, nargs='*', metavar='SOURCES',
                             help='logs, watch or scan files or bug-report zips (default: update and read the history)')
        command.add_argument('--since', type=_date, metavar='YYYY-MM-DD',
                             help=f'begin here instead of using the newest {radio_history.VIEW_DAYS} days')
        command.add_argument('--morning', type=_clock, default=clock_time(6), metavar='HH:MM')
        command.add_argument('--evening', type=_clock, default=clock_time(20), metavar='HH:MM')
        command.add_argument('--anonymize', action='store_true',
                             help='receiver aliases and numbered days only: no serials, dates or times')
    report.add_argument('--out', required=True, type=Path, metavar='DIR')
    report.add_argument('--bin-minutes', type=int, choices=radio_page.BIN_CHOICES, metavar='{1,5,10,30,60}')
    suggest.add_argument('--settings', type=Path, metavar='PATH', help='openhouse settings (read only)')
    suggest.add_argument('--exclude', type=int, action='append', default=[], metavar='MHZ')
    suggest.add_argument('--dongle', action='append', metavar='SERIAL')
    imported = actions.add_parser('import', help='add saved logs, watch files or bug-report zips to the history')
    imported.add_argument('sources', type=Path, nargs='*', metavar='FILE')
    imported.add_argument('--scan', type=Path, action='extend', nargs='+', default=[], metavar='FILE.jsonl',
                          help='add all-channel scans to the same private history')
    imported.add_argument('--anonymize', action='store_true', help='print counts only')
    watch = actions.add_parser('watch', help='save new readings from openhouse\'s log until stopped (Ctrl+C)')
    duration = watch.add_mutually_exclusive_group()
    duration.add_argument('--minutes', type=float, metavar='N')
    duration.add_argument('--hours', type=float, metavar='N')
    watch.add_argument('-o', dest='output', type=Path, metavar='FILE.jsonl',
                       help='write a new watch file instead of saving into the history')
    watch.add_argument('--log', type=Path, metavar='PATH')
    watch.add_argument('--label', default='room', metavar='TEXT')
    watch.add_argument('--anonymize', action='store_true', help='print counts only')
    check = actions.add_parser('check', help='check a known source against imported scans',
                               description=' '.join(radio_ambient.GUIDE))
    check.add_argument('--dongle', required=True, metavar='SERIAL')
    check.add_argument('--date', required=True, metavar='YYYY-MM-DD')
    check.add_argument('--times', required=True, nargs=6, metavar='HH:MM:SS',
                       help='start off, on, off, on, off, end')
    check.add_argument('--channels', required=True, nargs='+', metavar='MHZ')
    clear = actions.add_parser('clear', help='remove the radio history file and scan checks')
    clear.add_argument('--yes', action='store_true', help='confirm: the history cannot be restored')


def anonymous(args):
    return getattr(args, 'anonymize', False)


def history_lines(update, anonymous):
    """What an update did, in plain words. Anonymous text has counts only."""
    if update.first is None:
        lines = ['There is no radio history yet.']
    elif anonymous:
        days = (update.last.date() - update.first.date()).days + 1
        lines = [f'Added {update.added:,} readings; the history spans {radio_page.days_label(days)} '
                 f'and holds {update.total:,} readings.']
    else:
        lines = [f'Added {update.added:,} readings; the history covers {update.first:%Y-%m-%d %H:%M:%S} to '
                 f'{update.last:%Y-%m-%d %H:%M:%S} ({update.total:,} readings).']
    if update.gap:
        start, end = update.gap
        span = 'before the newest logs' if anonymous else f'between {start:%Y-%m-%d %H:%M} and {end:%Y-%m-%d %H:%M}'
        lines.append(f'No readings {span}. Either SteamVR was off, or a session was not captured '
                     '(openhouse keeps only its last two logs).')
    lines.extend(_read_notes(update))
    if update.dropped:
        lines.append(f'Removed the {update.dropped:,} oldest saved readings to keep the history within its size and '
                     'age limits.')
    if update.too_old:
        lines.append(f'Did not add {update.too_old:,} readings older than everything the history\'s size and age '
                     'limits keep.')
    return lines


def _read_notes(update):
    lines = []
    if update.skipped:
        lines.append(f'Skipped {update.skipped:,} readings stamped more than a day after this computer\'s clock.')
    if update.malformed:
        lines.append(f'Skipped {update.malformed:,} malformed JSONL rows.')
    if update.partial:
        lines.append(f'{update.partial} very large log{"s were" if update.partial != 1 else " was"} '
                     'read from the newest part only.')
    return lines


def _events(args):
    """Explicit sources bypass the history. Otherwise update the history and read its newest days."""
    if args.sources:
        events, read = radio_history._collect(args.sources, since=args.since)
        notes = _read_notes(read)
        for note in notes:
            print(note)
        return events, False, notes
    update = radio_history.update_history()
    lines = history_lines(update, anonymous(args))
    for line in lines:
        print(line)
    events, limited = radio_history.view_events(since=args.since)
    return events, limited, lines[1:]


def _watch(args):
    if args.output is not None and args.output.suffix.lower() != '.jsonl':
        raise replay.InputError('Choose a watch file ending in .jsonl.')
    seconds = None
    if args.minutes is not None or args.hours is not None:
        seconds = args.minutes * 60 if args.minutes is not None else args.hours * 3600
        if not math.isfinite(seconds) or seconds <= 0 or seconds >= (datetime.max - datetime.now()).total_seconds():
            raise replay.InputError('Choose a positive watch duration.')
    if args.output is not None and seconds is None:
        raise replay.InputError('A watch file needs --minutes or --hours.')
    if args.log is not None and not args.log.is_file():
        raise FileNotFoundError(f'Cannot find log file: {args.log}')
    log = args.log or radio_history.default_log_folder() / radio_history.LOG_NAMES[1]
    print('Watching openhouse\'s log. Press Ctrl+C to stop.', file=sys.stderr, flush=True)
    if args.output is not None:
        count = radio_history.watch(log, args.output, seconds, args.label)
        print(f'Saved {count:,} readings' + ('.' if anonymous(args) else f' to {args.output}'))
        return 0
    count = radio_history.watch_history(log, stop=Event(), seconds=seconds)
    print(f'Saved {count:,} new readings to the radio history.')
    return 0


def _percent(value):
    return 'insufficient data' if value is None else f'{value:.2f}%'


def suggestion_lines(split, names, morning, evening, *, hide_times=False):
    lines = []
    shown = radio_page.split_names(split, names)
    if any(split['reasons'][period] is None for period in ('day', 'evening')):
        lines.append(radio_page.estimate_note(split))
    if not hide_times:
        lines.append(f'Day {morning:%H:%M}-{evening:%H:%M}, evening {evening:%H:%M}-{morning:%H:%M} (local)')
    for period in ('day', 'evening'):
        lines.append(f'\n{period.capitalize()}')
        reason = split['reasons'][period]
        if reason:
            lines.append(reason + (' This is your current split, not a tested suggestion.' if split[period] else ''))
        lines.append('Receiver | Current MHz | Estimated failed radio exchanges | Observed failures (windows)'
                     + ('' if reason else ' | Proposed MHz | Estimated failed radio exchanges'))
        for serial, row in radio_history.period_rows(split, period).items():
            line = (f"{shown[serial]} | {row['current']} | "
                    f"{radio_history.estimate_text(row['current_pct'], row['current_measured'])} | "
                    f"{_percent(row['observed_pct'])} ({row['windows']})")
            if not reason:
                line += (f" | {row['proposed']} | "
                         f"{radio_history.estimate_text(row['proposed_pct'], row['proposed_measured'])}")
            lines.append(line)
        lines.extend(radio_page.worse_notes(split, period, names))
    return lines


def _suggest(args, events):
    if args.morning >= args.evening:
        raise replay.InputError('--morning must come before --evening.')
    if any(freq not in radio_history.FREQUENCIES for freq in args.exclude):
        raise replay.InputError('--exclude needs a Doorman channel in MHz.')
    if args.settings is not None and not args.settings.is_file():
        raise FileNotFoundError(f'Cannot find settings file: {args.settings}')
    policy = radio_history.read_policy(args.settings or radio_history.default_settings())
    names = radio_page.names_for(events, anonymous(args))
    dongles = [radio_history.receiver_key(key) for key in args.dongle or ()] or radio_history.recent_dongles(events)
    if not dongles:
        print(radio_page.NO_ROWS + '. ' + radio_page.NO_ROWS_HELP)
        return 0
    if any(serial not in names for serial in dongles):
        raise replay.InputError('No readings for a selected receiver. Check --dongle.')
    try:
        split = radio_history.suggest_split(events, policy, morning=args.morning, evening=args.evening,
                                            exclude=args.exclude, dongles=dongles)
    except radio_history.NoSplit as reason:
        print(reason)  # an honest answer, not a failure
        return 0
    for line in suggestion_lines(split, names, args.morning, args.evening, hide_times=anonymous(args)):
        print(line)
    supported = [period for period in ('day', 'evening') if split['reasons'][period] is None]
    if supported and anonymous(args):
        print('The settings to paste contain receiver serials. Run without --anonymize to see them.')
    elif supported:
        print('The settings below contain your receiver serials. Paste them into your own settings; do not post them.')
        for period in supported:
            print(f'{period.capitalize()} settings')
            print(json.dumps(radio_history.settings_block(policy, split, period), indent=2))
    return 0


def run(args):
    private = not anonymous(args)
    if args.operation == 'watch':
        return _watch(args)
    if args.operation == 'check':
        print(radio_ambient.run_check(args.dongle.upper(), args.date, ' '.join(args.times), ' '.join(args.channels)))
        return 0
    if args.operation == 'clear':
        if not args.yes:
            raise replay.InputError('Add --yes to remove the radio history. It cannot be restored.')
        print('Removed the radio history.' if radio_history.clear_history() else 'There is no radio history.')
        return 0
    if args.operation == 'import':
        if not (args.sources or args.scan):
            raise replay.InputError('Choose a log, bug report, watch file or scan to import.')
        if any(path.suffix.lower() != '.jsonl' for path in args.scan):
            raise replay.InputError('--scan takes JSONL files.')
        for line in history_lines(radio_history.update_history(sources=args.sources + args.scan), not private):
            print(line)
        return 0
    if args.operation == 'report' and not private:
        catalog.check_report_folder(replay._scratch_location(args.out), require_empty=True)
    events, limited, notes = _events(args)
    if limited:
        print(radio_page.LIMIT_NOTE)
    if args.operation == 'suggest':
        return _suggest(args, events)
    if not any(event['type'] in ('channels', 'scan', 'miss') for event in events):
        print(radio_page.NO_ROWS + '.')
    split, split_error = radio_page.suggestion(events, morning=args.morning, evening=args.evening)
    page = radio_page.write(events, args.out, bin_minutes=args.bin_minutes, anonymous=not private, limited=limited,
                            notes=notes, morning=args.morning, evening=args.evening, split=split,
                            split_error=split_error, timeline_days=None if args.since else radio_page.TIMELINE_DAYS)
    print(f'Open radio history: {page}' if private else 'Open radio_history.html in the output folder.')
    return 0
