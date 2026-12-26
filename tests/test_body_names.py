"""Body parts that a recording shows by itself. Invented people and invented device IDs only."""
import json
import math

import numpy as np
import pytest

from walkthrough import anonymize, body_names, body_roles, catalog, compare, verdicts as v
from walkthrough.live import feed

from test_verdicts import replay

HEAD, CHEST, WAIST, LEFT_ELBOW, RIGHT_ELBOW, LEFT_KNEE, RIGHT_KNEE, LEFT_FOOT, RIGHT_FOOT, LEFT_HAND, RIGHT_HAND = (
    f'LHR-ABCDEF{i:02X}' for i in range(1, 12))
PLACES = {HEAD: (0, 1.74, -.13), CHEST: (0, 1.36, 0), WAIST: (0, 1., 0),
          LEFT_ELBOW: (-.28, 1.2, 0), RIGHT_ELBOW: (.28, 1.2, 0),
          LEFT_KNEE: (-.15, .48, -.02), RIGHT_KNEE: (.15, .48, -.02),
          LEFT_FOOT: (-.15, .08, 0), RIGHT_FOOT: (.15, .08, 0),
          LEFT_HAND: (-.4, 1., -.35), RIGHT_HAND: (.4, 1., -.35)}
TRUTH = {HEAD: 'head', CHEST: 'chest', WAIST: 'waist', LEFT_ELBOW: 'left elbow', RIGHT_ELBOW: 'right elbow',
         LEFT_KNEE: 'left knee', RIGHT_KNEE: 'right knee', LEFT_FOOT: 'left foot', RIGHT_FOOT: 'right foot',
         LEFT_HAND: 'left hand', RIGHT_HAND: 'right hand'}


def session(seconds=90, places=PLACES, swap=(), swap_at=None, headset=False, extra=()):
    """Somebody who sways over standing feet, turns slowly and moves the hands. An elbow follows the hand of its side.

    swap: two devices change places at swap_at seconds.
    """
    names = [*places, *(name for name, _, _ in extra)]
    t = np.arange(round(seconds * 10)) * .1
    pos = np.zeros((len(t), len(names), 3), np.float32)
    turn = .3 * np.sin(t / 7) + t / 40
    for i, name in enumerate(places):
        x, y, z = places[name]
        sway = .15 * np.sin(1.2 * t) * (0 if 'foot' in TRUTH[name] else .5 if 'knee' in TRUTH[name] else 1)
        if 'hand' in TRUTH[name] or 'elbow' in TRUTH[name]:
            size, side = (.3, .3) if 'hand' in TRUTH[name] else (0, .06), 'left' in TRUTH[name]
            y, z = y + size[0] * np.sin(.9 * t + side), z + size[1] * np.sin(.53 * t + side)
        pos[:, i] = np.stack((np.cos(turn)*x + np.sin(turn)*z + sway, np.full(len(t), y) + 0*t,
                              np.cos(turn)*z - np.sin(turn)*x), axis=1)
    metadata = [dict({'class': 'hmd' if headset and name == HEAD else 'controller' if 'hand' in TRUTH[name] else 'generic_tracker'},
                     model='Synthetic', hardware_role=TRUTH[name].replace(' ', '_') if 'hand' in TRUTH[name] else '',
                     imu_forward=[0., 0., -1.]) for name in places]
    for j, (_, meta, place) in enumerate(extra, len(places)):
        pos[:, j] = place(t) if callable(place) else place
        metadata.append(dict(dict(model='Synthetic', hardware_role='', imu_forward=[0., 0., -1.]), **meta))
    if swap:
        a, b = map(names.index, swap)
        later = t >= swap_at
        pos[later, a], pos[later, b] = pos[later, b], pos[later, a].copy()
    quat = np.zeros((len(t), len(names), 4), np.float32)
    quat[..., 0], quat[..., 2] = np.cos(turn/2)[:, None], np.sin(turn/2)[:, None]
    info = dict(devices=names, metadata=metadata, bin_s=.1)
    return info, dict(pos=pos, quat=quat, kind=np.ones(pos.shape[:2], np.uint8), base_pos=np.empty((0, 3)))


def parts(facts):
    return {device: fact['part'] for device, fact in facts.items()}


def body(**rows):
    return dict(devices={device.replace('_', '-'): row for device, row in rows.items()})


def known(part='left foot', source='movement', looks=3, **row):
    return dict(guess=part, recognized={'part': part, 'from': source, 'looks': looks}, **row)


def test_a_first_recording_names_every_tracker_without_a_click():
    facts = body_names.recognize(*session())
    assert parts(facts) == TRUTH
    assert {facts[d]['from'] for d in (LEFT_HAND, RIGHT_HAND)} == {'controller'}
    assert {facts[d]['from'] for d in TRUTH if d not in (LEFT_HAND, RIGHT_HAND)} == {'movement'}
    assert all(facts[d]['looks'] >= 2 for d in (HEAD, LEFT_FOOT, RIGHT_KNEE))


def test_this_pcs_steamvr_list_is_never_read(monkeypatch):
    """A recording from another PC must not get this PC's tracker list, and here the list was often wrong."""
    def refuse(*args, **kwargs):
        raise AssertionError('read a setting of this PC')

    for name in ('roles', 'steam_settings', '_local_appdata'):
        monkeypatch.setattr(feed, name, refuse)
    assert parts(body_names.recognize(*session()))[LEFT_FOOT] == 'left foot'


def test_trackers_that_changed_places_stay_a_guess():
    facts = parts(body_names.recognize(*session(180, swap=(LEFT_FOOT, RIGHT_FOOT), swap_at=90)))
    assert not {LEFT_FOOT, RIGHT_FOOT} & facts.keys()
    assert facts[WAIST] == 'waist' and facts[LEFT_ELBOW] == 'left elbow'
    facts = parts(body_names.recognize(*session(180, swap=(LEFT_KNEE, LEFT_ELBOW), swap_at=90)))
    assert not {LEFT_KNEE, LEFT_ELBOW} & facts.keys()


def look(ended, sure, doubted=()):
    return body_names.Look(ended, 'H', ('A', 'B'), '', 1.6, set(sure), set(doubted))


def test_one_look_is_not_enough():
    assert set(parts(body_names.recognize(*session(12)))) <= {LEFT_HAND, RIGHT_HAND}
    left, right, also = ('A', 'left foot'), ('B', 'right foot'), ('C', 'right foot')
    looks = [look(20, {left, right}), look(60, {right})]
    assert body_names.agreed(looks) == {'B': ('right foot', 2)}
    assert body_names.agreed([look(20, {right}), look(39, {right})]) == {}  # one odd pose
    # A second device that ever got the part, or a second part for the device, ends the claim for all of them.
    assert body_names.agreed([*looks, look(90, {also})]) == {}
    assert body_names.agreed([*looks, look(90, {('B', 'left foot')})]) == {}
    # A look that does not fit a body proves nothing, but too many of them leave the device open.
    assert body_names.agreed([*looks, look(90, (), {('B', 'left knee')})]) == {}
    assert body_names.agreed([*looks, look(70, {right}), look(90, (), {('B', 'left knee')})]) == {'B': ('right foot', 3)}
    assert body_names.agreed([*looks, look(90, (), {right})]) == {'B': ('right foot', 2)}  # the same part again


def test_parts_of_the_upper_body_must_be_where_a_body_has_them():
    where = {part: device for device, part in TRUTH.items() if 'hand' not in part}

    def fits(**heights):
        """The parts that fit with these trackers at other heights."""
        seen = {device: list(PLACES[device]) for device in where.values()}
        for device, height in heights.items():
            seen[globals()[device]][1] = height
        return body_names.fitting(where, [seen] * 5)[0]

    assert fits() == set(where)
    assert set(where) - fits(LEFT_ELBOW=.97) == {'left elbow', 'right elbow'}  # one of them lower than the waist
    assert set(where) - fits(CHEST=1.12) == {'chest'}  # 7% of the height above the waist
    # Nobody has a headset or a waist tracker on, so the highest tracker could be the one on the chest.
    legs = {name: PLACES[name] for name in (LEFT_KNEE, RIGHT_KNEE, LEFT_FOOT, RIGHT_FOOT, LEFT_HAND, RIGHT_HAND)}
    info, arrays = session(places=dict(legs, **{CHEST: (0, 1.4, -.13)}))
    looks = body_names.looks(body_names.packets(info, arrays, body_names.tracked(info, arrays)), .1)
    claims = {claim for look in looks for claim in look.sure}
    assert (LEFT_FOOT, 'left foot') in claims and (CHEST, 'head') not in claims
    assert (CHEST, 'head') in {claim for look in looks for claim in look.doubted}


def test_knees_are_not_feet_when_the_foot_trackers_are_missing():
    """A tall player without foot trackers. The recognizer takes the two lowest trackers, on the knees, for feet."""
    tall = dict(PLACES, **{WAIST: (0, 1.04, 0), LEFT_KNEE: (-.15, .4, -.02), RIGHT_KNEE: (.15, .4, -.02)})
    tall = {name: tuple(1.12 * v for v in place) for name, place in tall.items() if name not in (LEFT_FOOT, RIGHT_FOOT)}
    for headset in (False, True):
        info, arrays = session(places=tall, headset=headset)
        tracks = body_names.tracked(info, arrays)
        looks = body_names.looks(body_names.packets(info, arrays, tracks), .1)
        assert (LEFT_KNEE, 'left foot') in {claim for look in looks for claim in look.sure}
        assert set(parts(body_names.recognize(info, arrays)).values()) <= {'left hand', 'right hand', 'head'}
        assert (HEAD in body_names.recognize(info, arrays)) is headset


def test_each_foot_must_stand_still_on_its_own():
    """With one foot tracker missing, the recognizer can take a knee for that foot. The other foot proves nothing."""
    info, arrays = session()
    tracks = body_names.tracked(info, arrays)

    def planted(*feet, seconds=90):
        tall = PLACES[HEAD][1] - min(PLACES.get(foot, (0, .08))[1] for foot in feet)
        found = body_names.Look(20, HEAD, feet, WAIST, tall, set(), set())
        return body_names.planted(found, {device: track[:seconds * 10] for device, track in tracks.items()}, .1)

    assert planted(LEFT_FOOT, RIGHT_FOOT)
    assert not planted(LEFT_FOOT, RIGHT_KNEE) and not planted(LEFT_KNEE, RIGHT_FOOT) and not planted(LEFT_KNEE, RIGHT_KNEE)
    assert not planted(LEFT_FOOT, 'LHR-11223344') and not planted(LEFT_FOOT, RIGHT_FOOT, seconds=4)
    # Somebody who moves only the upper body keeps the knees still too. Seen from a knee the waist is too low.
    for knee in (LEFT_KNEE, RIGHT_KNEE):
        tracks[knee][:] = tracks[knee][0]
    assert not planted(LEFT_KNEE, RIGHT_KNEE)
    for foot in (LEFT_FOOT, RIGHT_FOOT):
        tracks[foot][:] = tracks[foot][0]
    assert planted(LEFT_FOOT, RIGHT_FOOT)


def test_a_foot_stands_still_often_and_for_long_enough():
    info, arrays = session(200)
    tracks = body_names.tracked(info, arrays)

    def planted(still, seconds=200):
        """With a right foot that walks at .3 m/s and stands for this share of every ten seconds."""
        n = round(seconds * 10)
        walks = np.arange(n) % 100 >= 100 * still
        way = np.cumsum(.03 * walks * np.where(np.arange(n) // 100 % 2, 1, -1))
        foot = np.array(PLACES[RIGHT_FOOT]) + way[:, None] * [1, 0, 0]
        changed = dict({device: track[:n] for device, track in tracks.items()}, **{RIGHT_FOOT: foot})
        return body_names.planted(body_names.Look(20, HEAD, (LEFT_FOOT, RIGHT_FOOT), WAIST, 1.66, set(), set()), changed, .1)

    assert planted(.35) and not planted(.16)  # a knee stands still for up to 17% of the time
    assert not planted(.35, seconds=15)  # about ten seconds in which the body moves
    assert planted(.35, seconds=40)


def test_an_arm_keeps_its_distance_to_the_hand():
    t = np.arange(900) * .1

    def arm(part, follows=.5, reach=.3, away=0.):
        """A device that follows this share of what the hand does. The hand moves this far, the head stays."""
        hand = np.stack((.6 + reach * np.sin(t), 0*t, 0*t), axis=1)
        tracks = dict(head=0 * hand, hand=hand, device=follows * hand - [away, 0, 0])
        return body_names.on_an_arm('device', part, 'head', dict(left=['hand'], right=['hand']), tracks, .1)

    assert arm('waist', .9) and arm('chest', .9) and not arm('waist', 0) and not arm('chest', 0)
    assert arm('chest') and not arm('waist')  # the distance to the hand changes half as much as the hand moves
    assert arm('waist', 0, reach=.1)  # a hand that hardly moves shows nothing
    assert arm('waist', 0, away=1.5)  # on the desk, not on the body


def test_an_elbow_held_at_the_belly_is_not_the_chest():
    belly = {name: place for name, place in PLACES.items() if name not in (CHEST, RIGHT_ELBOW)}
    belly[LEFT_ELBOW] = (-.05, 1.36, 0)
    info, arrays = session(places=belly, headset=True)
    lift = 1.2 * np.sin(.09 * np.arange(len(arrays['pos'])))
    elbow, hand = (arrays['pos'][:, info['devices'].index(name)] for name in (LEFT_ELBOW, LEFT_HAND))
    hand[:] = elbow + .32 * np.stack((-np.cos(lift), np.sin(lift), 0 * lift), axis=1)  # a forearm keeps its length
    looks = body_names.looks(body_names.packets(info, arrays, body_names.tracked(info, arrays)), .1)
    assert (LEFT_ELBOW, 'chest') in {claim for look in looks for claim in look.sure}
    facts = parts(body_names.recognize(info, arrays))
    assert LEFT_ELBOW not in facts and facts[WAIST] == 'waist' and facts[LEFT_FOOT] == 'left foot'
    belly[CHEST] = belly.pop(LEFT_ELBOW)  # a chest tracker in the same place, while both hands move on their own
    assert parts(body_names.recognize(*session(places=belly, headset=True))) == {device: TRUTH[device] for device in belly}


def test_without_elbows_or_hands_the_waist_stays_a_guess():
    places = {name: PLACES[name] for name in (HEAD, WAIST, LEFT_FOOT, RIGHT_FOOT, LEFT_HAND, RIGHT_HAND)}
    info, arrays = session(places=places, headset=True)
    assert parts(body_names.recognize(info, arrays)) == {device: TRUTH[device] for device in places}
    del places[LEFT_HAND]
    assert parts(body_names.recognize(*session(places=places, headset=True))) == {HEAD: 'head', RIGHT_HAND: 'right hand'}
    for name in (LEFT_HAND, RIGHT_HAND):  # both controllers on the desk
        arrays['pos'][:, info['devices'].index(name)] = 2, .8, 1
    assert not {WAIST, LEFT_FOOT, RIGHT_FOOT} & parts(body_names.recognize(info, arrays)).keys()


def test_a_waist_tracker_is_not_the_missing_elbow():
    places = {name: place for name, place in PLACES.items() if name != LEFT_ELBOW}
    places[WAIST] = (-.2, 1., .1)  # on a belt clip at the left hip
    facts = parts(body_names.recognize(*session(places=places, headset=True)))
    assert facts.get(WAIST, 'waist') == 'waist' and facts[LEFT_FOOT] == 'left foot'
    places = {name: place for name, place in PLACES.items() if name != RIGHT_ELBOW}
    places[CHEST] = (.1, 1.36, -.1)
    facts = parts(body_names.recognize(*session(places=places, headset=True)))
    assert facts.get(CHEST, 'chest') == 'chest' and facts[WAIST] == 'waist'


def test_without_hands_or_a_headset_no_side_is_named():
    places = {name: place for name, place in PLACES.items() if name not in (LEFT_HAND, RIGHT_HAND)}
    facts = parts(body_names.recognize(*session(places=places)))
    assert not [part for part in facts.values() if part.startswith(('left', 'right'))]


def test_a_headset_names_the_sides_and_itself():
    places = {name: place for name, place in PLACES.items() if name not in (LEFT_HAND, RIGHT_HAND)}
    facts = body_names.recognize(*session(places=places, headset=True))
    assert facts[HEAD] == {'part': 'head', 'from': 'headset', 'looks': 0}
    assert parts(facts)[LEFT_FOOT] == 'left foot' and parts(facts)[RIGHT_KNEE] == 'right knee'


def test_a_headset_that_contradicts_the_hands_names_no_side():
    info, arrays = session(headset=True)
    info['metadata'][info['devices'].index(HEAD)]['imu_forward'] = [0., 0., 1.]
    assert parts(body_names.recognize(info, arrays)) == {HEAD: 'head', LEFT_HAND: 'left hand', RIGHT_HAND: 'right hand'}


def test_a_headset_on_a_stand_is_left_out():
    stand = 'LHR-11223344'
    info, arrays = session(extra=[(stand, {'class': 'hmd'}, (1.4, 1.6, 1.1))])
    facts = parts(body_names.recognize(info, arrays, [stand]))
    assert stand not in facts and facts[HEAD] == 'head' and facts[LEFT_FOOT] == 'left foot'


def nudged(t):
    """On a stand all the time. Somebody pushes the table once."""
    return np.stack((1.4 + .5 * (t > t[-1] / 2), 1.6 + 0*t, 1.1 + 0*t), axis=1)


def slipped(t):
    """On a stand all the time. For a tenth of the time the tracking puts it 30 cm away."""
    return np.stack((1.4 + .3 * (abs(t - .52 * t[-1]) < .05 * t[-1]), 1.6 + 0*t, 1.1 + 0*t), axis=1)


@pytest.mark.parametrize('place', [nudged, slipped])
def test_a_headset_on_a_stand_that_moved_once_is_not_on_a_head(place):
    """No longer still for the whole recording, and the only headset in it. The player wears a tracker on the head."""
    stand = 'LHR-11223344'
    info, arrays = session(300, extra=[(stand, {'class': 'hmd'}, place)])
    spread = np.linalg.norm(arrays['pos'][:, -1] - np.median(arrays['pos'][:, -1], axis=0), axis=1)
    assert np.quantile(spread, .95) > .055  # more than body_roles.fixed() allows
    facts = body_names.recognize(info, arrays)
    assert stand not in facts and parts(facts) == TRUTH and facts[HEAD]['from'] == 'movement'


def test_a_headset_must_move_for_a_good_part_of_the_time():
    def headset(moving, seconds=300):
        """Worn for this share of the time, then on the desk."""
        info, arrays = session(seconds, places={LEFT_HAND: PLACES[LEFT_HAND]}, extra=[('LHR-11223344', {'class': 'hmd'}, lambda t: np.stack(
            (.1 * np.sin(t) * (t < moving * t[-1]), 1.6 + 0*t, 0*t), axis=1))])
        return body_names.recognize(info, arrays).get('LHR-11223344', {}).get('part')

    assert headset(1) == headset(.7) == 'head' and headset(.25) is headset(.05) is None
    assert headset(1, seconds=25) is None  # too short to tell a worn headset from one that somebody carries


def test_spare_trackers_on_the_floor_are_not_feet():
    """They stand still like a foot, and the player steps between them. The foot trackers are missing."""
    left, right = 'LHR-11223344', 'LHR-ABCDEF88'
    legless = {name: place for name, place in PLACES.items() if name not in (LEFT_FOOT, RIGHT_FOOT)}
    spares = [(left, {'class': 'generic_tracker'}, PLACES[LEFT_FOOT]), (right, {'class': 'generic_tracker'}, PLACES[RIGHT_FOOT])]
    info, arrays = session(50, places=legless, extra=spares)
    tracks = body_names.tracked(info, arrays)
    looks = body_names.checked(body_names.looks(body_names.packets(info, arrays, tracks), .1), tracks,
                               dict(left=[LEFT_HAND], right=[RIGHT_HAND]), .1)
    assert body_names.agreed(looks)[left][0] == 'left foot'  # every other rule holds for them
    assert set(parts(body_names.recognize(info, arrays, [left, right])).values()) == {'left hand', 'right hand'}
    # Pushed aside once, they no longer count as still for the whole recording.
    arrays['pos'][430:, -2:, 0] += .2
    assert set(parts(body_names.recognize(info, arrays)).values()) == {'left hand', 'right hand'}


def test_one_spare_on_the_floor_does_not_turn_the_real_foot_around():
    """The right foot has no tracker. The spare lies to the left of the left foot, so that one would become the right foot."""
    spare = 'LHR-11223344'
    places = {name: place for name, place in PLACES.items() if name != RIGHT_FOOT}
    info, arrays = session(50, places=places, extra=[(spare, {'class': 'generic_tracker'}, (-.45, .08, 0))])
    tracks = body_names.tracked(info, arrays)
    looks = body_names.looks(body_names.packets(info, arrays, tracks), .1)
    assert (LEFT_FOOT, 'right foot') in {claim for look in looks for claim in look.sure}
    assert LEFT_FOOT not in body_names.recognize(info, arrays)


def test_a_standing_foot_is_not_a_spare():
    """It stands for half a minute and more, but the body above it is never as still as a floor."""
    info, arrays = session(300)
    foot, floor = arrays['pos'][:, info['devices'].index(LEFT_FOOT)].astype(float), np.random.default_rng(1).normal(0, .0003, (3000, 3))
    t = np.arange(3000) * .1
    assert body_names.put_down('generic_tracker', foot[0] + floor, .1) and not body_names.put_down('generic_tracker', foot, .1)
    jumps = foot[0] + floor
    jumps[::100] += .05  # one wrong position every ten seconds
    assert body_names.put_down('generic_tracker', jumps, .1)
    sways = foot[0] + floor + .004 * np.sin(1.2 * t)[:, None]
    assert not body_names.put_down('generic_tracker', sways, .1)
    steps = np.where((t % 100 < 45)[:, None], foot[0] + floor, sways)  # like a floor for 45% of the time
    assert not body_names.put_down('generic_tracker', steps, .1)
    assert not body_names.put_down('generic_tracker', np.full((3000, 3), np.nan), .1)


def test_two_controllers_of_one_side_leave_that_hand_open():
    spare = 'LHR-11223344'
    info, arrays = session(extra=[(spare, {'class': 'controller', 'hardware_role': 'left_hand'},
                                   lambda t: np.stack((1 + np.sin(t), 1 + 0*t, 0*t), axis=1))])
    facts = parts(body_names.recognize(info, arrays))
    assert LEFT_HAND not in facts and spare not in facts and facts[RIGHT_HAND] == 'right hand'


def test_a_confirmation_always_wins():
    facts = {'A': {'part': 'left foot', 'from': 'movement', 'looks': 4},
             'B': {'part': 'right foot', 'from': 'movement', 'looks': 4},
             'C': {'part': 'left hand', 'from': 'controller', 'looks': 0}}
    rows = {'A': dict(guess='right knee', confirmed_role='left foot'), 'B': dict(guess='right knee'), 'C': dict(guess='left hand')}
    body_names.store(rows, facts)
    assert 'recognized' not in rows['A'] and body_names.part(rows['B']) == 'right foot' == rows['B']['guess']
    # Correcting one tracker shows that the movement misled the recognizer. The other names are guesses then too.
    rows = {'A': dict(guess='right knee', confirmed_role='right foot'), 'B': dict(guess='left knee'), 'C': dict(guess='left hand')}
    body_names.store(rows, facts)
    assert [body_names.part(rows[d]) for d in 'ABC'] == ['', '', 'left hand'] and rows['B']['guess'] == 'left knee'


def test_a_correction_makes_the_other_movement_names_guesses():
    def after(*confirmed, **facts):
        """The parts that stay facts. confirmed: (device, part) from the player."""
        facts = facts or dict(A='left foot', B='right foot')
        rows = {device: dict(guess='left knee') for device in 'ABCX'}
        for device, name in confirmed:
            rows[device]['confirmed_role'] = name
        body_names.store(rows, dict({device: {'part': name, 'from': 'movement', 'looks': 4} for device, name in facts.items()},
                                    C={'part': 'left hand', 'from': 'controller', 'looks': 0}))
        assert not [device for device, _ in confirmed if 'recognized' in rows[device]]
        return {device: name for device, row in rows.items() if (name := body_names.part(row))}

    hand = {'C': 'left hand'}
    assert after() == dict(hand, A='left foot', B='right foot')
    assert after(('A', 'waist')) == hand  # nobody else has the waist, and still the recognizer was wrong
    assert after(('X', 'left foot')) == hand  # so A is not the left foot
    assert after(('X', 'waist')) == dict(hand, A='left foot', B='right foot')
    # "Foot" without a side agrees with the left foot, but there are only two feet.
    assert after(('A', 'foot')) == dict(hand, B='right foot')
    assert after(('X', 'foot'), A='left foot') == dict(hand, A='left foot')
    assert after(('X', 'foot')) == hand
    # The controller itself said "left hand". The player knows better, and the sides came from there.
    assert after(('C', 'right hand')) == {}
    assert after(('X', 'left hand')) == {'A': 'left foot', 'B': 'right foot'}


def test_a_guess_never_repeats_a_known_part():
    facts = {'A': {'part': 'left foot', 'from': 'movement', 'looks': 4}}
    rows = {'A': dict(guess='left knee'), 'B': dict(guess='left foot', alternatives=[['left knee', .2]]),
            'C': dict(guess='left foot', alternatives=[['left foot', .1]])}
    body_names.store(rows, facts)
    assert [rows[d]['guess'] for d in 'ABC'] == ['left foot', 'left knee', 'unknown']


def test_the_headline_names_the_part_and_says_where_from():
    found = v.tracking(replay(('A', .11)), dict(devices={'A': known()}))
    assert found.headline == 'Your left foot lost tracking for 110 milliseconds.'
    assert found.placement == 'Your left foot' and found.device == 'A'
    assert found.source == ('Walkthrough knows the body part from how you stood and moved in this recording. '
                            'Not right? Correct it in the app, under Trackers.')
    several = v.tracking(replay(('A', 1.5), ('B', .2)), dict(devices={'A': known(), 'B': dict(guess='waist')}))
    assert several.headline == 'Your left foot lost tracking for 1.5 seconds. 2 interruptions on 2 devices.'
    assert several.meaning.startswith('Affected devices include your left foot, B. ')
    alone = v.tracking(replay(('A', 1.5), ('A', .2)), dict(devices={'A': known(), 'B': known('waist')}))
    assert alone.headline == 'Your left foot lost tracking for 1.5 seconds. 2 interruptions in all.'
    guessed = v.tracking(replay(('A', 1.5), ('B', .2)), dict(devices={'A': dict(guess='left foot'), 'B': known('waist')}))
    assert guessed.headline == '2 tracking interruptions in replay.' and not guessed.source
    assert guessed.placement == 'Possibly your left foot'
    assert guessed.meaning.startswith('Affected devices include A, your waist. ')


def test_a_headset_is_called_a_headset():
    """The page must not call one device "your head" and "your headset"."""
    row = known('head', 'headset', 0, hardware_class='hmd')
    lost = v.tracking(replay(('A', 1.5)), dict(devices={'A': row}))
    assert lost.headline == 'Your headset lost tracking for 1.5 seconds.' and lost.placement == 'Your headset'
    assert lost.source.startswith('This is the only headset that kept moving in this recording. ')
    confirmed = dict(devices={'A': dict(guess='head', confirmed_role='head', hardware_class='hmd')})
    assert v.tracking(replay(('A', 1.5)), confirmed).headline == 'Your headset lost tracking for 1.5 seconds.'
    tracker = v.tracking(replay(('A', 1.5)), dict(devices={'A': known('head', hardware_class='generic_tracker')}))
    assert tracker.headline == 'Your head lost tracking for 1.5 seconds.' and tracker.placement == 'Your head'


def gone(device, *losses):
    """A replay in which one device disconnects for good at 50 seconds."""
    section = replay(*losses)
    section['timeline'] += [dict(device=device, t=t, kind=kind) for t, kind in ((40., 'tracking'), (50., 'disconnected'))]
    return section


def test_a_disconnected_tracker_keeps_its_id():
    body, activity = dict(devices={'A': known(), 'B': known('waist')}), dict(duration_s=300.)
    result = v.tracking(gone('A'), body, activity)
    assert result.headline == 'Your left foot tracker disconnected at 0:51 and did not come back.'
    assert result.device == 'A' and result.placement == 'Your left foot' and result.source == body_names.source(body, 'A')
    assert v.identity(result) == f'This is A. {result.source}'
    confirmed = v.tracking(gone('A'), dict(devices={'A': dict(guess='waist', confirmed_role='left foot')}), activity)
    assert v.identity(confirmed) == 'This is A.' and confirmed.placement == 'Confirmed left foot'
    guessed = v.tracking(gone('A'), dict(devices={'A': dict(guess='left foot')}), activity)
    assert guessed.headline == 'A disconnected at 0:51 and did not come back.' and not v.identity(guessed)
    assert guessed.placement == 'Possibly your left foot'
    # Next to an interruption of another tracker, the warning is the only place that can say which one it was.
    other = v.tracking(gone('A', ('B', 10.)), body, dict(duration_s=60.))
    assert other.headline.startswith('Your waist lost tracking') and 'Your left foot tracker (A) disconnected' in other.warning
    # The same when the live log leads and the answer of the replay is only a note.
    assert v._own(result) == f'In this recording: {result.headline} This is A.'
    assert not v.identity(v.tracking(replay(('B', 1.5), ('A', .2)), dict(devices={'A': dict(guess='waist')})))


def test_radio_text_calls_a_device_by_one_name():
    section = replay(('A', 1.5), ('A', .2), ('A', .2), ('B', .2))
    row = dict(device='A', events=10, events_after_gap=10, before_pct=60., rest_pct=5., missing_pct=20.)
    section['radio_link'] = [row, dict(row, device='B', events=4, events_after_gap=1)]
    result = v.tracking(section, dict(devices={'A': known(), 'B': known('waist')}))
    assert result.meaning.startswith('Affected devices include your left foot, your waist. ')
    assert result.meaning.endswith(' Your waist left tracking 4 times, 1 of them right after missing radio data.')
    unknown = v.tracking(section, dict(devices={'A': known(), 'B': dict(guess='waist')}))
    assert unknown.meaning.endswith(' B left tracking 4 times, 1 of them right after missing radio data.')


def test_reports_without_names_and_edited_ones_stay_guesses():
    row = dict(guess='left foot')
    for bad in (None, 'left foot', {}, {'part': 'left foot'}, {'part': 'tail', 'from': 'movement', 'looks': 3},
                {'part': 'left foot', 'from': 'somebody', 'looks': 3}, {'part': 'left foot', 'from': 'movement', 'looks': True},
                {'part': 'right foot', 'from': 'movement', 'looks': 3}):
        assert body_names.part(dict(row, recognized=bad)) == ''
        found = v.tracking(replay(('A', .11)), dict(devices={'A': dict(row, recognized=bad)}))
        assert found.headline == 'A lost tracking for 110 milliseconds.' and found.placement == 'Possibly your left foot'


def test_a_shared_copy_keeps_the_part_and_no_device_id():
    data = dict(devices={LEFT_FOOT: known(), WAIST: dict(known('waist'), recognized={'part': LEFT_FOOT, 'from': 'movement', 'looks': 2})})
    shared = anonymize.apply(None, {}, data=data)
    assert 'LHR-' not in json.dumps(shared)
    rows = list(shared['devices'].values())
    assert body_names.part(rows[0]) == 'left foot' and rows[1]['recognized'] is None
    shared['anonymized'] = True
    name = next(iter(shared['devices']))
    assert name.startswith('Tracker ')
    found = v.tracking(replay((name, .11)), shared)
    assert found.headline == 'Your left foot lost tracking for 110 milliseconds.'
    assert found.source == 'Walkthrough knows the body part from how you stood and moved in this recording.'


def test_comparisons_and_the_library_still_ask_for_a_confirmation(tmp_path):
    from walkthrough.app.sessions import Sessions, placements_changed

    row = known(evidence={})
    panel = Sessions(tmp_path)
    reports = dict(devices={'A': row}), dict(devices={}), {}, {}, dict(replay=None)
    panel._remember('here', reports)
    assert panel.confirmed['here'] == set()
    panel.devices['here'] = {'A': compare.role(row)}
    assert panel._placement('here', 'A') == 'Left foot (recognized)'
    panel._remember('here', (dict(devices={'A': dict(guess='left foot')}), *reports[1:]))
    assert panel._placement('here', 'A') == 'Possibly your left foot'
    stored = dict(devices={'A': row}, inputs=dict(recording=dict(sha256='a' * 64)))
    entries = {'a' * 64: dict(confirmed_roles={'A': 'left foot'})}
    assert placements_changed(stored, entries)  # even the same part counts only after the click
    catalog.apply_roles(stored, entries)
    assert body_names.part(row) == '' and v._role(row) == ('left foot', True)


def test_the_report_stores_the_names(tmp_path):
    info, arrays = session()
    info.update(recording='invented', documented_floor_y_m=0., stations=[], channels=[])
    arrays['motion'] = np.ones((*arrays['pos'].shape[:2], 3), np.float32) * [100, 1, 40000]
    cache = tmp_path / 'cache.npz'
    np.savez_compressed(cache, info=json.dumps(info), **arrays)
    body_roles.run(cache, tmp_path / 'out')
    rows = json.loads((tmp_path / 'out' / 'body_roles.json').read_bytes())['devices']
    assert {device: body_names.part(row) for device, row in rows.items()} == TRUTH
    page = (tmp_path / 'out' / 'body_roles.html').read_text(encoding='utf-8')
    assert 'Left foot, from your movement' in page and 'Left hand, from the controller' in page
    assert 'was recognized' not in page and 'Possibly' not in page  # nothing to tell apart from a guess
    data = dict(devices=dict(rows, B=dict(guess='waist')))
    assert body_names.legend(data) == body_names.LEGEND + ' You can still correct it.'
    assert body_names.legend(dict(data, anonymized=True)) == body_names.LEGEND  # its reader cannot correct anything
    assert not body_names.legend(dict(devices={'A': dict(guess='waist')}))
