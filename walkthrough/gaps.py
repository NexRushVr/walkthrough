"""Motion sample gaps and capture endpoint link types."""

import bisect

from . import recording


LINK_STOCK, LINK_DOORMAN, LINK_WIRED = 'stock receiver', 'doorman', 'wired'


def motion_measured(meta):
    """Legacy caches supply counts directly. An empty or failed gap check leaves placeholder zeros."""
    return 'gap_check' not in meta or 'missing' in meta['gap_check']


def link_of(e):
    """The link an endpoint record stands for: a stock receiver (wireless kind), a Doorman Dongle slot (6767:0727) or a
    USB cable (any other wired kind)."""
    if recording.is_doorman(e):
        return LINK_DOORMAN
    return LINK_STOCK if e.kind == recording.KIND_WIRELESS else LINK_WIRED


def imu_step_rule(deltas, imu_rt, period, rep, rep_rate, breaks=None, rep_at=None, seq=None):
    """The missing-sample rule over one sample stream (a device, or the samples of one link of it).

    deltas[i] = device-clock step from sample i to i+1. A step over 1.5 periods counts round(step/period) - 1 missing.
    A long device-clock gap is lost radio traffic only if the PC also waited about that long. If the two samples
    arrived much closer together than their timestamps say, the device clock jumped (seen at the start of lhcapture
    recordings); if the device's reports kept arriving, it sent no IMU meanwhile. Both are listed separately and not
    counted as missing. (Gaps under 100 ms: delivery jitter is too large to tell, and they are counted.)
    breaks: sample indices where the stream starts again (a Doorman Dongle reconnect, like a stock link's radio
    reset): the step into them is neither a gap nor early, and its device time is not sampling time (break_s).
    rep / rep_rate: the report times for the "reports kept arriving" test; rep_at(i) -> (rep, rep_rate) for the gap
    ending at sample i instead (Doorman: the device's own motion reports only; its light comes on another endpoint
    and can flush a backlog during a motion gap). seq: the samples' 8-bit sequence bytes (-1 = none), counted NEXT
    to the rule, never instead of it.
    -> (missing, gaps [(end rt, s, missing)], pauses [(end rt, s, missing, why)], early, break_s,
        None or [missing by the sequence byte, steps checked, steps where it differs from the rule's count])"""
    missing = 0
    gaps = []
    pauses = []
    early = 0
    break_s = 0.0
    sq = [0, 0, 0] if seq is not None else None
    for i, dlt in enumerate(deltas):
        if breaks and (i + 1) in breaks:
            if dlt > 0:
                break_s += dlt / 48e6
            continue
        counted = 0
        if dlt > 1.5 * period:
            m = int(round(dlt / period)) - 1
            g = dlt / 48e6
            end = imu_rt[i + 1]
            why = None
            if g >= 0.1:
                host_gap = imu_rt[i + 1] - imu_rt[i]
                if host_gap < g - 0.05:
                    why = 'timestamps jump %.0f ms further than the PC waited (%.0f ms)' % (1000 * g, 1000 * host_gap)
                else:
                    r_, rate_ = (rep, rep_rate) if rep_at is None else rep_at(i + 1)
                    if rate_ > 0:
                        a_, b_ = bisect.bisect_left(r_, end - g + 0.005), bisect.bisect_left(r_, end - 0.005)
                        if (b_ - a_) >= 0.5 * rate_ * (g - 0.01):
                            why = 'no IMU samples while %d reports arrived' % (b_ - a_)
            if why is None:
                missing += m
                gaps.append((end, g, m))
                counted = m
            else:
                pauses.append((end, g, m, why))
        elif dlt < 0.5 * period:
            early += 1
        if sq is not None and seq[i] >= 0 and seq[i + 1] >= 0:
            k = (seq[i + 1] - seq[i] - 1) % 256
            sq[0] += k
            sq[1] += 1
            if k != counted % 256:
                sq[2] += 1
    return missing, gaps, pauses, early, break_s, sq
