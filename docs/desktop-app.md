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
3. Choose a card to see one answer, one picture and one next step. Open **More detail** for every measurement and setting.
4. Choose **Overview > More detail > Open full report** to see all the pages. The app needs OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs.

![The Overview page for the demo. Your right foot lost tracking for 4 seconds, with the foot marked on a figure](images/app-overview.png)

*Built-in demo.*

To pick a tool, go to **Advanced > Replay settings > Choose replay tool...** and select `apps\lhtool.exe`. Walkthrough remembers it in `%LOCALAPPDATA%\Walkthrough\settings.json`. To go back to automatic selection, choose **Search for lhtool automatically**.

**Replay settings** shows the tool version and whether it matches your openhouse driver. The automatic choice can change when you open a [zip with a version](recordings-and-replay.md#how-walkthrough-picks-a-replay-tool). You can also choose a scratch folder or a reflections file here. Walkthrough remembers both in the same `settings.json`, and also the library folder you choose in **Compare sessions**. If one of them is not there at the next start, the status line says so and what to do. Only files and folders on a local disk are remembered. While IDs are hidden, Walkthrough does not remember a new scratch folder or reflections file, but it still remembers the replay tool you choose.

Two more things in **Replay settings**:

- **Hide device IDs and locations** is for streaming or sharing your screen. The app closes the open report and starts again with aliases instead of device IDs, and without file locations. Room layouts and movement stay visible, and Windows file pickers and folders you open can still show paths. So can a report window: a report you open from the app opens in Microsoft Edge from its folder on this PC, and the address bar can show that folder, which includes your Windows account name. Keep report windows out of what you share. It is the same as starting the app with `--anonymize`. It turns off again when you close Walkthrough.
- **Storage** shows how much space your recordings, reports and saved analyses take. It only looks, it deletes nothing.

If a recording came without its own room map, Walkthrough uses your current one and says so on **Overview**. If you still have the map from that day, choose **Choose the original room map** there to replay with it.

**Room map** has a **Room origin** section under **More detail**. openhouse measures every position in your room from one base station, the origin. It is the station the room was first learned from, not a setting. The section names that station by its channel, says whether this recording saw it, whether the replay and your session used a saved room or made a new one, and how many saved rooms your room map holds. When something is worth checking, for example the origin was not seen or openhouse made a new room beside a saved one, it says so there, on the Room map card and on **Overview**, with what to do next. A field reads "Can't tell" when the recording and its logs do not say. The station table marks the origin in its **Role** column. **What is the origin?** in the same section explains why openhouse lists the origin with 0.0 mm and 1 keyframe: these are fixed values, not measurements. Walkthrough names Reset room only where it can help, for example when you no longer use the origin station and your floor or play space is wrong. Save a bug report in openhouse first (**Save last 5 minutes**): it keeps a copy of your room map. Reset room forgets every saved room and picks a new origin, and you may have to set up your play space and any headset calibration again.

**Did a base station get bumped?** Open your own recording and choose **Room map > Did a station move?**. It checks whether a base station was bumped or remounted since the room map was saved. It replays up to 10 minutes of the recording once more without the map, then lists each station that moved about 1.5 cm or turned about 1.5 degrees or more. It needs at least three stations that your trackers saw while you moved around. With exactly three, it can see that one station does not fit the other two, from about 3 cm or 3 degrees, but not which of them moved: it says so and names no station as moved. Record with more stations on to find out. With four or more, it names a station as moved only when more than half of the stations still agree with each other; otherwise it says that the stations disagree. If most of your stations moved together, it names the ones that stayed. The origin of the saved room is marked, and when this recording did not see that station, the check says that it could not be checked.

You will not see the button in the demo, or while **Hide device IDs and locations** is on. The check needs lhtool 1.0.3 or newer: if Walkthrough asks for it, extract a newer openhouse release. Under **More detail** the same check is the button **Check for moved stations**, and **Check again** once it has run.

**Trackers > More detail > Health** shows whether one tracker differs from your others, and how to test whether the trouble is the tracker or where you wear it. With four or more VIVE Tracker 3.0 it compares the sensor layout stored in each. Other models are not judged yet. Time without tracking, jumps and radio are listed beside it as context, because they depend on the body part. See [Is one tracker different from the rest?](diagnostics.md#is-one-tracker-different-from-the-rest)

## Start it from the Start menu

Choose **About > Create Start menu shortcut** and confirm with **Create shortcut**. From then on, open the Start menu and type `Walkthrough`. The shortcut starts the app without a console window. It starts the copy of Walkthrough that made it, so keep that folder.

On Windows, the window and taskbar button use Walkthrough's own icon. Pin the app from the Start menu shortcut to keep that icon.

Walkthrough never replaces an existing `Walkthrough` shortcut and never writes through a linked folder. After an update the old shortcut still starts the old version. When Walkthrough says a shortcut is already there, choose **Open Start menu folder**, delete the old `Walkthrough` there and create the shortcut again. If you pinned the old one to the taskbar, unpin it and pin the new one. [Update to a newer version](../README.md#update-to-a-newer-version) has every step.

**About** also shows which version you are running.

## If something goes wrong

If a desktop package is missing, repeat the install command above with the same Python you use to start Walkthrough. If Edge is missing, open `%LOCALAPPDATA%\Walkthrough\Reports` in File Explorer. Open the newest session or demo folder, then open `report\index.html` in your browser.

Check the status line in the desktop app. On a paused tab, choose **Retry** or **Details**. You can also choose **Open details folder** in **About**. Walkthrough saves details in `%LOCALAPPDATA%\Walkthrough\logs\details.log`. If the app closed unexpectedly, also check `details-fatal.log` in the same folder. If saving failed, the closing message says so and there may be no new entry. The logs write your user folder, the Walkthrough folder and the Python folder as `<home>`, `<walkthrough>` and `<python>`, and use UTC time. While **Hide device IDs and locations** is on, an entry keeps only the kind of error and the place in the code, not its message. This includes the live overlay's entries. Still read the logs before attaching them to an issue: with IDs shown, a message can name a device ID or a file outside your user folder. Files in that folder whose names start with `errors` were written by beta 11 or earlier. They are not cleaned and can hold your user name and device IDs, so do not attach them to an issue.
