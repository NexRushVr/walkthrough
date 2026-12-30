"""A tracker whose radio goes away for a second or more, and comes back. One that was switched off looks similar."""
import numpy as np
import pytest

from walkthrough import radio_link, verdicts as v

BINS, RATE = 10, 25  # a second, and motion samples in each
FOOT, KNEE = 'LHR-ABCDEF01', 'LHR-ABCDEF02'


class Session:
    def __init__(self, seconds=600, link='stock receiver', devices=(FOOT, KNEE)):
        self.seconds, self.devices, self.link = seconds, list(devices), link
        self.received = np.full((seconds * BINS, len(devices)), RATE)
        self.missing = np.zeros_like(self.received)
        self.states = [(100., device, 'tracking') for device in devices]

    def silent(self, start, end, devices=(FOOT,), replay=True):
        """No data at all. A stock receiver's gap is counted when data returns, a long one of a dongle never is."""
        first, last = round(start * BINS), round(end * BINS)
        for device in devices:
            i = self.devices.index(device)
            self.received[first:last, i] = 0
            if self.link == 'stock receiver' and last < len(self.received):
                self.missing[last, i] += (last - first) * RATE
            if replay and end - start > 1:
                self.states += [(101. + start, device, 'disconnected'), (100.1 + end, device, 'tracking')]
        return self

    def weak(self, start, end, share, device=FOOT):
        part = slice(round(start * BINS), round(end * BINS)), self.devices.index(device)
        self.missing[part] = round(RATE * share)
        self.received[part] -= round(RATE * share)
        return self

    def card(self, off=None, exchange=None, body=None):
        info = dict(devices=self.devices, bin_s=.1, capture_start=100.,
                    metadata=[dict(endpoints=[[self.link, 0x2101, 0]], gap_check=dict(period_ticks=192000, missing=0))
                              for _ in self.devices])
        got, gone = self.received, self.missing
        devices = {device: dict(motion_measured=True, missing_pct=100 * int(gone[:, i].sum()) / int((got + gone)[:, i].sum()),
                                **(dict(radio_exchange=dict(mean_loss_pct=exchange, windows=[dict(loss_pct=exchange)]))
                                   if exchange is not None else {})) for i, device in enumerate(self.devices)}
        self.rows = radio_link.measure(info, got, gone, sorted(self.states), off)
        return v._named_wireless(dict(devices=devices), body or {}, dict(radio_link=self.rows))


def says(card):
    return f'{card.headline} {card.meaning} {card.attempt}'


@pytest.mark.parametrize('exchange', [None, 4.])
@pytest.mark.parametrize('link', ['stock receiver', 'doorman'])
@pytest.mark.parametrize('every, length', [(5, 1.2), (15, 3), (20, 3), (60, 5), (300, 4)])
def test_a_tracker_that_keeps_losing_its_radio_is_not_good(every, length, link, exchange):
    session = Session(link=link)
    times = range(20, 590, every)
    for t in times:
        session.silent(t, t + length)
    card = session.card(exchange=exchange)
    assert card.rating == v.CHECK and card.device == FOOT
    assert f'{len(times)} times' in card.headline and 'closer' in card.attempt and 'No change' not in says(card)


def test_a_longer_dropout_is_never_rated_better_than_a_shorter_one():
    for length in (.9, 1., 1.1, 1.2, 2.):
        session = Session()
        for t in range(20, 590, 5):
            session.silent(t, t + length)
        assert session.card().rating == v.CHECK, length


def test_long_dropouts_again_and_again_are_not_somebody_switching_it_off():
    for length in (7.9, 8.1, 10, 25):
        session = Session()
        for t in range(20, 580, 60):
            session.silent(t, t + length)
        card = session.card()
        assert card.rating == v.CHECK and '10 times' in card.headline, length
        assert ('switched off' in card.meaning) == (length > 8)
    # Off and on twice in an evening does happen. It does not count beside two short ones either.
    assert Session().silent(100, 125).silent(300, 325).card().rating == v.GOOD
    card = Session().silent(100, 101.2).silent(200, 201.3).silent(300, 325).card()
    assert card.rating == v.CHECK and '2 times' in card.headline and '1.3 seconds' in card.meaning


def test_two_are_enough_and_both_marks_of_one_dropout_count_once():
    session = Session().silent(100, 101.3)
    session.states.append((201.35, FOOT, 'disconnected'))  # a replay can list one dropout twice
    session.received[1006, 0] = 3  # a few samples as it joins again
    assert session.card().rating == v.GOOD
    card = session.silent(499.4, 500.6).card()
    assert card.rating == v.CHECK and '2 times' in card.headline
    assert '1.3 seconds' in card.meaning and '1:40' in card.meaning  # the longest one, and where to look


def test_one_dropout_is_named_and_never_passed_over():
    for exchange in (None, 4.):
        for link in ('stock receiver', 'doorman'):
            card = Session(link=link).silent(458, 459.3).card(exchange=exchange)
            assert card.rating == v.GOOD
            assert '1.3 seconds' in card.meaning and '7:38' in card.meaning and FOOT in card.meaning
            assert 'switched off' not in card.meaning and card.attempt == 'No change needed.'
    assert 'no data' not in says(Session().card())
    # The other tracker is the one that the card is about.
    card = Session().silent(458, 459.3).weak(0, 600, .04, KNEE)
    card = card.card()
    assert card.device == KNEE and card.rating == v.CHECK


def test_a_tracker_that_was_switched_off_or_put_away_does_not_count():
    session = Session().silent(100, 125).silent(300, 340)
    session.received[3405:3417, 0] = 0  # and a short pause while it connects again
    card = session.card()
    assert card.rating == v.GOOD and 'switched off' in card.meaning and '2 times' in card.meaning
    assert 'No change' not in card.attempt and 'If you did not switch it off' in card.attempt
    away = Session()
    for t in (100, 120, 140):
        away.silent(t, t + 3)
    card = away.card(off={FOOT: [(95, 150)]})
    assert card.rating == v.GOOD and 'data' not in card.meaning.replace('while the device was sending', '')
    assert away.card().rating == v.CHECK


def test_a_tracker_that_never_came_back_is_named():
    card = Session().silent(300, 600).card()
    assert card.rating == v.GOOD and '5 minutes at 5:00' in card.meaning and FOOT in card.meaning
    assert 'no data' not in Session().silent(590, 600).card().meaning  # the end of an evening


def test_a_pause_of_everything_is_not_the_radio_of_one_tracker():
    session = Session(devices=(FOOT, KNEE))
    for t in (100, 200, 300):
        session.silent(t, t + 1.3, (FOOT, KNEE))
    card = session.card()
    assert 'All devices' in card.headline and FOOT not in says(card) and KNEE not in says(card)
    three = Session(devices=(FOOT, KNEE, 'LHR-ABCDEF03'))
    for t in (100, 200):
        three.silent(t, t + 1.3, (FOOT, KNEE))  # one dongle with two trackers
    card = three.card()
    assert card.rating == v.CHECK and card.device in (FOOT, KNEE)


@pytest.mark.parametrize('exchange', [None, 4.])
@pytest.mark.parametrize('link', ['stock receiver', 'doorman'])
@pytest.mark.parametrize('apart', [0, .4])
def test_everything_stopping_again_and_again_is_not_good(apart, link, exchange):
    devices = FOOT, KNEE, 'LHR-ABCDEF03'
    session = Session(link=link, devices=devices)
    for t in range(20, 590, 20):
        for i, device in enumerate(devices):
            session.silent(t + i * apart, t + i * apart + 3, (device,))
    card = session.card(exchange=exchange)
    assert card.rating == v.CHECK and '29 times' in card.headline and 'same time' in card.headline
    assert 'PC' in card.meaning and 'receiver' in card.meaning and '3 seconds' in card.meaning
    assert not any(device in says(card) for device in devices) and 'No change' not in says(card)
    # Nobody wore them then.
    assert session.card(off={device: [(0, 600)] for device in devices[:2]}).rating == v.CHECK
    away = session.card(off={device: [(10, 595)] for device in devices})
    assert 'same time' not in says(away)


def test_everything_stopping_once_is_named():
    for exchange in (None, 4.):
        card = Session().silent(458, 459.3, (FOOT, KNEE)).card(exchange=exchange)
        assert card.rating == v.GOOD and card.attempt == 'No change needed.'
        assert '1.3 seconds at 7:38' in card.meaning and 'PC' in card.meaning and 'came from' not in card.meaning
    # Beside a dropout of one tracker, both are named.
    card = Session().silent(100, 101.2).silent(458, 459.3, (FOOT, KNEE)).card()
    assert card.rating == v.GOOD and '1.2 seconds at 1:40' in card.meaning and '1.3 seconds at 7:38' in card.meaning
    # A real recording: a short one and a long one, two seconds apart. A long one can be somebody switching them all off.
    card = Session().silent(100, 101.6, (FOOT, KNEE)).silent(104, 146, (FOOT, KNEE)).card()
    assert card.rating == v.GOOD and '43.6 seconds' in card.meaning and 'switched off' in card.meaning
    assert 'No change' not in card.attempt and 'PC' in card.attempt


def test_the_recordings_list_shows_the_same_rating(tmp_path):
    pytest.importorskip('imgui_bundle')
    from test_verify_changes import DEVICES, routine
    from walkthrough.app.sessions import Sessions

    library = Sessions(tmp_path)
    # A report from before this check cannot say Good. It keeps its yellow until somebody opens the recording again.
    for row, rating in [(dict(silences=[]), v.GOOD), (dict(silences=[[100., 1.3], [200., 1.2]]), v.CHECK), ({}, v.CHECK)]:
        reports = routine('one', 1)
        reports[1]['devices'][DEVICES[0]].update(missing_pct=.1, radio_exchange=dict(mean_loss_pct=2., windows=[]))
        reports[4]['replay']['radio_link'] = [dict(row, device=DEVICES[0])]
        library._remember('report', reports)
        assert library.badges['report'][1] == rating


def test_an_older_report_keeps_its_answer():
    session = Session().silent(100, 101.3).silent(200, 201.3)
    session.card()
    for row in session.rows:
        row.pop('silences', None)
    for silences in (None, 3, [3], [[1]], [[None, 2.]], [[5., 'x']], [[5., float('nan')]]):
        rows = [dict(row, silences=silences) for row in session.rows]
        assert v._named_wireless(dict(devices={FOOT: dict(missing_pct=0.), KNEE: dict(missing_pct=0.)}), {},
                                 dict(radio_link=rows)).rating == v.GOOD


def test_one_bad_stretch_cannot_hide_in_the_average():
    for minutes, start, length, share in [(30, 300, 60, .4), (60, 300, 120, .48), (60, 1000, 30, .8), (60, 300, 120, .3)]:
        for exchange in (None, 4.):
            card = Session(minutes * 60).weak(start, start + length, share).card(exchange=exchange)
            assert card.rating == v.CHECK and card.device == FOOT, (minutes, length, share)
            assert f'{round(RATE * share) * 4}%' in card.headline and 'closer' in card.attempt
            assert v.recording_time(start)[:-1] in card.meaning
    # Real recordings had up to 14.2% in their worst half minute.
    assert Session(1800).weak(300, 360, .16).card().rating == v.GOOD
    assert Session(1800).weak(300, 360, .4).card(off={FOOT: [(290, 370)]}).rating == v.GOOD


def test_a_good_card_shows_what_to_try_when_there_is_something_to_try(monkeypatch):
    pytest.importorskip('imgui_bundle')
    from types import SimpleNamespace
    from walkthrough.app import finding

    monkeypatch.setattr(finding, '_expand', lambda *args: None)
    for session, shown in [(Session().silent(100, 125), True), (Session().silent(100, 101.3), False), (Session(), False)]:
        card = session.card()
        data = SimpleNamespace(cards=dict(Wireless=card), wireless_names=[FOOT, KNEE], default_wireless=0,
                               radio=dict(devices={FOOT: {}, KNEE: {}}), replay=dict(radio_link=session.rows))
        found = finding._wireless(SimpleNamespace(data=data))
        assert card.rating == v.GOOD and (card.attempt in found.lines) == shown
