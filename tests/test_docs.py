"""Player instructions for the desktop and offline reports."""

import argparse
from pathlib import Path
import re

import pytest

from walkthrough import cli, findings, radio_ambient, station_check


ROOT = Path(__file__).resolve().parents[1]
GUIDES = (ROOT / 'README.md', *sorted((ROOT / 'docs').glob('*.md')))
# Other tests read these as ASCII, so a curly quote or a long dash pasted into one fails far from the cause.
ASCII = ('README.md', 'docs/command-line.md', 'docs/desktop-app.md', 'docs/recordings-and-replay.md', 'docs/video.md')
COMMAND = re.compile(r'(?:python|py(?: -3\.\d+)?) -m walkthrough(\.app)?(?![\w.])([^`|]*)')
OPTION = re.compile(r'(?<![\w-])--[a-z][a-z-]*')
# The README installs and starts with py -3.12. A guide that writes python says so once, in these words.
BRIDGE = ('Commands on this page start with `python`. If you installed Walkthrough as the '
          '[README](../README.md#get-the-app) shows, type `py -3.12` instead.')
# Options of other programs that the guides name: py --list, python --version and winget install --id.
OTHER_PROGRAMS = {'--list', '--version', '--id'}
# Menus outside the app: GitHub, VRChat with Echo Easy, OBS, and the Details list of a saved report.
# Every other bold "A > B" path has to start at an app page.
OTHER_MENUS = {'Issues', 'Action Menu', 'Clones', 'Sources', 'Transform', 'Details'}


def _code(text):
    """Each piece of code in a guide with its line number: fenced lines whole, and inline code spans."""
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith('```'):
            fenced = not fenced
        elif fenced:
            yield number, line
        else:
            for span in re.findall(r'`([^`]+)`', line):
                yield number, span


def _captured(start):
    """The argument parser a command line builds, taken just before it would read the arguments."""
    class Captured(Exception):
        pass

    def capture(parser, *args, **kwargs):
        raise Captured(parser)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(argparse.ArgumentParser, 'parse_args', capture)
        with pytest.raises(Captured) as caught:
            start()
    return caught.value.args[0]


def _options(parser):
    return {option for action in parser._actions if action.help is not argparse.SUPPRESS
            for option in action.option_strings}


def _commands(parser, name=()):
    """{('catalog', 'add'): {'--report', ...}} for the parser and every command below it."""
    found = {name: _options(parser)}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for word, child in action.choices.items():
                found.update(_commands(child, (*name, word)))
    return found


@pytest.fixture(scope='module')
def commands():
    found = _commands(_captured(lambda: cli.main([])))
    assert {('run',), ('demo',), ('catalog', 'add'), ('radio', 'report')} <= set(found)
    return found


@pytest.fixture(scope='module')
def app_options():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import main

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('OPENBLAS_NUM_THREADS', '1')  # _launch sets it when it is missing
        return _options(_captured(lambda: main._launch([], None)))


def _headings(path):
    """The link anchors GitHub makes for a guide's headings."""
    anchors, fenced = set(), False
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.lstrip().startswith('```'):
            fenced = not fenced
        elif not fenced and (heading := re.match(r'#{1,6} +(.+?) *$', line)):
            title = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', heading[1])
            anchor = re.sub(r'[^\w\- ]', '', title.lower()).replace(' ', '-')
            repeat = sum(known == anchor or re.fullmatch(re.escape(anchor) + r'-\d+', known) is not None
                         for known in anchors)
            anchors.add(f'{anchor}-{repeat}' if repeat else anchor)
    return anchors


def test_documented_app_controls():
    """Check the report links and bold app navigation paths in the player guides."""
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import home, privacy

    labels = {home.LABELS.get(tab, tab) for tab in home.PRIMARY + home.ADVANCED}
    labels.add(privacy.LABEL)
    labels.update(home.WIRELESS.values())
    labels.update((home.TRACKERS | home.OVERVIEW).values())  # view buttons are drawn from these tables, not from a label in the code
    labels.add('Advanced')
    for source in (ROOT / 'walkthrough/app').glob('*.py'):
        controls = re.findall(r"(?:button|combo|header|Action)\(f?'([^'#]+)", source.read_text(encoding='utf-8'))
        labels.update(name.split('   /   ')[0] for name in controls)
    reports = (ROOT / 'docs/reports.md').read_text(encoding='utf-8')
    for _, title in findings.PAGES:
        assert f'| {title} |' in reports
    for doc in (ROOT / 'README.md', *(ROOT / 'docs').glob('*.md')):
        text = doc.read_text(encoding='utf-8')
        for path in re.findall(r'\*\*([^*\n]+ > [^*\n]+)\*\*', text):
            first, *rest = path.split(' > ')
            if first in labels:
                assert set(rest) <= labels, (doc.name, path)


def test_timeline_comparison_and_radio_directions():
    timeline = (ROOT / 'docs/timeline-and-trim.md').read_text(encoding='utf-8')
    assert 'orange marker' in timeline
    assert 'Seconds to include before' in timeline and 'Seconds to include after' in timeline
    sessions = (ROOT / 'docs/sessions.md').read_text(encoding='utf-8')
    page = sessions.index('compare.html')
    assert sessions.index('Open comparison folder') < page < sessions.index('Detailed measurements')
    assert 'Radio history' in ' '.join(radio_ambient.GUIDE)


def test_download_links_name_this_version():
    """The guides link the release download by name, so a version bump has to update them."""
    version = re.search(r'^version = "(.+)"', (ROOT / 'pyproject.toml').read_text(encoding='utf-8'), re.M)[1]
    tag = re.sub(r'b(\d+)$', r'-beta.\1', version)
    link = f'/releases/download/v{tag}/walkthrough-{tag}.zip'
    for name in ('README.md', 'docs/command-line.md', 'docs/video.md'):
        links = re.findall(r'/releases/download/v[^/]+/walkthrough-\d[^)]*', (ROOT / name).read_text(encoding='utf-8'))
        assert links == [link], name


def test_documented_commands_and_options_exist(commands, app_options):
    """Every `python -m walkthrough ...` line in the guides names a real command and only options it takes."""
    every_option = set().union(app_options, *commands.values())
    checked = 0
    for guide in GUIDES:
        for number, code in _code(guide.read_text(encoding='utf-8')):
            where = f'{guide.name}:{number}'
            for app, rest in COMMAND.findall(code):
                words = rest.split(' #')[0].split()
                used = {option for word in words for option in OPTION.findall(word.split('=')[0])}
                if app:
                    assert used <= app_options, where
                    continue
                if not words or words[0].startswith('-'):
                    continue
                name = ()
                while len(words) > len(name) and (*name, words[len(name)]) in commands:
                    name = (*name, words[len(name)])
                assert name, f'{where}: no command {words[0]}'
                assert used <= commands[name], f'{where}: {" ".join(name)} has no {sorted(used - commands[name])}'
                checked += 1
            assert set(OPTION.findall(code)) <= every_option | OTHER_PROGRAMS, where
    assert checked >= 40  # the guides hold far more; a broken pattern must not pass by finding nothing


def test_local_links_and_pictures_exist():
    """Links between the guides lead to a file and a heading that exist. Every picture is on disk and shown."""
    shown = set()
    for guide in GUIDES:
        text = guide.read_text(encoding='utf-8')
        targets = re.findall(r'\]\(([^)\s]+)\)', text) + re.findall(r'(?:href|src)="([^"]+)"', text)
        for target in targets:
            if re.match(r'[a-z][a-z0-9+.-]*:', target):
                continue  # a web address
            name, _, anchor = target.partition('#')
            path = (guide.parent / name).resolve() if name else guide
            assert path.is_file() and ROOT in path.parents, (guide.name, target)
            if anchor:
                assert path.suffix == '.md' and anchor in _headings(path), (guide.name, target)
            if path.suffix == '.png':
                shown.add(path)
    assert shown == set((ROOT / 'docs/images').glob('*.png'))


def test_bold_paths_start_at_an_app_page():
    """A page name with a typo must not slip past test_documented_app_controls, which skips paths it does not know."""
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import home

    pages = {home.LABELS.get(tab, tab) for tab in home.PRIMARY + home.ADVANCED} | {'Advanced', 'About'}
    for guide in GUIDES:
        for path in re.findall(r'\*\*([^*\n]+ > [^*\n]+)\*\*', guide.read_text(encoding='utf-8')):
            assert path.split(' > ')[0] in pages | OTHER_MENUS, (guide.name, path)


def test_guides_stay_ascii_where_other_tests_read_them_as_ascii():
    for name in ASCII:
        text = (ROOT / name).read_text(encoding='utf-8')
        odd = sorted({character for character in text if ord(character) > 126})
        assert not odd, (name, odd)


def test_about_version_is_the_project_version():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import safety

    version = re.search(r'^version = "(.+)"', (ROOT / 'pyproject.toml').read_text(encoding='utf-8'), re.M)[1]
    assert safety.VERSION == version


def test_openhouse_buttons_are_named_as_openhouse_shows_them():
    """The openhouse overlay says Record session and Stop recording."""
    for guide in GUIDES:
        assert 'Record Session' not in guide.read_text(encoding='utf-8'), guide.name


def _section(name, heading, end='\n## '):
    return (ROOT / name).read_text(encoding='utf-8').split(heading)[1].split(end)[0]


def test_guides_with_commands_say_which_python_to_type():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'py -3.12 -m pip install ".[app]"' in readme and 'py -3.12 -m walkthrough.app' in readme
    assert 'type `py -3.12` in its place' in _section('README.md', '## Guides')
    told = []
    for guide in GUIDES[1:]:
        text = guide.read_text(encoding='utf-8')
        # ai-prompts.md is prompt text for AI clients and ships inside the package. whats-new.md is release notes.
        if guide.name not in ('ai-prompts.md', 'whats-new.md') and any('python -m ' in code for _, code in _code(text)):
            assert text.count(BRIDGE) == 1, guide.name
            told.append(guide.name)
    assert {'command-line.md', 'video.md', 'mcp.md'} <= set(told)


def test_readme_says_how_to_start_again_and_how_to_update():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import shell

    start = _section('README.md', '### Start it next time', '\n### ')
    assert '**About > Create Start menu shortcut**' in start and '**Create shortcut**' in start
    update = _section('README.md', '### Update to a newer version', '\n### ')
    assert '**Open Start menu folder**' in update and 'never replaces it' in update
    assert 'already in the Start menu' in shell.EXISTS  # what the update step says Walkthrough tells you
    app = (ROOT / 'walkthrough/app/main.py').read_text(encoding='utf-8')
    for label in ('Create Start menu shortcut', 'Create shortcut', 'Open Start menu folder'):
        assert f"imgui.button('{label}')" in app, label
    # Where the update step says the app keeps reports and settings.
    kept = '`%LOCALAPPDATA%' + chr(92) + 'Walkthrough`'
    assert kept in update
    assert "_local_appdata() / 'Walkthrough' / 'settings.json'" in app
    assert "_local_appdata() / 'Walkthrough' / 'Reports'" in app
    assert '**About** shows' in _section('README.md', '## Feedback')


def test_station_check_limits_are_in_the_guides():
    oldest = 'lhtool ' + '.'.join(map(str, station_check.OLDEST_TOOL)) + ' or newer'
    assert oldest in station_check.OLD_TOOL
    guide = _section('docs/desktop-app.md', '**Did a base station get bumped?**')
    assert oldest in guide and 'in the demo' in guide and '**Hide device IDs and locations**' in guide
    assert f'{station_check.LIMIT_S / 60:g} minutes' in guide
    assert f'{station_check.MOVED_CM:g} cm' in guide and f'{station_check.TURNED_DEG:g} degrees' in guide
    sources = [source.read_text(encoding='utf-8') for source in (ROOT / 'walkthrough/app').glob('*.py')]
    for label in ('Did a station move?', 'Check for moved stations', 'Check again'):
        assert f'{label}**' in guide, label
        assert any(f"'{label}'" in source for source in sources), label
    assert oldest in _section('docs/command-line.md', '## Did a base station move?')


def test_readme_words_come_from_the_glossary():
    pytest.importorskip('imgui_bundle')
    from walkthrough import glossary
    from walkthrough.app import home

    entries = {word: text for group in glossary.GROUPS.values() for word, text in group.items()}
    words = _section('README.md', '## Words you will meet')
    rows = re.findall(r'^\| ([^|]+) \| ([^|]+) \|$', words, re.M)[2:]  # after the heading row and the rule
    assert len(rows) >= 5
    for word, meaning in rows:
        assert entries[word] == meaning, word
    assert f'**{home.HELP}**' in words


def test_readme_is_honest_about_reflections_and_the_command_line():
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'eflection' not in _section('README.md', '## What happened?')  # not one of the main answers
    assert 'Walkthrough does not include the tool that makes one' in readme
    assert 'Walkthrough does not include the analyzer that makes one' in (
        ROOT / 'docs/recordings-and-replay.md').read_text(encoding='utf-8')
    assert '| Make a video (command line) |' in readme and '| Compare stock and openhouse (command line) |' in readme
