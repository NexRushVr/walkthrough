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

**Replay settings** shows the tool version and whether it matches your openhouse driver. The automatic choice can change when you open a [zip with a version](recordings-and-replay.md#how-walkthrough-picks-a-replay-tool). You can also choose a scratch folder or a reflections file here.

Two more things in **Replay settings**:

- **Hide device IDs and locations** is for streaming or sharing your screen. The app closes the open report and starts again with aliases instead of device IDs, and without file locations. Room layouts and movement stay visible, and Windows file pickers can still show paths. It is the same as starting the app with `--anonymize`. It turns off again when you close Walkthrough.
- **Storage** shows how much space your recordings, reports and saved analyses take. It only looks, it deletes nothing.

If a recording came without its own room map, Walkthrough uses your current one and says so on **Overview**. If you still have the map from that day, choose **Choose the original room map** there to replay with it.

**Room map > Did a station move?** checks whether a base station was bumped or remounted since the room map was saved. It replays up to 10 minutes of the recording once more without the map, then lists each station that moved about 1.5 cm or turned about 1.5 degrees or more. It needs at least three stations that your trackers saw while you moved around. With exactly three, a station has to be about 3 cm or 3 degrees off before it counts. If most of your stations moved together, it names the ones that stayed.

On Windows, the window and taskbar button use Walkthrough's own icon. To pin it with that icon, choose **About** > **Create Start menu shortcut** and confirm. The shortcut starts the app without a console window. Walkthrough never replaces an existing `Walkthrough.lnk` and never writes through a linked folder; delete an old shortcut first to make a new one. To rebuild the icon from its source, run `python -m walkthrough.app.make_icon` (needs Pillow).

## If something goes wrong

If a desktop package is missing, repeat the install command above with the same Python you use to start Walkthrough. If Edge is missing, open `%LOCALAPPDATA%\Walkthrough\Reports` in File Explorer. Open the newest session or demo folder, then open `report\index.html` in your browser.

Check the status line in the desktop app. On a paused tab, choose **Retry** or **Details**. You can also choose **Open details folder** in **About**. Walkthrough saves details in `%LOCALAPPDATA%\Walkthrough\logs\errors.log`. If the app closed unexpectedly, also check `errors-fatal.log` in the same folder. If saving failed, the closing message says so and there may be no new entry. Read the logs for anything private, even in anonymous mode, before attaching them to an issue.
