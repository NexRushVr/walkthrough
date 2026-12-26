# Desktop app

We recommend **64-bit Python 3.12** for the desktop app. Python 3.10 to 3.12 work with the 64-bit Windows app packages.

Download Walkthrough as shown in [Get the app](../README.md#get-the-app). Open PowerShell in the folder with `pyproject.toml`. Run the first command once, then use the second to start the app.

```powershell
py -3.12 -m pip install ".[app]"
py -3.12 -m walkthrough.app
```

For Python 3.10 or 3.11, replace `-3.12` in both commands with your version. Python 3.13 and newer cannot run the app yet: install 3.12 beside it and use `py -3.12`. If `py` is missing and `python` starts the right version, replace `py -3.12` with `python` in both. Add `--anonymize` to the start command to replace identifiers in reports and hide paths in messages.

1. Choose **Home > Open recording** for your zip. **Try the demo**, at the top of **Home**, needs no headset or replay tool.
2. After replay, read the main finding at the top of **Home**. The opening buttons get smaller so you can see your results.
3. Choose a card to see one answer, one picture and one next step. **Overview** also says what to try. Open **More detail** for every measurement and setting.
4. Choose **Overview > More detail > Open full report** to see all the pages. The app needs OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs.

![The Overview page for the demo. Your right foot lost tracking for 4 seconds, with the foot marked on a figure](images/app-overview.png)

*Built-in demo.*

**A first look within seconds.** A bug report also holds the log that openhouse wrote while you played. When you open a recording, Walkthrough reads that log first. **Overview** then shows which device lost tracking or was disconnected, and when. This works without `lhtool.exe` and while SteamVR is still open, for example between two songs. The answer is marked **First look**, and the full report replaces it when it is ready. With a long recording or a busy PC, the first answer can come before Walkthrough has read all of it. It then says that it can still change, and the whole answer follows. If the full check cannot run yet, the first look stays. Exit SteamVR or add the tool, then choose **Run the full check**.

![First look on Overview. Tracker 11 lost tracking 3 times while you recorded, the longest for 12 seconds](images/app-first-look.png)

*Made-up example.*

The log knows when tracking was lost, not why. It has nothing about jumps, weak light or wireless problems, and it names a tracker by its ID, because body parts need the full check. A replay is a new calculation, so it can find short interruptions that the log does not have. For a recording without a zip, Walkthrough uses the `recording-....driver.jsonl.gz` file beside it. A clip has no first look.

**Your newest recording** on **Home** names the last recording that openhouse saved in `Documents\openhouse reports`, and when. Walkthrough opens it only when you click it.

![Home has a button that says Your newest recording, saved at 21:43](images/app-newest.png)

To pick a tool, go to **Advanced > Replay settings > Choose replay tool...** and select `apps\lhtool.exe`. Walkthrough remembers it in `%LOCALAPPDATA%\Walkthrough\settings.json`. To go back to automatic selection, choose **Search for lhtool automatically**.

**Replay settings** shows the tool version and whether it matches your openhouse driver. The automatic choice can change when you open a [zip with a version](recordings-and-replay.md#how-walkthrough-picks-a-replay-tool). You can also choose a scratch folder or a reflections file here. Walkthrough remembers both in the same `settings.json`, and also the library folder you choose in **Compare sessions**. If one of them is not there at the next start, the status line says so and what to do. Only files and folders on a local disk are remembered. While IDs are hidden, Walkthrough does not remember a new scratch folder or reflections file, but it still remembers the replay tool you choose.

Two more things in **Replay settings**:

- **Hide device IDs and locations** is for streaming or sharing your screen. The app closes the open report and starts again with aliases instead of device IDs, and without file locations. Room layouts and movement stay visible, and Windows file pickers and folders you open can still show paths. So can a report window: a report you open from the app opens in Microsoft Edge from its folder on this PC, and the address bar can show that folder, which includes your Windows account name. Keep report windows out of what you share. It is the same as starting the app with `--anonymize`. It turns off again when you close Walkthrough.
- **Storage** shows how much space your recordings, reports and saved analyses take. It only looks, it deletes nothing.

If a recording came without its own room map, Walkthrough uses your current one and says so on **Overview**. If you still have the map from that day, choose **Choose the original room map** there to replay with it.

**Which moment was that?** For a recording made on this PC, Walkthrough shows the time of day beside the main interruption on **Home**, **Overview** and **Timeline**: *at 21:43:12, about 3 minutes before you saved*. To go the other way, choose **Find a clock time...** on **Timeline** and type a time, for example from your stream or video. The time comes from the name that openhouse gave the file. Walkthrough shows it only when it can check it: the file still has its name and its original date, this PC has the same time zone, nothing is missing at the start or the end, and the clocks did not change between winter and summer time near it. A downloaded, extracted or renamed recording has no time of day. For the last minutes, open the bug-report zip that openhouse saved with them, not the recording alone. It is not shown while **Hide device IDs and locations** is on, and this time is not written to a report. An ordinary report can hold other clock times, a shared copy holds none.

**Do you want to ask somebody about it?** Choose **Copy answer** on **Overview** and paste it in a chat. It is five plain lines: the rating and what happened, when in the recording, which body part, what to try, and your Walkthrough version. It names no device, file, person or time of day, and it is the same text with device IDs shown or hidden.

**Room map** has a **Room origin** section under **More detail**. openhouse measures every position in your room from one base station, the origin. It is the station the room was first learned from, not a setting. The section names that station by its channel, says whether this recording saw it, whether the replay and your session used a saved room or made a new one, and how many saved rooms your room map holds. When something is worth checking, for example the origin was not seen or openhouse made a new room beside a saved one, it says so there, on the Room map card and on **Overview**, with what to do next. A field reads "Can't tell" when the recording and its logs do not say. The station table marks the origin in its **Role** column. **What is the origin?** in the same section explains why openhouse lists the origin with 0.0 mm and 1 keyframe: these are fixed values, not measurements. Walkthrough names Reset room only where it can help, for example when you no longer use the origin station and your floor or play space is wrong. Save a bug report in openhouse first (**Save last 5 minutes**): it keeps a copy of your room map. Reset room forgets every saved room and picks a new origin, and you may have to set up your play space and any headset calibration again.

**Which station is which?** **Base station 9** is the one on channel 9, on every page. Under **Room map > More detail**, the table **Station counts and obstructions** lists the serial number of each. A station without a known channel keeps its serial number as its name, or has a letter such as **Base station K** when device IDs are hidden. That is a saved station that this recording did not see, a 1.0 station, or any station on **Room map** when the recording is only a few seconds long.

**Did a base station get bumped?** Open your own recording and choose **Room map > Did a station move?**. It checks whether a base station was bumped or remounted since the room map was saved. It replays up to 10 minutes of the recording once more without the map, then lists each station that moved about 1.5 cm or turned about 1.5 degrees or more. It needs at least three stations that your trackers saw while you moved around. With exactly three, it can see that one station does not fit the other two, from about 3 cm or 3 degrees, but not which of them moved: it says so and names no station as moved. Record with more stations on to find out. With four or more, it names a station as moved only when more than half of the stations still agree with each other; otherwise it says that the stations disagree. If most of your stations moved together, it names the ones that stayed. The origin of the saved room is marked, and when this recording did not see that station, the check says that it could not be checked.

You will not see the button in the demo, or while **Hide device IDs and locations** is on. The check needs lhtool 1.0.3 or newer: if Walkthrough asks for it, extract a newer openhouse release. The answer stays on the **Room map** card, also when the check could not tell. Under **More detail** the same check is the button **Check for moved stations**, and **Check again** once it has run.

**Would another openhouse version have tracked this session better?** Open your own recording and choose **Overview > More detail > Another version**, then **Choose the other lhtool.exe**. Walkthrough replays the recording with your replay tool and with that one. It says whether the other version did better, worse or about the same. **Show on timeline** opens the longest moment that differs, and **More detail** lists the others. When it cannot be sure, it says why: a close result can be settled with **Repeat both replays**, and one made of only a few moments needs another recording. Your choice under **Replay settings** stays as it is. See [Try another openhouse version](recordings-and-replay.md#try-another-openhouse-version) for what this can and cannot show.

![Another version says that openhouse 9.9.0 did better: 43 seconds less without tracking, with two bars per body part](images/app-another-version.png)

*Made-up example with version numbers that do not exist.*

**Trackers > More detail > Health** shows whether one tracker differs from your others, and how to test whether the trouble is the tracker or where you wear it. With four or more VIVE Tracker 3.0 it compares the sensor layout stored in each. Other models are not judged yet. Time without tracking, jumps and radio are listed beside it as context, because they depend on the body part. See [Is one tracker different from the rest?](diagnostics.md#is-one-tracker-different-from-the-rest)

**Trackers > More detail > Battery** shows how full each tracker and controller was and when it was charging. In a recording of about 20 minutes or longer it also shows how fast each one drained and how long it would run on. It tells you when a tracker you wore stopped charging, for example because its power pack switched off. See [Did my batteries last?](diagnostics.md#did-my-batteries-last)

## Start it from the Start menu

Choose **About > Create Start menu shortcut** and confirm with **Create shortcut**. From then on, open the Start menu and type `Walkthrough`. The shortcut starts the app without a console window. It starts the copy of Walkthrough that made it, so keep that folder.

On Windows, the window and taskbar button use Walkthrough's own icon. Pin the app from the Start menu shortcut to keep that icon.

Walkthrough never replaces an existing `Walkthrough` shortcut and never writes through a linked folder. After an update the old shortcut still starts the old version. When Walkthrough says a shortcut is already there, choose **Open Start menu folder**, delete the old `Walkthrough` there and create the shortcut again. If you pinned the old one to the taskbar, unpin it and pin the new one. [Update to a newer version](../README.md#update-to-a-newer-version) has every step.

**About** also shows which version you are running.

## If something goes wrong

If a desktop package is missing, repeat the install command above with the same Python you use to start Walkthrough. If Edge is missing, open `%LOCALAPPDATA%\Walkthrough\Reports` in File Explorer. Open the newest session or demo folder, then open `report\index.html` in your browser.

Check the status line in the desktop app. On a paused tab, choose **Retry** or **Details**. You can also choose **Open details folder** in **About**. Walkthrough saves details in `%LOCALAPPDATA%\Walkthrough\logs\details.log`. If the app closed unexpectedly, also check `details-fatal.log` in the same folder. If saving failed, the closing message says so and there may be no new entry. The logs write your user folder, the Walkthrough folder and the Python folder as `<home>`, `<walkthrough>` and `<python>`, and use UTC time. While **Hide device IDs and locations** is on, an entry keeps only the kind of error and the place in the code, not its message. This includes the live overlay's entries. Still read the logs before attaching them to an issue: with IDs shown, a message can name a device ID or a file outside your user folder. Files in that folder whose names start with `errors` were written by beta 11 or earlier. They are not cleaned and can hold your user name and device IDs, so do not attach them to an issue.
