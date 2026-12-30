# Read the session diagnostics

[Run Walkthrough](command-line.md#run-one-report) on a report zip with a recording.
Open `index.html` and start with a finding. Follow the page links to check the counts.
A log can cover a longer session than the recording. The replay reconstructs tracking
from the recording and the supplied room map. It cannot tell you exactly what a game saw.

The live driver corrects the size of some trackers, controllers and headsets by up to 0.6%,
with a file that comes with SteamVR (`lighthouse_scale.json`). A replay never sees your SteamVR
folder. It gets a copy of this one file and nothing else, so it corrects them in the same way.
Reports made with beta 12 or earlier are without these corrections, and their positions are
up to about a centimeter off. If Walkthrough cannot read the file, the replay runs without it.
**Overview > More detail** and the **Driver log** page then say so in one line. Use the live
log for live timing.

## Which interruption should I check?

Start with the headline in `index.html` or **Overview** in the app. Both give priority
to repeated interruptions on the same device or one lasting at least one second.
Among those, the longest comes first. Choose **Show on timeline** to find it.
A tracker can also jump or freeze without being lost. See
[A tracker jumped or froze](#a-tracker-jumped-or-froze) for that and for what goes first.

An interruption while you were still putting trackers on, or picking that tracker up, does not lead over a later one.
It still counts. When there is no other one it leads, and the text says "It was not worn just before that." or
"You were still putting trackers on then." A jump or a freeze at such a moment gets the same note.

Choose **Details > Show what happened** (in the app, open **More detail** first). The replay row shows the
longest completed interruption, which can be on another tracker. For example,
two quarter-second drops on one foot can lead the overview while a single
three-quarter-second drop on the other foot appears in Details.

When the recording itself shows where a tracker was worn, the headline names the body part, such as
**Your left foot lost tracking**, and says once where the name comes from. **Possibly your left foot** is a guess.
See [how Walkthrough knows the body part](#how-walkthrough-knows-the-body-part).

Choose **Check tracker placement** to check a name or a guess against what you wore.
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

An average hides a radio that goes away for a moment. So **Wireless** says **Check** when a
device sent nothing at all for about 1 to 8 seconds, two times or more, and came back each time.
It then names the longest one. In 51 real recordings the longest lasted 5.6 seconds and most of
them about one second. A longer silence can be a device that was switched off and on again, so it
counts only from the third time on. Time when the device was not worn does not count either. When
every device stopped at the same moment, the card says so and points to the PC or a receiver. The
same numbers decide there. A single dropout, a single such pause or a longer silence leaves the
rating alone, but the card names the time it leaves out.
**Check** also appears when a device missed 20% or more of its motion samples in its worst half
minute. The highest value in the real recordings we looked at was 14.2%.

### How Walkthrough knows the body part

You do not need to confirm anything first. Walkthrough looks at several separate stretches of the recording in which
you stand upright. It names a body part only when these stretches agree, no other tracker got the same
name and that tracker got no other one. The movement must fit too: a foot stands still at times while the body moves,
and a knee does not. If two trackers changed places halfway, both stay guesses.

- **From your movement** needs a headset, or both controllers held in front of you, to tell left from right.
  Stand still for a few seconds with your feet a little apart, two or three times in a recording.
  Without a tracker on each elbow, it also needs both controllers and some arm movement: an elbow held at the
  belly is where a waist or chest tracker could be.
- **From the controller** and **from the headset** come from the device. With a second pair in the
  recording, both stay guesses. The headset must move during at least half of the recording. One on a stand or
  on the wall is left out, also when somebody pushed it once.
- A tracker that lies still for half of the recording or more is left out too, for example a spare on the floor.
- A recording shorter than about five minutes, or one spent sitting or lying, often names only a few trackers
  or none. The others stay **Possibly**.
- Your own confirmation always wins. If you correct a name that came from your movement, or give that body part
  to another tracker, the other names of that kind become guesses in the rebuilt report.
- SteamVR's tracker list on this PC is not used. It can be out of date, and a recording can come from
  another PC.

Comparing two recordings still needs your confirmation of the pair.

## Time when a tracker was not worn

A recording often starts before you put the trackers on, and ends after you took them off.
What a tracker loses on the floor says nothing about tracking on your body, so the headline
counts only the time a tracker was worn. When that leaves something out, **Home**, **Overview**
and `index.html` say so:

> The first 5:40 minutes are not counted: the trackers were not worn yet. This leaves out 3 interruptions, 47 seconds without tracking.

That is the time in which all of them lay there. Only the trackers that lay there are left out. What your headset loses
in that time counts, and so does a jump of it. Then the
sentence says whose time it is: "The trackers do not count for the first 5:40 minutes: they were not worn yet."
**Home** and **Timeline** also name the time when only other clips are left out, such as position jumps on the floor.
In a small window they say it shorter. **Overview > More detail** has the whole sentence.

Nothing is hidden. Choose **Overview > More detail > Show what was left out** to open the
list in the driver log report. It shows every interruption with a **Counted** column, and the times each tracker
was not worn. In the timeline, events from that time are marked **not worn**, and gray in the app.

The other pages follow the same rule. Position jumps, [missing radio data](#blocked-light-or-missing-radio-data),
[what the driver did live](#while-you-recorded), [another version](recordings-and-replay.md#try-another-openhouse-version)
and **Copy answer** count only the time a tracker was worn. **Find a clock time** never names a problem from the floor.
When a tracker lay somewhere for a long time, its body part is guessed from the time it was worn. The live log also covers time
outside the recording. Nobody can tell what was worn then, so all of that counts.

Time counts unless there is proof that the tracker was off your body. There is proof when both of these hold:

- The tracker's own motion sensor was completely at rest for at least 30 seconds, or 60 seconds
  while other trackers are worn. On a body, even a foot that stays planted never rested for longer
  than 20 seconds in the recordings this was measured on.
- Its position did not fit the tracker next to it. Trackers on neighboring body parts, such as a
  knee and a foot, turn about one joint. Worn, they fit that joint, also when you sit or lie down.

It ends the moment you pick the tracker up. An interruption right after you put a tracker on
always counts, and so does one while you strap it on. When an interruption started on the floor and lasted
until after you put the tracker on, only the part after that counts. A tracker that you put down
in the middle of a session for a minute or more is found in the same way.

Some things it cannot tell, and then the time counts:

- With only a few trackers there is often no pair on neighboring body parts.
- A tracker that hangs from something or moves in a bag is not at rest.
- A tracker that was switched off or fell silent on the floor while you went on with the others. You could have put
  it on after that, so the report says "We can't tell whether it was worn after 5:30, so that time counts."
- When nobody wore anything, everything counts. So you can still test a room with trackers on a table.
- A tracker that lay still for nearly the whole recording is left out as a spare, except when you picked it up. If you wore it,
  [confirm its placement](sessions.md#did-my-change-help) and build the report again.

Reports from earlier versions count everything. Analyze the recording again to see the difference.

## Blocked light or missing radio data?

A tracker sends its light and its motion samples over the same radio link. When
something blocks the light, motion samples keep arriving. When the link drops, both stop.
Walkthrough looks at the half second before each time a device started coasting or lost
tracking in the replay, and compares the share of missing motion samples there with the
rest of the recording. Time when the device [was not worn](#time-when-a-tracker-was-not-worn) is left out of both.
The headline says **Missing radio data comes first** when all of
these hold for the device it names:

- it left tracking at least 5 times,
- at least two thirds of those times followed a window with 20% or more missing samples,
- the share before is at least 15 percentage points above the rest of the recording,
- at least 5% of its motion samples are missing overall.

When nothing at all arrived, this check counts the samples as missing during the silence,
also when the wireless counts above book them where it ended or leave them out.
The advice then points to the receiver, and **Check wireless details** replaces
**Check tracker placement**. The headline leaves the sentence out when the motion samples
kept arriving around one of the interruptions it counts, because the radio worked then.

The advice also points to the receiver when fewer than half of the expected motion samples
arrived during the interruption the headline names, even if it was the only one.
Otherwise the texts stay as they were. The rule is cautious: it can miss a radio problem,
and it does not say what causes one. **Driver log** has the counts per device under
**Missing motion samples before a device left tracking**.
A replay interruption also says so when fewer than half of the expected motion samples
arrived during it, or when 20% or more were missing in the half second before it.

**Wireless details** names each stock receiver from `logs/openhouse.txt` or, failing
that, from the receiver list in `info.txt`. When every affected device uses one type of
receiver and every device on another type is fine, **Details** says so in one line.
A headset's own radios are told from separate dongles by the receiver's name and USB id.

On the same page, **Motion samples over the whole live log** shows how many motion samples
a second each device delivered during the whole session and the session before, with the
lowest and highest ten minutes. Windows with a connect, a disconnect or a radio restart
are left out. One line in **Details** appears when the worst ten minutes are at or under
80% of the best, or this session is at or under 85% of the previous one.

## A tracker jumped or froze

A foot can jump for a moment while the driver still reports a position. That is not an
interruption, so it has its own answer, for example: "Your right foot jumped by 23 cm at 3:12 in
the replay." **Show on timeline** goes to that moment. The picture shows the way of the tracker
from the side, before (blue), during (red) and after the jump. **Timeline** shows the distance over
time in the same colors:

![Timeline says your right foot jumped by 23 cm at 3:12, with a curve of the distance](images/app-jump.png)

*Built-in demo.*

- **A jump**: the position ended up 5 cm or more away from where the tracker's own speed led.
  Fast movement is not a jump. That distance is the size in the headline. The curve on **Timeline**
  shows the distance from where the jump began, so the two can differ when the tracker was moving.
  It is the same rule as for the live driver log under
  [While you recorded](#while-you-recorded).
- **A freeze**: the driver used no light for the position and held it still for half a second or
  longer, while the motion sensors of that tracker were moving. If tracking was lost right
  after it, it counts as part of that interruption.

A freeze does not mean that something blocked the view. In more than half of the freezes in our own
recordings, light still reached the tracker and the driver did not use it. So the next step asks what was
in between only when the recording has less than a fifth of that tracker's usual light for the freeze.

Only a jump of 15 cm or more gets the headline. In our own calm recordings, that limit gave no false
alarm. A real jump gets the headline in a calm recording too. Smaller jumps are in **Details** and on
the Driver log page.

When more than one thing went wrong, the headline takes the first of these. The next one gets a
sentence below it.

1. Tracking was lost for a second or longer, or a device disconnected and had no tracking for that long.
   A tracker that disconnected and did not come back goes before a shorter interruption, unless you were
   switching trackers off.
2. A tracker jumped by 15 cm or more. A jump that the driver log of the recording has too goes before one that
   only the replay has, whatever their size. Among those, the tracker with the largest sum of such jumps is named.
3. A tracker froze.
4. Tracking was lost for less than a second, a device had no tracking for less after a disconnect, or one never
   started tracking.

Missing radio data is a cause, not a place in this list. It is said with whichever comes first.

After a disconnect the text gives the time and how long the device had no tracking, or that it **did not come
back**. Trackers that disconnected within 2 seconds of each other are counted and named together. The timeline has a
mark at that moment. A disconnect of a few tenths of a second can come from the replay itself.
**Did my change help** only minds one of a second or longer.

**In the replay** means what it says: the replay calculates the positions again from the
recording. The jumps in it are often not the ones you saw. In half of our own recordings with a
driver log and a large jump, the replay named another worst tracker than the driver did live.
So when the recording has its driver log, the text also says how often that tracker jumped while you recorded:

- **"..., but not while you recorded"**: the driver log covers that moment and shows no jump of that tracker within
  2 seconds. You did not have it in VR, so such a jump is never more than something to check.
- **"While you recorded, your left foot jumped by 48 cm at 0:10. The replay does not show it."**: a jump of 15 cm or
  more that only the driver log has. You did have this one. **Home** names it as the second finding.
- The words "in the replay" are left out only when both agree: as many jumps, and the largest one as far
  (within 2 cm) at the same moment (within a second).

Without the driver log, nothing can be said about what you had in VR. The replay cannot tell what caused a jump.

`driver_log.json` keeps this under `replay.jumps.devices`, only for devices that jumped or froze:
`jumps` (5 cm or more), `large_jumps` (15 cm or more), `largest_jumps`, `freezes` and
`longest_freezes`, with `recording_s` in seconds from the start of the recording. `light_share` of a freeze is
the light in the recording as a share of what that tracker usually gets, 1 for as much as usual. `path` is the
way around the largest jump: seconds from the jump, metres along its direction, metres up.
The part is missing in older reports and when the replay tool wrote no speeds. Then nothing
is said about jumps.

## A tracker got no position

Sometimes the replay never finds a tracker, in the whole recording. Then it can say nothing about that tracker, so **Home**,
**Overview** and `index.html` name it:

- **"The replay never found a position for LHR-..., but it did track while you recorded."** The driver log of the recording
  shows that it tracked nearly all the while. You had no trouble with it, so the rating stays the same.
- **"The replay never found a position for LHR-.... While you recorded, it tracked for most of the time."**, or how long it
  did. If it lost tracking then, a warning says for how long. When it clearly lost tracking, or tracked for less than half of
  its time, a **Good** rating becomes **Check**.
- **"LHR-... never started tracking."** The driver log shows that it did not track while you recorded either, or there is no
  driver log that can tell. If you wore it, record again and first stand still for a few seconds in full view of the base
  stations. If it was a spare, switch it off.

A tracker is named only when the recording has light from a base station for it for at least 30 seconds in all. When the replay
had taken up that light (the state `acquiring`), 5 more seconds are enough. It must also have moved for that long, unless you
confirmed its placement or the driver log shows that it tracked nearly all the while. So a tracker that was switched off, in
another room or lying still is not named. Neither is the second tracker of a pair, or any other that SteamVR did not get
while you recorded.

**Trackers > More detail** and **Tracker placement** in the report say **No position in the replay** for every device without
one, also for a spare. **Another version** names those that neither version found.

`driver_log.json` lists the named ones under `replay.no_position`: `device`, `light_s` (seconds with light for it) and, from
the driver log of the recording, `live_s` (seconds tracked) and `live_on_s` (seconds switched on). These two are null
without such a log. The list is missing in older reports and in a recording without Lighthouse 2.0 light.

## The problem was not in the recording

A "last minutes" save keeps a few minutes. The live log keeps the whole session. When the
log shows an interruption of a device of 20 seconds or more at once, or 60 seconds in all, outside the
recorded minutes, the headline says when that was and which minutes the recording covers.
Interruptions less than ten minutes apart count as one stretch, but those before and after the
recording are kept apart. One that runs into the recording is called **only partly in
this recording**, and counts with the part outside. Only interruptions that ended count,
so a tracker that was switched off does not. The stretch takes the headline when one device
lost a minute or more in it while another device was tracking. When no device was tracking
for most of the time, the base stations may have been off, so that never takes the
headline. With less, or when the recording has an interruption of its
own, the headline stays and a warning line is added. When a device in the recording keeps
leaving tracking right after radio gaps, that leads and the interruptions in the live log follow as a
warning line. Walkthrough cannot know whether
the device was worn at that time. A time on another day than the recording says so, for
example **the day before**. A shared report has no time of day. It says how long before or after
the recording the interruption was.

openhouse notes in its log when a recording begins and ends. When that note is missing, Walkthrough takes
the time from the name of the recording. That works when the log shows a device tracking at that time, or
when the length of the recording fits the time when the bug report was saved. When no device was on at
first, nobody can tell which part of the log was recorded. **Driver events** then says that an interruption
in the live log may be outside the recorded minutes. Otherwise it says whether the interruption was before,
after or only partly in the recording.

Coverage compares whole-recording device/base totals with at least 140 adjusted
expected sweeps. It highlights the lowest seen fraction, flagging 22% or lower.
These screening limits come from the coverage map. Individual shadow cells also
require repeated visits or multiple devices. If the current room map replaced the
recording's map, check spatial conclusions again with the paired map.

## Is one tracker different from the rest?

Open **Trackers > More detail > Health** in the app. It shows whether one tracker differs from
your others, and how to test whether the trouble is the tracker or where you wear it.

Only one number on that page belongs to the tracker itself: its **stored sensor layout**.
Every tracker keeps the positions of its own sensors inside it, and openhouse uses them to work
out where the tracker is. Trackers of one model are built alike, so their layouts agree closely.
Walkthrough moves each layout onto those of your other trackers of the same model and measures
how far apart they are.

- With **four or more** trackers of one model, a layout that is **0.40 mm or more** from the
  others is marked "Differs from the others". The limit was measured on real units. Normal ones
  stay clearly below it.
- With fewer trackers of a model the page says so and judges nothing. Three are too few: one
  unusual layout shifts the comparison enough to make a normal tracker look different.
- Only VIVE Tracker 3.0 has a measured limit so far. Other models are not judged.
- This reads the stored layout only. It cannot see a tracker that was knocked or has a covered sensor.

The other columns are **time without tracking**, **position jumps**, **missing motion samples** and
**failed radio exchanges**. For time without tracking, the tracker on your other side is shown too.
**Position jumps** counts every jump of 5 cm or more in the replay, as Home does.
They all depend on where a tracker is worn. A chest or waist tracker is covered by your arms and loses the light far
more often than a foot. So these numbers are shown as context and never say anything about a tracker.

**The swap test** tells the tracker from the place. For one song, wear the tracker where one of
your other trackers was, and that one in its place. If what you noticed in VR moves with the
tracker, that points at the tracker. If it stays on the same body part, that points at where you wear it.

In the saved report, **Tracker placement** has a **Tracker health** part when trackers were compared,
and **Details** on `index.html` has one row for it. `body_roles.json` holds the numbers under `health`.

## Did my batteries last?

Open **Trackers > More detail > Battery** in the app, or choose **See battery** on the **Trackers** page.
It shows how full each tracker and controller was at the start and at the end and when it was charging. In a
recording of about 20 minutes or longer it also shows how fast each one drained and how long it would run on.

The picture has one bar per device. A bar runs from the start to the end of the recording, and the percentages are
the charge. It is green while the device was charging, blue while it ran on its own battery and empty while no
report came.

![Battery shows a bar for every device. No tracker ran low, and the right foot was lowest at 63%](images/app-battery.png)

*Built-in demo.*

Trackers and controllers report their charge about every ten seconds, in whole percents, with a mark while they
get power. The report cannot tell a cable from a power pack. A device that sends no reports is left out.

What it points out, most useful first:

- **A tracker stopped charging while you wore it.** It moved while it charged, so its power came from a
  power pack or a cable on you, and then it ran on its own battery for at least five minutes. The time says
  when, or when it came back if it stopped while nothing was heard from it. Press the pack's button, check its
  cable and charge the pack. A tracker that lay still on a charger and was then unplugged is not mentioned.
  Neither is one that [was not worn](#time-when-a-tracker-was-not-worn) when its power stopped.
- **A battery ran low**: 20% or less, or under an hour left to that point.
- **A tracker was last heard long before the end**: its last battery report and motion sample came more than five
  minutes before the end of the recording and before those of the others. It may have been switched off, out of reach
  or empty. The recording does not show which, so check that it turns on. One that you had put away for good before it
  fell silent is not named. If it only was not worn at that moment, the text says so.
- **One tracker drains faster than your others.** It is compared with at least three others of its model,
  over the same part of the battery, and named from 20% faster on. The recording does not show why.
- Otherwise it says how many of your trackers were not charging. It cannot know which ones wear a power pack.
  If one of them does, its pack was off, empty or loose.

**Drain per hour** needs about 20 minutes without power and even steps. **Time left** counts down to 20%, or
says when a device was last heard if that was more than five minutes before the end. The lower half of a
battery goes faster than the upper half, so the time is a careful one: in 127 measured stretches with VIVE
Tracker 3.0 units, all but one lasted at least as long as the page would have said before it is rounded down
to half an hour. With other models it can be further off.

Recordings you analysed with an older version get their battery the next time you open them: they are
[replayed once more](recordings-and-replay.md#reopen-a-recording). In the saved report, **Tracker placement** has a **Battery** part.
`body_roles.json` holds the numbers under `battery`.

## Laser timing

Putting a tracker down changes the angle at which it sees the station. It can also
put a reflection in view. Walkthrough leaves out the time it can tell a tracker
was off your body. If there is too little light left, it gives no verdict.

On a new check, Walkthrough keeps the laser readings in a private temporary file
until it knows when you wore each tracker. It counts only the light from that
time. The temporary file goes away even if you cancel.

Open the original recording to update an older report. If the saved analysis
has no counts for the time you wore a tracker, or you confirm a placement that
changes that time, Walkthrough may read the recording again. This can take a
few minutes. It uses the saved replay and saves the new counts with the analysis.
Walkthrough can also read the recording again if the temporary file runs out of space.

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
  verdict (JSON null). Clean light has very few repeats, though. So from
  3,000 sweeps on, with at most 0.5% of them doubled, the result is `no_finding` with
  `pair_verdict` `no_repeats`, without any timed pairs. That means no sign of a plane
  problem. It also needs light from both planes: at least 30% of the hits in each half
  turn, or at least 10% with one of the two all-hit peaks in each half. A sensor that
  only one of the two planes reaches cannot show a repeat. So from 3,000 sweeps on,
  light in one half alone stays open below 10% doubled sweeps, with any number of timed
  pairs. For a pair with 3,000 sweeps or more and no verdict, the page and the summary
  say what is missing. With 500 sweeps and 51 timed pairs, `no_finding` otherwise means
  fewer than 10% doubled sweeps. Short episodes can still occur. Gap percentiles are
  p10, median and p90 in milliseconds.
- At 10% or more doubled sweeps and at least 51 pairs, `pair_verdict` checks for
  `tight_pairs`. The median gap must be 0.25 to 0.40 of that channel's nominal
  turn period, and p90 minus p10 must be below 1 ms. The pair peaks must share
  a half turn and their separation must agree with the median to within 0.025 turn.
- The nominal LH2 offset is 120 degrees, or one third of a turn, in openhouse's
  `src/tracking/lighthouse_model.hpp`. Ignoring calibration, the opposite 30-degree
  tilts change the gap by `2 * asin(tan(30 degrees) * tan(elevation))`. For example,
  elevations up to 20 degrees either way give roughly 96 to 144 degrees. We round
  the lower cutoff down to a quarter turn, giving 90 to 144 degrees, or 5 to 8 ms
  for a 20 ms turn. A station's calibration takes a few degrees off the tilts, so the
  exact angles differ by station. The timing alone cannot confirm a
  split at steeper angles.
- Only `verdict` can report `plane_split`. Each tight pair peak must match a different
  all-hit peak within 0.025 turn (half the five-bin window), all in the same half.
  Otherwise `spread_doubles` means inconclusive. Short repeats, a single peak and a
  lobe that crosses the half-turn boundary can all give this result.
- The position check runs when the timing leaves `spread_doubles` and the replay's
  room map holds the station's calibration (`baseStations[].calibration` with a 2.0
  `hardwareVersion`). For every timed pair it takes the device's replayed pose in
  that 0.1-second bin and the sensor's own position, and predicts both plane phases
  with the driver's model. A pair is judged when the pose is fresh, the prediction
  moves less than 0.03 turn to the neighbouring poses and the predicted gap is 0.12
  to 0.5 turn. It needs 51 judged pairs.
  - `plane_split` with `pair_verdict` `predicted_pairs`: on 80% of them the gap is
    within 0.03 turn of the predicted gap and both hits are within 0.05 turn of
    their planes.
  - `not_other_plane`: on 80% of them the first hit is within 0.05 turn of a plane,
    the gap is more than 0.10 turn from the predicted gap and the hits are at least
    0.02 turn apart (closer ones can be one flash reported twice). This also needs
    ordinary light to agree with the room map: for sensors lit once in each half of
    a turn, the middle error must be within the same tolerances.
  - Otherwise the result stays `spread_doubles`, and `predicted.reason` says why:
    `no_station`, `no_sensors`, `no_pose`, `too_steep`, `moving`, `map_misfit`,
    `map_unchecked`, `same_flash` or `mixed`.
- With `no_finding` or no verdict, `part_time` lists frequent repeats that the whole
  recording hides. It counts the minutes with at least 500 sweeps (`judged_minutes`) and those of them
  with 10% or more doubled (`minutes`), as the Timeline does for a split. It names the
  worst minute, counted from 0, and `position` is what the position check finds on the
  repeats of those minutes. The verdict stays as it is, but the summary shows the
  pair as open, not as clear. The minutes are fixed blocks from the start of the
  recording. So in steady light a split shorter than about 11 seconds can still be missed,
  and one of up to about 22 seconds when it runs across the end of a minute.
- `predicted` also holds the counts (`kept`, `posed`, `judged`), the shares
  (`planes_pct`, `other_pct`), `map_check`, where the station saw the device
  (`elevation_deg` and `azimuth_deg` in its own frame), the middle predicted gap
  (`predicted_gap_turns`, `predicted_gap_ms`) and
  how the station is mounted (`station_tilt_deg` below level, `station_roll_deg` about its
  aim, `station_upright`). A station rolled by more than 15 degrees gets no advice to tilt
  or turn it, because up and down in its view are not up and down in the room.
  It is null when the check did not run. A wrong room map, a wrong pose or a
  station of another kind normally leaves the result open. The check never changes
  `plane_split` or `no_finding` from the timing. Lighthouse 1.0 stations have one
  plane per rotor and are not checked.

In openhouse 1.0.5, `src/tracking/disambiguator_sob.cpp` labels a plane by half turn.
`LighthouseDirect::Gather` drops a sensor repeated in a sweep. A lone hit can get the
wrong label. Two matching peaks and a tight gap near a third of a turn support this
explanation. Extra peaks or variable gaps deserve a separate check. Neither proves a
reflection. A repeat that is not the other plane looks like one, but the check only shows
what it is not. Compare other viewing angles and a known-good recording.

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
- The room origin is the base station openhouse measures the whole room from. openhouse
  always lists it with 0.0 mm and 1 keyframe: fixed values, not measurements. The
  **Room origin** section says which station it is, whether this recording saw it, and
  whether the replay and your session used a saved room or made a new one. A field reads
  "Can't tell" when the logs do not say. The replay often needs a while to recognize a
  station, so in a recording shorter than two minutes an origin it did not name also reads
  "Can't tell". When the room map was not saved with the recording, what the replay found
  about the origin is shown as a note, not as a warning. A session "never settled" only
  when its log covers at least two minutes. If the origin may have been bumped, or the room
  was reset, the overview says so in the **Room origin** row, without a warning at the top.
  A bug report can hold an older recording next to the log of a newer session. Then
  Walkthrough does not compare the rooms of the two.
- Slow RunFrame rows separate the
  time spent in the stock display driver. That portion is outside openhouse tracking.

### While you recorded

**Record session** in openhouse saves a driver log next to the recording,
`recording-<date>-<time>.driver.jsonl.gz`, and puts it in the report zip. It holds the
poses the driver gave SteamVR during the session: every change of state, and for most
devices at most 100 poses a second. When that file is there, the Driver log page, the
overview list and the app, in **Trackers > Details** under While you recorded, show for
each device what the driver reported live:

- **Tracked**: the driver had a position from light.
- **Coasting**: the driver had no fresh light and estimated the pose (a valid pose
  reported as out of range). It is counted against the time the device was on.
- **Lost**: the driver held the pose in place, or SteamVR hid the device.
- **Searching**: the device was on, but the driver had not found its position yet.
- **Off or out of reach**: the driver had no connection to the device. It was switched
  off, out of wireless reach or turned off in openhouse. The driver says so after one
  second without data. That is no fault if you did it yourself.
- **Jumps**: the position ended up 5 cm or more away from where the last pose and the
  published speed put it. Fast movement is not a jump, because the speed explains it.
  A correction that the driver spreads over a few poses counts once. The first second
  after a device is found does not count. The rule allows for a speed that changes
  between two poses, so the limit grows with the time between them: about 7 cm at 50 ms,
  26 cm at 100 ms and 1.6 m at 250 ms. Poses further apart are not compared. A jump
  right after a short silence can be missed.

The sentences count only while the device [was worn](#time-when-a-tracker-was-not-worn), and say what they leave out.
The table has the whole recording.

The overview says **No issue detected** only when no device jumped, or coasted or lost
tracking for a second or more while it was worn, every device was on and found for nearly the whole
recording, and the driver log was not cut off early. A device that was away for 5 seconds
or more, or for a tenth of a recording shorter than 50 seconds, is mentioned instead. If
the log is cut off or damaged and misses that much of the recording, the overview and the
app say that the rest is not known. In the overview at most three devices get their own
row: first those that lost tracking for that long, the longest first, then those with the
most jumps. The one with the largest jump is always among them. The table on the Driver log page has them all.

openhouse can use two trackers as a pair. SteamVR then gets only the first one. What the replay says about
the second one is nothing you had in VR, so its jumps, interruptions and placement are left out of every
finding, and one row says so. The same goes for any tracker that SteamVR did not get while you recorded.

A driver log can begin before a recording that was cut shorter, or end after it. Only the recorded time counts.

The replay's times for coasting and lost tracking follow the live ones. The live numbers
are what the driver reported at the time. The replay is a new calculation from the same
recording, with the driver version of your replay tool and the room map of the report.
Replays vary a little from run to run, so a small difference means nothing. Another driver
version or room map can change the replay more.

The driver log is optional, and nothing in it can stop a report. Rows that no driver
writes are skipped. If the log is there but cannot be read, the page and the overview say
so, and the rest of the report is the same as without it.

An interruption that only this log shows does not change the headline or its rating. When the
driver lost a device for 5 seconds or more, or for a tenth of a session shorter than 50 seconds,
and the replay tracked it without an interruption, a warning line under the headline says so. A
jump of 15 cm or more that only this log shows is named below the headline, and a rating of Good
becomes Check.

`driver_log.json` keeps these numbers under `while_recording`: `span_s`, `complete`
(false when the log was cut off, as when SteamVR closed first, or damaged) and, for each
device, `tracking_s`, `coasting_s`, `lost_s`, `starting_s` (searching), `off_s` and
`unknown_s`, which add up to `span_s`. A tracked device is logged many times a second, so
after 2 seconds without a row its time counts as unknown. Then come `coasting_episodes`,
`lost_episodes`, `jumps`, `largest_jump_m` and the longest episodes and largest jumps.
Their `t` counts from the start of the log. Add `recording_offset_s` for the time in the
recording. It is null when the two clocks cannot be matched. `uncovered_s` is how much of
the recording comes after the end of the log, or null when that is not known. `jumps` is
null when the log has no poses, which one early December 2026 driver build wrote: jumps
were then not measured. `room` holds the room solver's count, its largest step and the
number of host frame changes. `failed` stands alone when the log could not be read. `not_received` is there only when
SteamVR did not get a tracker in the whole recording. It lists each as `device`, with the
first tracker of its pair as `main`, or null. No log
text is copied into the report. Without the file, reports are the same as before.

Use [a pose A/B test](ab-test.md) for stock comparisons. Keep raw reports, traces and
scratch files private. Even `--anonymize` leaves room geometry and motion visible.
