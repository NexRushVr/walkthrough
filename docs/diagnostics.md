# Read the session diagnostics

[Run Walkthrough](command-line.md#run-one-report) on a report zip with a recording.
Open `index.html` and start with a finding. Follow the page links to check the counts.
A log can cover a longer session than the recording. The replay reconstructs tracking
from the recording and the supplied room map. It cannot tell you exactly what a game saw.

Walkthrough points the replay at an empty SteamVR directory. This hides local resources,
including the device model scales in `lighthouse_scale.json`. Missing scales can shift
the onset of a loss. In a controlled replay with only the scale file restored, the loss
duration closely matched the live duration. The isolated run showed a longer loss.
Keep the resource policy the same when comparing runs and use the live log for live timing.

## Which interruption should I check?

Start with the headline in `index.html` or **Overview** in the app. Both give priority
to repeated interruptions on the same device or one lasting at least one second.
Among those, the longest comes first. Choose **Show on timeline** to find it.

Choose **Details > Show what happened** (in the app, open **More detail** first). The replay row shows the
longest completed interruption, which can be on another tracker. For example,
two quarter-second drops on one foot can lead the overview while a single
three-quarter-second drop on the other foot appears in Details.

Choose **Check tracker placement** to check a guess against what you wore.
The demo has confirmed placements. For your own recording, use **Trackers**,
pick the tracker and body part, then choose **Save placement privately**.
See [how to use your saved placements](sessions.md#did-my-change-help).

The rows in **Details** use three labels.

- **Worth checking** marks a measured event or pattern. Check its time and try the suggested test.
- **No issue detected** applies only to that check. Other devices or times can differ.
- **Can't tell from this recording** means there is too little data or the pattern is unclear.

Open **Wireless details** in the report or **Wireless** in the app for sample counts and rates.
Motion loss divides missing samples by received plus missing samples.
A gap belongs to the bin where the next sample arrived, so it can start before
the displayed window. A zero rate does not establish continuous reception.
Radio loss divides failed exchanges by attempted exchanges in each link window.
Either can occur while tracking stays valid. The floor map requires a fresh
position and gaps of at most 0.2 seconds.

Coverage compares whole-recording device/base totals with at least 140 adjusted
expected sweeps. It highlights the lowest seen fraction, flagging 22% or lower.
These screening limits come from the coverage map. Individual shadow cells also
require repeated visits or multiple devices. If the current room map replaced the
recording's map, check spatial conclusions again with the paired map.

## Laser planes

A Lighthouse 2.0 station sweeps two laser planes past each sensor per turn. Each strip in
`light_planes.html` runs from the sync word at 0 to the next turn at 1. The dashed line is
0.5. The three rows show all hits, the first hit of a pair and the later hit. Each row has
its own scale. Hover for counts. The highest doubled sweep rates come first.

- A sweep is a half turn with a hit. A doubled sweep has a sensor hit at least twice.
  The sensor percentage counts each sensor once per sweep. The hit percentage counts
  all hits on those repeated sensors, including the first. A third hit pairs with the first.
- `light_planes.json` keeps all three 100-bin histograms. We rank local peaks by a circular
  three-bin sum, breaking ties by the center bin's count. Each position is the weighted
  center of the hits within two bins on either side, wrapping across the sync word.
  The two strongest all-hit peaks must be at least 15 bins apart. Margins are
  absolute distances to 0.5. `near_half` means either peak is less than 0.05 turn away.
- Below 500 sweeps or 51 timed pairs there is insufficient evidence for a timing
  verdict (JSON null). Even a clean control may have very few repeats. With both
  limits met, `no_finding` means fewer than 10% doubled sweeps. Short episodes can
  still occur. Gap percentiles are p10, median and p90 in milliseconds.
- At 10% or more doubled sweeps and at least 51 pairs, `pair_verdict` checks for
  `tight_pairs`. The median gap must be 0.25 to 0.40 of that channel's nominal
  turn period, and p90 minus p10 must be below 1 ms. The pair peaks must share
  a half turn and their separation must agree with the median to within 0.025 turn.
- The nominal LH2 offset is 120 degrees, or one third of a turn, in openhouse's
  `src/tracking/lighthouse_model.hpp`. Ignoring calibration, the opposite 30-degree
  tilts change the gap by `2 * asin(tan(30 degrees) * tan(elevation))`. For example,
  elevations up to 20 degrees either way give roughly 96 to 144 degrees. We round
  the lower cutoff down to a quarter turn, giving 90 to 144 degrees, or 5 to 8 ms
  for a 20 ms turn. This screening range can miss splits at steeper angles.
- Only `verdict` can report `plane_split`. Each tight pair peak must match a different
  all-hit peak within 0.025 turn (half the five-bin window), all in the same half.
  Otherwise `spread_doubles` means inconclusive. Short repeats, a single peak and a
  lobe that crosses the half-turn boundary can all give this result.

In openhouse 1.0.5, `src/tracking/disambiguator_sob.cpp` labels a plane by half turn.
`LighthouseDirect::Gather` drops a sensor repeated in a sweep. A lone hit can get the
wrong label. Two matching peaks and a tight gap near a third of a turn support this
explanation. Extra peaks or variable gaps deserve a separate check. Neither proves a
reflection. Compare other viewing angles and a known-good recording.

## Driver log and tracking losses

`driver_log.html` and `driver_log.json` separate the replay, `logs/openhouse.txt` and
the previous session's lighthouse lines in `steamvr/vrserver.previous.txt`. Raw files
without those logs still get replay results. For a live comparison, save a report
immediately after the symptom. The demo supplies synthetic hits, trace states and
driver events without running an executable.

- One rejection run is one driver warning about consecutive well-lit frames. Expand
  the groups for sensor rows, corrections and limits. Counts use the reporting
  base. A correction may name a different base. Missing corrections are null in
  JSON and non-finite numbers are strings. A malformed field excludes the warning
  from the breakdown and flags a mismatch with the raw phrase count. Minute buckets count
  runs, losses, resets, restart warnings and messages that no light fits.
- Log times start at the beginning of the first logged minute. Replay times start at
  the first trace sample. The index converts that time to recording seconds by
  adding `recording_offset_s` (first trace time minus first recorded report time).
  Loss lasts from `lost` to `tracking` on the same device.
  Replay ignores startup before the first fix for loss durations, but the per-minute
  counts include every lost, reset and restart event. Unfinished losses and disconnects have
  no duration. A restart within the preceding second is shown alongside the loss.
- In 1.0.5, `src/runtime/device_tracker.cpp` can restart on a contradicting base
  and avoid the previous primary for a second. The driver announces a restart with
  `reacquiring on`. The last `REACQUIRED base` message during that device's loss
  identifies the recovery base, which can differ. Timing alone cannot prove causation.
- **Most light unused** means the driver's "not used otherwise" count exceeds half
  the frames. Other categories such as late frames are not counted as unused (Walkthrough
  does not report them separately). Current and previous
  logs use wall-clock windows. Live frame totals are estimates from whole-second windows.
  The driver rounds each span to whole seconds. Walkthrough subtracts the printed span
  plus one second from the window end. That start must be at or after the loss start,
  and the window must end by recovery. Any other window that could contain part of the
  loss is listed separately as a possible overlap and excluded from the totals, because it
  can include frames from before or after the loss. Only windows that ended before the loss
  began, or that cannot have started before recovery, are left out entirely. A dash means no
  qualifying window was available.
  Replay measures the windows in wall time but timestamps events in recording time.
  Walkthrough omits these unaligned windows. Replay losses show recorded sweeps with
  at least two sensors in complete 0.1 s bins. These counts do not establish continuous
  reception or tell you how many frames the filter used.
- One keyframe at 0.0 mm is normal for the origin. Slow RunFrame rows separate the
  time spent in the stock display driver. That portion is outside openhouse tracking.

Use [a pose A/B test](ab-test.md) for stock comparisons. Keep raw reports, traces and
scratch files private. Even `--anonymize` leaves room geometry and motion visible.
