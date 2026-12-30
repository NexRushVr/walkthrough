# What's new

## Beta 14 (0.2.0b14)

Analyses that beta 13 saved still work, without another replay. The first time you open such a recording again, Walkthrough adds the new checks to it. That can take a few minutes, longest for a long evening. From then on it opens in a few seconds.

**New answers**

- **Watch it.** When a tracker lost tracking or jumped, **Overview** and **Timeline** have a **Watch it** button. It plays about ten seconds around that moment in 3D, with the tracker in red. Pause it, loop it, slow it down or turn the room with the mouse. Where the replay had no position, you see a dashed ring and no made-up movement.
- **What happened just before?** Next to an interruption, Walkthrough now says what it could still measure: no light from the base stations, light that did not fit the position, or no motion data at all. It adds one thing to try. When the recording cannot tell, it says so. It does not guess at a cause such as your body being in the way.
- **Which part of my video is clean?** **Timeline > Take list** finds the OBS videos that belong to your recordings by the date and time in their names. For each video it lists where the replay jumped, froze or lost a tracker and where you moved for 10 seconds or longer without a marked problem. **Copy times** and **Save as subtitles** take the list to your video editor. This needs FFmpeg.
- **Ready to go live?** **Live overlay > Check before stream** takes 20 seconds. Stand still, turn around once, and it says **Ready** or names up to three things to fix, such as a tracker that stays lost or a base station that gives no light. A private page for an OBS dock shows the same answer. It never appears in the normal Browser source.
- **Possible calibrations.** If you play with Index controllers, blue marks on **Timeline** show when you seem to have calibrated: arms out, both triggers pulled. Walkthrough cannot see whether VRChat accepted it.

**Fewer false alarms**

- **Wireless** no longer turns yellow because of ordinary retries. It says **Check** when a device fails 12% of its radio exchanges on average, reaches 20% in a single reading, or really misses motion data. With ordinary receivers, which do not report failed exchanges, it now judges the missing motion data. It used to say "Not enough data".
- **Wireless** also says **Check** when a tracker's radio went away and came back two times or more, or when it missed 20% of its motion data for half a minute. An average hides both. A tracker that you put away, or switched off once or twice, does not count. If every device stopped at the same moment, it points to the PC or a receiver and not to one tracker. When a **Good** leaves such a time out, it says so.
- **Room coverage** and **Laser timing** now leave out the time when a tracker was not worn, and ignore saved base stations that this recording never saw.
- **Home** leaves out a check that cannot say anything about your setup. Every page is still in the sidebar.

**Faster**

- Opening an unchanged recording again shows its answer almost at once and the whole report within about three seconds. It used to take about 20 seconds for a short recording and over a minute for a long one. Walkthrough checks first that neither the recording nor the report has changed. It keeps no second copy of the report.
- **Trim this clip** stops a try that cannot work early. A difficult clip took about 40% less time in our test.
- While a recording is replayed, the bar now shows how far it is.

**Fixes**

- In exported videos, a lost tracker is drawn as lost for the whole gap. Before, a few frames could look tracked. The alignment sheet marks such a position with a red X.
- A cut that starts between two camera frames no longer puts the video one frame ahead of the tracking.
- How long a tracker was lost is now the same number on every page.
- **Another version** replays again when SteamVR's size corrections have changed.
- The MCP server names base stations like the app does.
- Some difficult sentences are plain now.

## Beta 13 (0.2.0b13)

The first time you open a recording again, it is replayed once more instead of using its saved analysis. After that it is quick again.

Walkthrough's own part of the work needs about half the processor time. The replay itself takes as long as before.

**New answers**

- **Your trackers have names.** When the recording itself shows where a tracker was worn, Walkthrough says "Your left foot lost tracking" without a click from you. **Possibly** still marks a guess, and your own confirmation always wins.
- **A tracker jumped or froze?** The headline now says so, for example "Your left foot jumped 11 times in the replay, by up to 24 cm. The worst was at 3:12", with a picture of the way it went. Before, such a recording could read "Good" because tracking was never lost. When the driver log shows that you did not have that jump while you played, the headline says that too.
- **Time on the floor no longer counts.** What a tracker loses before you put it on or after you took it off is left out of the headline. Walkthrough says how much it left out and lists it. This needs trackers on neighboring body parts, such as a knee and a foot. With only two or three trackers, that time usually still counts.
- **Did my batteries last?** **Trackers > More detail > Battery** shows how full each tracker and controller was and when it was charging. In a recording of about 20 minutes or longer it also shows how fast each one drained and how long it would run on. It tells you when a tracker stopped charging while you wore it, for example because its power pack switched off.
- **Would another openhouse version have done better?** **Overview > More detail > Another version** replays your recording with a second `lhtool.exe` and says better, worse or about the same.
- **Did moving a station help?** **Did my change help?** now also compares how much of the time two or more base stations reached each body part. It works when the room map changed too. Record at least 15 minutes each time.
- **A first look within seconds.** When you open a recording, **Overview** first shows what openhouse wrote in its log while you played: which device lost tracking or was disconnected, how often and when. That works while SteamVR is still open and without `lhtool.exe`. The full check then replaces it. It calculates tracking again, so the two can differ.
- **Your newest recording** stands on **Home**, one click away.

**Finding and sharing a moment**

- The time of day stands beside the main interruption when the recording was made on this PC. **Find a clock time...** on **Timeline** goes the other way: type the time from your stream or video.
- **Copy answer** on **Overview** copies five plain lines for a chat. They name no device, file, person or time of day.
- **Overview > More detail** says which replay tool made the report and, when the log knows it, which openhouse version ran while you recorded. Two reports from different replay tools are no longer compared as if they were the same.
- Shared copies name the versions, but nothing that points to your own build.

**One story on every page**

- Overview, Timeline, Trackers, Battery, the reports and a copied answer now count the same time.
- **Did my change help?** counts worn time only when both recordings can tell when the tracker was worn. Otherwise it counts all of it in both.
- Body parts are no longer guessed from the time a tracker lay on the floor.
- Cards keep their buttons in view in small windows and at 150% scaling.

**Fixes**

- Replays now correct the size of trackers, controllers and headsets like the live driver does, with SteamVR's own file. Positions move by up to about a centimeter, and distances between trackers usually match the live session better.
- When a tracker disconnected, the headline now says when, and how long it had no tracking or that it did not come back. Several at once are counted and named, and **Timeline** marks the moment. Switching everything off at the end is normal, also when the log says it twice.
- The live log in your report ZIP covers the whole time that SteamVR ran. When **Driver events** shows an interruption from it, the text now says if that was before or after your recording.
- When openhouse uses two trackers as a pair, SteamVR gets only one of them. The other one no longer gives you jumps or interruptions you never had.
- A tracker that got no position in the whole replay is now named, and Walkthrough says when it did track while you recorded.
- After **Did a station move?**, the **Room map** card keeps the answer, also when the check could not tell.
- A damaged driver log no longer stops the report.
- A base station has the same name on every page, also where its serial number stood before: **Base station 9** is the one on channel 9. With device IDs hidden, a station whose channel is not known has a letter, such as **Base station K**.
- **Did a station move?** shows the seconds of its replay, so you can see that it still runs.
- Tables no longer break a serial number in two. In a small window, the columns that do not fit follow in a second table.
- On **Room map**, the boxes of the base stations stay inside the picture of the room.
- In the MCP server, a cancelled job is only called cancelled after its folder is gone.

## Beta 12 (0.2.0b12)

The first time you open a recording again, it is replayed once more instead of using its saved analysis. After that it is quick again.

**New answers**

- **Is it the radio?** When trackers lose tracking right after their radio data goes missing, the headline now says so and tells you which devices and receivers to look at.
- **Was the problem in the recording at all?** If the live log in your report ZIP shows a tracker lost for a long time outside the minutes you saved, Walkthrough says when that was and which minutes the recording covers.
- **Trackers > More detail > Health** shows whether one tracker differs from your others, and how to test whether the trouble is the tracker or where you wear it. The comparison needs four or more VIVE Tracker 3.0. Other models are not judged yet.
- **While you recorded:** if a recording has its driver log, the report shows how long each tracker was coasting or lost and how often it jumped live, next to what the replay shows. If a tracker was lost live but not in the replay, **Overview** says so.
- **Room origin:** the **Room map** page names the base station your room is measured from, says whether this recording saw it, and tells you when something is worth checking, for example when it was not seen or may have been turned.
- **Did a station move?** needs three base stations and now says so. When three stations can't settle which one moved, it names none of them.
- **Laser timing** (it was called Laser planes): the check now says when a pair is fine, tells a badly aimed station from a reflection, and says what to change.

**Recordings that are cut off or damaged**

- A recording from a PC that crashed or lost power opens up to where the data stops.
- A damaged recording gets one clear sentence that says to copy it again, and an empty one says that it is empty.
- A driver log that stops early no longer counts as "No issue detected". Walkthrough says that the rest is not known.
- The library, comparisons and MCP tools remember that a recording was cut off.

**The app**

- A base station has one name in the app and on the report pages: **Base station 9** is the one on channel 9.
- The left sidebar needs less height, so the whole list with **Advanced** open fits on a 1080p display at 150% scaling.
- The scratch folder, the reflections file and the library folder are remembered.
- Dropping a file that is not a recording no longer closes the open report.
- **About** shows the version and helps you replace an old Start menu shortcut. Documents and Downloads are found when OneDrive holds them.
- The live overlay starts faster and closes cleanly on a busy PC.

**Comparing and sharing**

- A tracker that hardly moved in both recordings no longer blocks **Did my change help?**
- **Save a copy** waits for a slow Microsoft Edge instead of leaving out the pictures, and leaves no hidden Edge running.
- A saved clip leaves out your other saved rooms and the Bluetooth names.
- A shared copy gets its own session ID.
- The details log has a new name, `details.log`, and leaves out your Windows user name. It can still hold serial numbers unless you hide IDs; with IDs hidden it leaves out all messages. Don't send an `errors.log` from beta 11 or earlier: it can hold your user name and serial numbers.

## Beta 11 (0.2.0b11)

- A recording that was cut off because SteamVR closed or crashed while it was being saved now opens. Walkthrough uses the part that was saved, like openhouse's own replay tool, and tells you so: in the app, on the command line and on the overview page of the saved report. You can save clips from it too.
- **Did a station move?** no longer reports a station as moved when the room map itself had seen too little of it. It now says the map has no settled position to compare with.

## Beta 10 (0.2.0b10)

- **Room map > Did a station move?** checks whether a base station was bumped or remounted since your room map was saved. It replays up to 10 minutes of the recording without the map and lists each station that is somewhere else now, with how far it moved or turned. If the recording doesn't show enough, it says so instead of guessing.

## Beta 9 (0.2.0b9)

- Save exactly the part you want: type a start and end on **Timeline**, or use the selected moment.
- Save only the active parts of a recording. Quiet stretches are skipped and each part gets its own private zip.
- If Walkthrough had to use your current room map, you can now choose the original one on **Overview** and replay with it.
- **Hide device IDs and locations** in **Replay settings** switches the app to anonymous mode, for example before you stream. You no longer need the command line for that.
- **Storage** in **Replay settings** shows how much space recordings, reports and saved analyses take.
- Remove a report from the **Compare sessions** library without deleting any file.
- If the replay tool doesn't match your SteamVR driver, **Replay settings** now says what to download or click. It no longer mentions a technical setting.

## Beta 8 (0.2.0b8)

- Reports can be ready in about half the time on a PC whose CPU has efficiency cores. Windows ran the replay on those slower cores. Choose the **Background** replay speed if you want it out of the way.
- Opening a recording again from its saved analysis takes about half as long.

## Beta 7 (0.2.0b7)

- The left sidebar stays put. Rows keep their size and place on every page and when you open **Advanced**. **Help & glossary** and **About** stay at the bottom, and the highlighted row always matches the page you are on.
- A tracker that never started tracking is now pointed out instead of a **Good** rating.
- A tracker that was lost and never came back now leads the findings, ahead of a short blip on another tracker.
- Two trackers on your feet, knees or elbows are no longer called a duplicate when the recording has no lighthouse headset or controllers to tell left from right.
- **Did my change help?** accepts recordings where you switched a device off in the last few seconds.
- On a display with 150% or 200% scaling, the window opens large enough to show the picture cards.
- Getting started is easier. The guides say what to do with each Python version. If `lhtool.exe` is missing, the message says which download has it, and the file picker opens in Downloads.
- A mistyped recording path on the command line gets a plain message with a tip for copying the right one.
- Reports are ready a little sooner: checking what each base station can see takes about a third less time, with the same results.
- Walkthrough has its own download on each release page, so you get the tested version.
- The README shows every screen in pictures, with the longer instructions in their own guides.

## Beta 6 (0.2.0b6)

- Each page opens with one answer, one picture and one next step: the body part that lost tracking, the gap on a timeline or the base station to check. All measurements and settings are under **More detail**.
- **Home** shows the main finding first, with a rating for each part of your tracking. **Try the demo** needs no headset, and **Help & glossary** explains the terms.
- **Did my change help?** compares a recording from before and after a change. It only says better or worse when the two recordings can be compared fairly.
- Save which tracker you wore where, privately on your PC, and rebuild the report with it.
- Open a recording again much faster with a saved analysis. Choose a **Background**, **Normal** or **Fast** replay.
- **Radio history** shows when channels got noisier, using scans you import.
- The live overlay can recognize where you wear your trackers after you swap them.
- Choose the motion delay in **Live overlay** and use less CPU and local traffic when the OBS picture stays still.
- The app starts quickly with a long radio history, stays responsive during analysis and uses less CPU when idle.
- Recordings with first-generation base stations set to B and C now open.
- A tracker that disconnects during a recording is no longer rated Good, and Wireless opens on the tracker its message is about.
- Privacy fix: full anonymized report folders could keep the date and time when a tracker connected to its receiver, and unusual device names. They are now removed, and an anonymous report needs a new or empty folder. If you shared a full folder made with an earlier beta, this affects that copy. Pages made with **Save a copy** did not keep the connection times.

## Beta 5 (0.2.0b5)

- Process recordings faster: Walkthrough decodes the recording while lhtool replays it, so reports are ready seconds after the replay ends instead of minutes.
- Keep a private **radio history** from your openhouse logs and see sync and coverage per receiver and channel over days.
- Check that the lhtool you pick matches the build of your side-loaded openhouse driver, and say so when it cannot tell.
- Keep the desktop app open when a tab or a job fails, with a short status message and local details for troubleshooting.
- Give the app its own taskbar icon, and add **Create Start menu shortcut** in About.
- Many fixes: shared copies are rebuilt only from allowed fields and refuse pages from another run, safer cleanup of report windows, clearer radio and driver-match notes, and no console window from any child process.

## Beta 4 (0.2.0b4)

- Add a [live tracking panel to OBS](live-overlay.md) in the new **Live overlay** tab. Turn it for sideways cameras and hide base stations you have not seen this session.
- Pick an `lhtool.exe` at least as new as the recording when several are found, name the version used in every check and failure, and remember the tool you choose in the app. Versions ending in `-dirty` are read as modified builds.
- Keep console windows hidden when the desktop app runs lhtool and other tools.
- Make temporary folders private to your account and remove them without following links or junctions.

## Beta 3 (0.2.0b3)

- Video exports check for changes to input files before saving the results.
- The overlay guide saves marks in one step. If another tab saved newer marks, choose **Reload** to see them.
- Walkthrough keeps raw lhtool output out of error messages. If lhtool reports it cannot open the capture, Walkthrough suggests a newer version. Use `--keep-scratch` to retain the private logs.
- Replay warns you if your saved room file is newer than the recording.
