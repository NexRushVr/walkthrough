# What's new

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
