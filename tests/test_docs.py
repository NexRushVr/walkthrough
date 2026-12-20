"""Player instructions for the desktop and offline reports."""

from pathlib import Path
import re

import pytest

from walkthrough import findings, radio_ambient


ROOT = Path(__file__).resolve().parents[1]


def test_documented_app_controls():
    """Check the report links and bold app navigation paths in the player guides."""
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import home

    labels = {home.LABELS.get(tab, tab) for tab in home.PRIMARY + home.ADVANCED}
    labels.update(home.WIRELESS.values())
    labels.add('Advanced')
    for source in (ROOT / 'walkthrough/app').glob('*.py'):
        controls = re.findall(r"(?:button|combo|header)\(f?'([^'#]+)", source.read_text(encoding='utf-8'))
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
