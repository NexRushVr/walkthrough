# Run a report from the command line

Prefer buttons? Use the [desktop app](desktop-app.md).

## I have an openhouse report zip

Use Walkthrough on Windows 10 or 11 to see which device lost tracking, when it happened and what to try next. Report analysis runs locally without telemetry and is independent of [openhouse](https://github.com/YusufOzmen01/openhouse).

If something just went wrong, choose **Save last 5 minutes** in the openhouse overlay now. Note the time, body part and movement. For a planned test, choose **Record session** beforehand and **Stop recording** afterwards. Find the finished report in `Documents\openhouse reports`.

### Which three zips do I need?

| File | What to do |
| --- | --- |
| Your report, for example `openhouse-report-20000101-120000-12345.zip` | Leave it zipped. It needs one [recording with a supported name](recordings-and-replay.md#use-your-own-session) under `recording/` and a room map at `config/roommap.json`. |
| Walkthrough, [walkthrough-0.2.0-beta.13.zip](https://github.com/NexRushVr/walkthrough/releases/download/v0.2.0-beta.13/walkthrough-0.2.0-beta.13.zip) | Right-click it and choose **Extract All**. Find the folder containing `pyproject.toml`. |
| [openhouse Windows release](https://github.com/YusufOzmen01/openhouse/releases) such as `openhouse-windows-x64.zip` | Extract it separately. Find `apps\lhtool.exe`. The installer leaves it out. Use a release at least as new as the recording. |

### Run one report

1. **Exit SteamVR.** In File Explorer, open the Walkthrough folder containing `pyproject.toml`. Type `powershell` in the address bar and press Enter.
2. Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead. Then skip step 3.
3. No Python yet? Run `python --version`. The command line works with Python 3.10 or later. For the [desktop app](desktop-app.md), we recommend **64-bit Python 3.12**. Versions 3.10 to 3.12 work on 64-bit Windows. The app cannot run on 3.13 or newer yet.
   If `python` opens the Microsoft Store or is missing, try `py --version` and use `py` in place of `python` below. If neither works, get the [Windows installer](https://www.python.org/downloads/windows/), tick **Add python.exe to PATH** and reopen PowerShell. For the command line, run `python -m pip install numpy` once.
4. Replace each example path, quotes included, with the full path to the closed report and the extracted tool. In File Explorer, Shift + right-click a file and choose **Copy as path**: it adds the quotes for you. If you extracted the openhouse zip in Downloads, you can leave out `--lhtool` and Walkthrough finds it. Choose a new output name each time. Run this one command in PowerShell.

```powershell
python -m walkthrough run "path\to\openhouse-report.zip" --lhtool "path\to\apps\lhtool.exe" --out check-01 --open-index
```

Run the examples from the folder with `pyproject.toml`. With just NumPy installed, use `python -m walkthrough`. Installing the project with `python -m pip install .` or an optional extra also creates the shorter `walkthrough` command.

PowerShell shows progress. Walkthrough checks the zip, replay tool, SteamVR, free space and whether it can read the room map. It cannot tell whether a room map matches the recording. A report zip carries its own.

Your browser opens `check-01\index.html`. Read the headline first. Open **Tracker placement** to check the body parts, first the ones marked **Possibly**. For more evidence, expand **Details** and choose **Show what happened** on the row you want. The files stay on your PC. [Review privacy before sharing](reports.md#before-you-share-a-report).

**Stuck? [Ask an AI tool with these prompts](ai-prompts.md).** Start with P09 and a reviewed summary. Keep the zip private.

## Did a base station move?

```powershell
python -m walkthrough stations report.zip --lhtool "openhouse\apps\lhtool.exe"
```

This replays the start of the recording once more without its room map and lists the stations that are not where the map says. In the app it is **Room map > Did a station move?**, with your own recording. Both ways need lhtool 1.0.3 or newer.

## lhtool not found

The openhouse installer leaves out `lhtool.exe`. Extract the Windows zip from the [openhouse releases](https://github.com/YusufOzmen01/openhouse/releases). Choose **Extract All** in Downloads and keep the folder name, so Walkthrough finds it by itself. Or point `--lhtool` to the file inside its `apps` folder, for example `--lhtool "$env:USERPROFILE\Downloads\openhouse-windows-x64\openhouse-windows-x64\apps\lhtool.exe"` in PowerShell. This also lets you pick a newer tool if the one Walkthrough found cannot read your recording.

## Try the synthetic demo

With the Walkthrough source, Python and NumPy set up as above, try the local demo without a recording, headset or replay tool.

```powershell
python -m walkthrough demo --out demo-report --open-index
```

In the five-minute demo, Tracker 11 on the right foot loses tracking for four seconds at 120 seconds. The loss row shows 451 recorded sweeps in complete bins. Compare Tracker 10 on the left foot in **Laser timing**. Only the right foot shows a split on base station 1. Both were put into the demo on purpose. It also has a jump of 23 cm on the same foot at 3:12, put there on purpose too. The split alone cannot explain the loss. The wireless map uses the full simulated route, including the gap in the replay path.
