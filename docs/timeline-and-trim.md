# Timeline and trim

Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

In the folder with `pyproject.toml`, run `python -m walkthrough run report.zip --out review`.
Open `review\index.html` and choose **Timeline**.
Time starts with the first captured report. Hover over a band for its measurements.
Select an orange marker to jump to its problem clip. The longest quiet
stretches appear at the bottom. Fast highlights have their own ranking after the
problem list. The index count and total cover problem clips alone.
Clips from [time when a tracker was not worn](diagnostics.md#time-when-a-tracker-was-not-worn)
stay in the list and say **not worn**. In the app, **Timeline** also names that time.

In the desktop app, open **Timeline > More detail** and expand **Details / Clip length and replay checks**
(**Details / Clips** in a narrow window). Adjust **Seconds to include before**
and **Seconds to include after**.
The list updates as overlapping windows join or separate. Choose **Trim this clip**
and a folder for the private zip. Trimming needs the original recording, so this
button is available only for a local recording opened in private mode. The demo
has synthetic measurements and no underlying recording to cut.

Do you know the time of day, from a stream or a video? Choose **Find a clock time...** on **Timeline** and type
it, such as `21:43` or `21:43:12`. The page shows that minute or second, and the nearest marked problem. An interruption, a
jump or a freeze up to 15 seconds away goes before rejected light. The button is there when
Walkthrough is sure of the clock: see [Which moment was that?](desktop-app.md#desktop-app).

To choose the exact start and end yourself, expand **Save a custom clip or active parts** on the same page.
Type the seconds, or select a moment on the timeline and choose **Use this moment**. Then choose
**Save custom clip**. **Save only the active parts** skips the quiet stretches and saves every other part
as its own private zip, in a new folder named `active-parts`.

## Watch a moment in 3D

In the desktop app, **Watch it** is on **Overview** and **Timeline** when a tracker lost tracking or jumped.
It plays about ten seconds from the replay, starting about two seconds before the problem. The tracker in question
is red. A dashed ring marks the last place where the replay had a position. Nothing is drawn in between. Drag to turn the
view. **Loop**, **Slow** and the slider below work like in a video player.

This is the replay, not a recording of your avatar. VRChat can have shown something else. When you reopen a long recording,
the button appears a few seconds after the page.

## Find the clean parts of your OBS videos

Choose **Timeline > Take list**, then **Choose OBS folder**. Walkthrough reads the date and time in each file name and
finds the videos that overlap this recording, or an earlier one that still has a report on this PC. Keep the names OBS gave
them. It looks only in that folder, not in the folders below it. You need FFmpeg and FFprobe, see [Video](video.md).

Pick a video to see its times. Green parts are 10 seconds or longer in which you moved and the replay has no marked problem. Orange
ones are jumps, freezes, lost tracking and disconnects. The times come from the file names, so they can be off by about a second.
**Check movement** compares the movement in the video with the replay to correct that.

**Copy times** puts the list on the clipboard, without file names or device IDs. **Save as subtitles** makes a new `.srt` file in a folder
you choose. If the video changed since the scan, both ask you to scan the folder again.

## Possible calibrations

With wireless Index controllers and at least three trackers, blue marks show when you pulled both triggers at the same time with your
arms out. That is how you calibrate full-body tracking in VRChat. Walkthrough sees the pose and the triggers, not VRChat,
so a mark is only a possible calibration. It never changes a rating.

## Cut a recording

Use a clip number from the report or a range in seconds from the start of the recording.

```text
python -m walkthrough trim report.zip --clip 1 --out problem.zip
python -m walkthrough run report.zip --pre-roll 30 --post-roll 8 --out longer-review
python -m walkthrough trim report.zip --clip 1 --pre-roll 30 --post-roll 8 --out longer.zip
python -m walkthrough trim capture.lhraw --room roommap.json --from 45.5 --to 75 --pre-roll 15 --out movement.zip
python -m walkthrough trim report.zip --active-only --out active-clips
```

- A `--from`/`--to` range must lie inside the recording. If it starts or ends after the last saved sample,
  `trim` stops before the replay, gives the usable length and says so if the recording was cut off.
- Replace `report.zip` with your original report zip or loose `.lhraw` or `.lhraw.gz`.
  Supply the matching room with `--room` for a loose recording if it is not beside the file.
  Otherwise the same saved-room fallback as [run](recordings-and-replay.md#use-your-own-session) applies.
  An embedded room takes precedence for a zip.
- **Clip number** starts at 1. Use the same input, replay build, room and buffers as
  the report. Selection recomputes the list. Changing buffers can merge clips and
  change their numbers. By default the window includes 15 seconds before and
  10 seconds after the evidence, limited to the capture. The Timeline commands
  include both settings. Even with zero post-roll, the window keeps 10 ms after
  a marker so the marker itself is inside the cut. Replay samples are not evenly
  spaced, so a very short window can hold no comparable sample. Trim then stops
  with a parity failure and writes nothing; add a few seconds of buffer.
- **Manual times** are decimal seconds. The start is included and the end excluded.
  In the example the visible range starts at 30.5 seconds and ends at 75. Manual windows
  default to zero extra time. Keep the end, including any extra tail, within the capture.
- **Active only** creates one numbered zip per continuous non-quiet stretch. It skips stretches without any tracked position.
  By default these are the visible ranges. Optional buffers add context to each independently.
  Even if the added context overlaps, the recordings are never joined. A quiet session
  can yield no files. Seconds with timed problem evidence (a loss, rejection, jump, freeze,
  sample gap or split activity) are never quiet, so a loss while you stand still
  stays in the active clips. If the driver log cannot be lined up with the recording,
  its problems have no time. The Timeline then says how many could not be placed,
  and a quiet stretch may still contain one.
- Use a new output name. The source is read only and its SHA-256 is checked again
  before writing the results. Use `--scratch-dir` for a local drive with space for
  replay copies and traces. Select a matching tool with `--lhtool` if needed.

## Replay parity and privacy

Walkthrough runs the full capture and each packaged cut independently with the same
offline replay settings and room. SteamVR must be closed for replay. Timing uses the
original host clock so a delay before the first selected report is preserved.
Parity covers the entire visible range, including pre-roll and post-roll. The
first attempt includes up to 15 seconds of earlier data for the filters and
decoder. If the comparison fails, trim retries with 30, 60 and 120 seconds of
warm-up, then from the recording start. It stops at the first match or when
there is no earlier data. The visible range stays fixed, even for a one-second
active segment. Warm-up never affects merging, ranking or clip numbers.
The command and desktop app report how much earlier data the zip contains.

Walkthrough can reuse the original session trace. It checks each physical cut against that
reference, reusing a previous cut replay only for matching input and options. Video previews
and exports from the same footage share one unsmoothed replay window across cuts. Changing
the solver window or smoothing requires a separate replay.

A **PASS** requires equal sample counts and device sets at each replay tick, the same
states and validity flags in order (including every transition), and at least one
valid pose in the comparison. Paired ticks may differ by up to 20 ms. Every paired
valid position must be within 5 cm in 3D. The check reports sample, transition and
pose counts and the worst distance. This tests replay agreement only. It cannot
establish whether the tracker followed the real movement accurately.

A **FAIL** stops the export before any clips are published. If even starting at
zero fails, the message shows the exact final cut range. The visible range may
contain no valid poses. Check the recording and room or select a wider range.
Trim stages each zip in the destination folder. A failed write or cancellation
leaves the output names available for retry.
If you deliberately want unchecked data, `--no-validate` marks the result
**unvalidated** in the console and zip and omits automatic warm-up.
A manual range can then be cut without a replay tool. Selecting numbered clips
or active stretches still needs the full replay.

**Every trimmed zip contains private data.** The recording retains endpoint
configuration, device identifiers and raw timestamps. The room map keeps every
saved room that holds one of this recording's base stations, older layouts of
the same room included, and the serial and calibration of every base station
this PC has seen. Rooms saved in other places and the stations' Bluetooth names
and addresses are left out. A manual range cut with `--no-validate` has no
replay to tell which stations were heard, so its room map is copied whole. So is
a map in which no saved room holds a station of this recording.
`info.txt` says which of the two happened. Only rows from the matching driver sidecar with host times inside the
window are eligible. Wall-clock logs and unreadable or unaligned rows are omitted.
The new `info.txt` records the source hash, offsets and log handling.
`validation.txt` records the visible range, warm-up and replay result. Keep all of these local.

To share findings, create a separate report with
`python -m walkthrough run problem.zip --anonymize --out share-review`. This replaces
identifiers in the report data and rebuilds the pages. The recording zip remains
private. Review the report before sharing because room shape, paths and movement
can still be recognizable.

## How bands and suggestions are computed

Each one-second bin pools squared motion samples before taking the root mean
square (RMS). Acceleration uses the magnitude in g minus 1 g as a gravity-removal
approximation. Gyro uses angular rate magnitude. Replay speeds are RMS values from
adjacent fresh 100 ms poses, using the shortest quaternion rotation. Interpolated
poses, gaps and jumps over 0.8 m are excluded from speed measurements.

The highest threshold reached in any available column wins. These are browsing
heuristics. A hardware controller uses hand thresholds, a headset uses head
thresholds and other devices use tracker thresholds.

| Device | Level | Acceleration (g) | Gyro (deg/s) | Speed (m/s) | Turn (deg/s) |
| --- | --- | ---: | ---: | ---: | ---: |
| Head | Light | 0.025 | 8 | 0.06 | 8 |
| Head | Active | 0.08 | 40 | 0.35 | 40 |
| Head | Fast | 0.23 | 130 | 1.2 | 130 |
| Hand | Light | 0.035 | 12 | 0.10 | 12 |
| Hand | Active | 0.12 | 65 | 0.55 | 65 |
| Hand | Fast | 0.35 | 220 | 2.0 | 220 |
| Tracker | Light | 0.04 | 10 | 0.08 | 10 |
| Tracker | Active | 0.10 | 45 | 0.40 | 45 |
| Tracker | Fast | 0.28 | 150 | 1.5 | 150 |

Below light is still. A bin without any measurement is unknown. Quiet requires
all participating devices to be still, allowing light head movement. A device with
no measurements anywhere is ignored. A missing second on a participating device
prevents a quiet classification. So does any problem evidence in that second. Shares weight a partial final second by duration.
Fastest windows rank by the largest ratio to a device's fast threshold.

Problem clips are sorted by their strongest evidence in this order.

1. Interruptions in the replay, longest first, through recovery, disconnect or the end of the recording. A
   disconnect of a second or longer has a mark at the moment it began.
2. Replay jumps of 15 cm or more, largest first, then freezes. See
   [A tracker jumped or froze](diagnostics.md#a-tracker-jumped-or-froze). Older reports have only
   jumps over 0.8 m between adjacent direct poses. At most 20 jumps and 20 freezes per device get a marker.
3. Parsed bursts of rejected frames on the replay clock, ranked by frame count.
4. Consecutive seconds with at least five missing samples and at least 5% missing,
   ranked by missing share. These use the same device-clock gaps as **Wireless details**.
5. On a device and channel with a session-wide plane split, minutes with at least
   500 sweeps and at least 10% doubled sweeps. A marker locates the second with
   the most doubled sweeps in that minute. The minute share sets the rank.
   Older caches without time-resolved counts produce no such markers.

Each marker keeps its evidence. A rejection timestamp marks the reported burst,
since its exact onset is unknown. Unaligned live logs stay on the Driver log page.
Touching or overlapping buffered ranges merge, with ties broken by marker count
then earlier start. Fast highlights merge separately and can overlap problem clips.
`timeline.json` contains the measurements, class shares, intervals and ranked lists.
