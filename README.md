# Walkthrough

> **AI-assisted:** built with help from AI coding tools.

## I have an openhouse report zip

Use Walkthrough on Windows 10 or 11 to see which device lost tracking, when it happened and what to try next. Report analysis runs locally without telemetry and is independent of [openhouse](https://github.com/YusufOzmen01/openhouse).

If something just went wrong, choose **Save last 5 minutes** in the openhouse overlay now. Note the time, body part and movement. For a planned test, start **Record Session** beforehand. Find the finished report in `Documents\openhouse reports`.

### Which three zips do I need?

| File | What to do |
| --- | --- |
| Your report, for example `openhouse-report-20000101-120000-12345.zip` | Leave it zipped. It needs one [recording with a supported name](#use-your-own-session) under `recording/` and a room map at `config/roommap.json`. |
| Walkthrough source, for example `walkthrough-main.zip` | On this repository's main page choose **Code > Download ZIP**, then **Extract All**. Find the folder containing `pyproject.toml`. |
| [openhouse Windows release](https://github.com/YusufOzmen01/openhouse/releases) such as `openhouse-windows-x64.zip` | Extract it separately. Find `apps\lhtool.exe`. The installer leaves it out. Use a release at least as new as the recording. |

### Run one report

1. **Exit SteamVR.** In File Explorer, open the Walkthrough folder containing `pyproject.toml`. Type `powershell` in the address bar and press Enter.
2. Run `python --version`. The command line works with Python 3.10 or later. For the [desktop app](#desktop-app-optional), we recommend **64-bit Python 3.12**. Versions 3.10 to 3.12 work on 64-bit Windows.
3. If `python` opens the Microsoft Store or is missing, try `py --version` and use `py` in place of `python` below. If neither works, get the [Windows installer](https://www.python.org/downloads/windows/), tick **Add python.exe to PATH** and reopen PowerShell. For the command line, run `python -m pip install numpy` once.
4. Replace the two example paths below with the full paths to the closed report and the extracted tool. Choose a new output name each time. Run this one command in PowerShell.

```powershell
python -m walkthrough run "path\to\openhouse-report.zip" --lhtool "path\to\apps\lhtool.exe" --out check-01 --open-index
```

Run the examples from the folder with `pyproject.toml`. With just NumPy installed, use `python -m walkthrough`. Installing the project with `python -m pip install .` or an optional extra also creates the shorter `walkthrough` command.

PowerShell shows progress. Walkthrough checks the zip, replay tool, SteamVR, free space and whether it can read the room map. It cannot tell whether a room map matches the recording. A report zip carries its own.

Your browser opens `check-01\index.html`. Read the headline first. Open **Tracker placement** to compare the guesses with where you wore each tracker. For more evidence, expand **Details** and choose **Show what happened** on the row you want. The files stay on your PC. [Review privacy before sharing](#before-you-share-a-report).

**Stuck? [Ask an AI tool with these prompts](docs/ai-prompts.md).** Start with P09 and a reviewed summary. Keep the zip private.

## Try the synthetic demo

**[Open the live demo](https://nexrushvr.github.io/walkthrough/)** to spin the 3D room around and look through the reports in your browser.

![3D view of the synthetic demo session with device paths, base-station coverage, a possible blocker and an area with higher wireless loss](docs/images/hero.png)

*Built-in demo. The room and the session are synthetic.*

With the Walkthrough source, Python and NumPy set up as above, try the local demo without a recording, headset or replay tool.

```powershell
python -m walkthrough demo --out demo-report --open-index
```

In the five-minute demo, Tracker 11 on the right foot loses tracking for four seconds at 120 seconds. The loss row shows 451 recorded sweeps in complete bins. Compare Tracker 10 on the left foot in **Laser planes**. Only the right foot shows a split on channel 1. Both observations are planted. The split alone cannot explain the loss. The wireless map uses the full simulated route, including the gap in the replay path.

## Connect an AI client

From the source folder containing `pyproject.toml`, run `python -m pip install ".[mcp]"`.
Then start `python -m walkthrough mcp` through your stdio client.
The optional server offers offline reports, comparisons and the 21 analysis prompts. It runs without a local model.
Results hide identifiers by default. Your client may send them to its model provider.
See [MCP setup, allowed folders and privacy](docs/mcp.md).

## Keep and compare sessions

Choose **Home > Did my change help?** and then **Add open recording to library**. Change one thing, repeat the routine for the same length of time and add the second recording. Choose **Use as Before** and **Use as After**, check both placements and select **Confirm pair and compare**. [Compare sessions](docs/sessions.md) explains when the measurements are comparable.

You can also catalog a closed recording or zip from PowerShell without replaying it.

Keep `library\sessions.json` private. It contains local paths and recording hashes. Give the catalog its own folder away from reports, scratch and recordings. These examples use a folder called `library`.

```powershell
python -m walkthrough catalog add captures\baseline.zip --report check-01 --catalog library
python -m walkthrough catalog list --catalog library
python -m walkthrough compare check-01 check-02 --confirm-role "left foot" --out foot-check --anonymize
```

Confirm the role only after checking what you wore in both sessions. Open `foot-check\compare.html` for the change from the first recording to the second. The [sessions guide](docs/sessions.md) covers explicit device pairs, room changes, unavailable links and read-only disk inventory.

## Make a tracking video (beta)

Put your VRChat footage above an animated view of your room, trackers and base stations. On Windows 11, start **Record Session** in openhouse before you start OBS. Keep the original filenames, save a report zip that includes the take, then exit SteamVR.

Follow the [setup and filming guide](docs/video.md) for the video extra, FFmpeg and Edge. Try a ten-second preview first.

```powershell
python -m walkthrough video "2026-01-01 15-30-00.mp4" --recording "session.zip" --lhtool "openhouse\apps\lhtool.exe" --preview
```

For a fixed camera, add `--style overlay --guided` to [draw tracking over the footage](docs/video.md#guided-overlay-beta).

Do not edit or re-record input files during an export. Walkthrough checks for changes at the end but cannot catch every edit.

Check the motion and listen for voices before sharing. Remove `--preview` for the full vertical 4K video, H.264 copy and check JPG. Keep the raw recording private.

## Live overlay for OBS (beta)

Show your trackers and base stations over your stream or recording. In the [desktop app](#desktop-app-optional), choose **Live overlay**. Try **Start demo** without trackers, or start SteamVR with openhouse and choose **Start (live)**. [Add the Browser source to OBS step by step](docs/live-overlay.md).

After updating, click the Browser source's Refresh button once in OBS.

**Find body parts from how trackers are worn** starts on. Face forward with your feet apart and a controller out to each side. Move your head slightly. If the names look wrong, turn the option off and back on. Lift each foot to check. Leaving it off relies on correct SteamVR roles. Use `walkthrough live --no-detect` for one run.

Use **Motion** to adjust the delay while the overlay runs. **Balanced** (the default) adds 26 ms. **Fast** adds no delay but can look jittery. **Smooth** gives the steadiest picture and runs about 50 ms behind. Walkthrough remembers your choice. For one command, override it with `walkthrough live --knees fast`, `--knees balanced` or `--knees smooth`.

## Radio history (beta)

Which Doorman receiver channels lose tracker updates, and at what time of day? openhouse keeps only its last two driver logs, so Walkthrough saves every Doorman channel, link, sync and repeater reading it sees into its own history, `%LOCALAPPDATA%\Walkthrough\radio\history.jsonl`. The desktop app does this each time it starts. Open Walkthrough at least every other SteamVR session, or turn on **Watch while playing**, to keep the history complete.

In the [desktop app](#desktop-app-optional), open **Advanced > Radio history** or **Wireless > More detail > History**. Check channel loss by hour and compare day and evening coverage for each receiver. With enough data, Walkthrough suggests a channel split for each period.

Choose **Import logs, scans or bug reports** to add saved `openhouse.txt` logs, bug-report zips, watch files or all-channel scan JSONL files. A reading seen twice counts once. You can set the days shown, timeline bins, day and evening start times, receivers, excluded channels, settings file and watch options. The startup update runs in the background.

You can also drop a scan JSONL file onto the app. Open **Ambient noise, all channels** and choose the **Scanning receiver**. Each cell shows how far that channel's median reading moved from the receiver's usual level across the chart. Blank columns mean no scans. A missed reply gives no evidence of a quiet channel. Scan rows need a date and an explicit time of day.

To check a receiver's response, keep it still and choose the expected channel centres in MHz before starting a scan with your scan tool. Use a nearby 2.4 GHz source on a fixed channel. Record six local times in order as you start with the source off, turn it on with traffic, turn it off, turn it on again, turn it off again and finish. Allow at least three scans per phase.

Import the file in the private app and expand **Check the scan readings**. Enter **Start date** (`YYYY-MM-DD`), **Local times** (six space-separated `HH:MM:SS` values) and **Expected MHz** (space-separated), then choose **Run scan check**. Each selected channel's median must rise at least 6 dB in both on phases compared with both adjacent off phases. A pass checks response only. It does not calibrate absolute power. Walkthrough saves the last complete result privately per receiver. Insufficient coverage leaves that result unchanged.

The same controls are available on the command line. Replace the example file, receiver, date, times and channels with your own.

```powershell
python -m walkthrough radio report --out radio-page  # update the history from openhouse's logs, then write the page
python -m walkthrough radio import openhouse-report-20000101-120000-12345.zip  # add saved logs, bug reports or watch files
python -m walkthrough radio import --scan scan.jsonl
python -m walkthrough radio check --dongle OHDG-00000000 --date 2024-04-03 --times 11:00:00 11:01:00 11:02:00 11:03:00 11:04:00 11:05:00 --channels 2414 2419
python -m walkthrough radio report --out checked-radio-page  # include the saved scan check
python -m walkthrough radio suggest  # day and evening channel split, or why there is not enough data yet
python -m walkthrough radio watch  # save new readings until Ctrl+C
python -m walkthrough radio clear --yes  # remove the history and scan checks
```

The history and the split settings contain receiver serials: keep them private. With `--anonymize` (or `py -3.12 -m walkthrough.app --anonymize`) pages and messages show receiver aliases and numbered days (day 1, day 2, each split into day and evening) instead of serials, dates and times, and the settings to paste are withheld. Logs from older or stock openhouse have no channel rows; the page says so. Loss is a proxy: these logs cannot identify the cause, and a suggested split is not a measurement of the new split. The history is kept below 32 MB (about two months of daily play with three receivers) and 400 days, oldest readings first. Logs larger than 32 MB, also inside a bug-report zip, are read from their newest part; Walkthrough unpacks at most 256 MB from one bug-report zip. Walkthrough reads openhouse's logs folder even when you moved it to another drive with a junction, and only ever reads there; its own radio folder must be a plain folder, never a link. A damaged history is left unchanged until you clear it.

## Real examples

- **[A dance, replayed](docs/dance-example.md):** a VRChat dance with its tracking, the recording to download, and how the video and tracking were lined up. [Watch the video on X](https://x.com/i/status/2131858299486380403).
- **[A five-minute session](https://github.com/NexRushVr/walkthrough/releases/tag/example-session-1):** full-body play in a room with seven base stations.

## Diagnose a session

- Start with the report headline or the desktop **Overview**. Choose **Show on timeline** to find the moment. Check the evidence before trying the suggested test.
- [Read the diagnostics](docs/diagnostics.md) for motion gaps, laser timing, rejected light and tracking losses. The recording and the live log use separate clocks.
- [Compare stock and openhouse](docs/ab-test.md) using matched live pose measurements.
- [Prompts for AI tools](docs/ai-prompts.md) covers session search, diagnosis, sharing and specialist checks. Try P09 for a loss or P10 for a possible plane split.

## Reopen a recording

Choose **Advanced > Replay settings > Use saved analysis** to reuse an offline replay. Walkthrough checks the
recording and room map contents, the replay tool and options, the analysis version and the
anonymization setting. It rebuilds the pages with your current logs, reflections and Timeline
buffers. A missing or damaged entry triggers a fresh run.

The private store in `%LOCALAPPDATA%\Walkthrough\Analyses` can contain device names, room maps,
motion traces and replay events **even for anonymous reports**. Keep it private. Walkthrough
removes the oldest entries first to stay within 4 GiB. **Clear saved analyses** removes saved
entries and keeps your recordings and published reports. Choose output folders outside the
store and its parents, even when reuse is off. Walkthrough skips saving if a report or
export already contains the store location.

Choose **Re-run from scratch** to skip reading and saving. The desktop app remembers this
choice until you select **Use saved analysis** again. On the command line, pass
`--no-cache` to `run`, `trim`, `video`, `demo`, `compare` or `mcp`. With `compare --anonymize`,
Walkthrough always bypasses saved analyses and pairs devices privately in temporary reports.
`--keep-scratch` always runs a fresh replay so you get its working files and logs.

## Trim to the interesting part

Open **Timeline** to find tracking losses, fast movement and long stretches you can skip. In the
desktop app, open **More detail** and expand **Details** to adjust **Seconds to include before** and
**Seconds to include after**.
Choose **Trim this clip**. Or use the clip number
from the report or a range in seconds from the start of the recording.

```text
python -m walkthrough trim report.zip --clip 1 --out problem.zip
python -m walkthrough trim report.zip --from 45 --to 75 --pre-roll 15 --out movement.zip
python -m walkthrough trim report.zip --active-only --out active-clips
```

Each zip is a **private recording**. Walkthrough checks the whole selected range
and adds earlier data for replay warm-up as needed, up to the recording start.
Walkthrough can reuse the original session trace. It checks each physical cut against that
reference, reusing a previous cut replay only for matching input and options. Video previews
and exports from the same footage share one unsmoothed replay window across cuts. Changing
the solver window or smoothing requires a separate replay.
See [Timeline and trim](docs/timeline-and-trim.md) for the thresholds, buffer options,
what to do if parity fails and how to make a separate anonymized report.

## Use your own session

Walkthrough also writes JSON for body roles (`body_roles.json`), wireless loss (`loss_map.json`), base-station coverage (`occlusion_map.json`), laser planes (`light_planes.json`), tracking diagnostics (`driver_log.json`), activity (`timeline.json`) and the body-part map (`role_map.json`).

Choose the input that matches your files.

- Open a bug-report zip. It holds both the recording and its room map.
- Open a single `.lhraw` or `.lhraw.gz` recording. Use `--room` to select the matching map. Without that option or a map beside the recording, Walkthrough uses your current saved room map and shows a warning. If you ran room setup again after recording, the positions in the report may not match the original room.
- In the desktop app, drop a recording and its matching `roommap.json` together.

**Inside the zip**, Walkthrough needs one `.lhraw` or `.lhraw.gz` file directly in `recording/`, for example `recording/turn-1.lhraw`.

- Use only A-Z, a-z, 0-9, hyphens, underscores and dots. No spaces or accents.
- Avoid a leading dot and reserved Windows names such as `CON`, `NUL` or `COM1`.
- The outer zip name and its folder can contain spaces and accented letters.

If the zip has no room map, export a new report with its saved map. If it has several recordings, extract the one you want and its matching `roommap.json`. Drop both into the app together.

When `run` or `video` uses your saved room, Walkthrough compares its last write time with the recording's. If the room file is newer, replay continues with this warning.

> Your saved room file is newer than this recording. If you moved a base station since then, its position in this report may be wrong.

Use the matching room map or the original bug-report zip when you can.

The desktop file picker starts in `Documents\openhouse reports` when that folder exists. Walkthrough can find `lhtool.exe` in Downloads even when Windows **Extract All** puts the release in a folder inside another folder.

By default, the command creates the report folder in the folder you run it from. Use `--out` to put it elsewhere. Replay needs about 2.2 GB of temporary disk space per recorded hour, plus space for input copies.

Preflight reads the release's `BUILD.json` beside the executable or above its `apps` folder, or `VERSION.txt` in the same folders when `BUILD.json` is missing or unreadable, and the zip's `info.txt`. It never starts a tool to learn its version. A build from modified sources (a version ending in `-dirty`) is shown as `modified`, for example `lhtool 1.2.3 (1a2b3c4, modified)`.

### How Walkthrough picks a replay tool

If you leave out `--lhtool`, Walkthrough checks `OPENHOUSE_HOME`, the install folders, `PATH` and extracted releases in Downloads. It checks newer Downloads folders first.

**Zip with a version in `info.txt`.** Reports and video exports both prefer an exact version and build match. If none matches, Walkthrough tries these groups in order.

1. Tools at least as new as the recording, newest unmodified build first, then modified builds from newest to oldest.
2. Tools with an unknown version, in search order.
3. Older tools, newest first. If every tool is older, automatic report replay stops. Video can still try the older tool.

**Loose recording or zip without a version.** For both reports and video, Walkthrough uses your [openhouse driver](#side-loaded-openhouse-builds) as a guess. This also applies when you drop a recording and map together. A tool from that exact driver build goes first. A version alone, without a build hash, cannot establish a match.

If there's no match, replay continues. Walkthrough uses this order for the remaining tools or when it finds no openhouse driver.

1. Tools in `OPENHOUSE_HOME`, the openhouse install folders and on `PATH`, in search order.
2. Extracted releases in Downloads with a readable version, newest first.
3. Other extracted releases in Downloads, newest folder first.

If you see *This lhtool (X) is older than the recording (Y)* before a report, try a newer tool. To try the older one anyway, select it with `--lhtool` or **Advanced > Replay settings > Choose replay tool...**. Report replay warns you and continues with a selected or remembered tool. To use an alternative named in the warning, omit `--lhtool` or choose **Search for lhtool automatically**.

Different build hashes alone cannot tell which tool is newer. Missing metadata appears as unknown. If you see **Cannot open capture**, the message names the lhtool version that was used. Extract a matching or newer [Windows release](https://github.com/YusufOzmen01/openhouse/releases) and select its tool.

### Side-loaded openhouse builds

If you build openhouse yourself and copy `driver_lighthouse.dll` into `SteamVR\drivers\lighthouse\bin\win64`, the `lhtool.exe` built with it stays in your build folder, where Walkthrough does not look. Keep that `lhtool.exe` and its version file together in one folder and set `OPENHOUSE_HOME` to it. Walkthrough checks that folder first.

```text
<your folder>\apps\lhtool.exe
<your folder>\BUILD.json     {"version": "1.0.5-abcdef0"}  or
<your folder>\VERSION.txt    1.0.5-abcdef0
```

`BUILD.json` or `VERSION.txt` may also sit in `apps` beside the tool. Copy the `VERSION.txt` from the same build. A build from modified sources ends in `-dirty`, and only a tool of the same build counts as a match. Without a version file, a tool in `OPENHOUSE_HOME`, an install folder or on `PATH` keeps its place in the search, but Walkthrough cannot tell whether it matches your driver and says so: add the version file to make it a match.

Walkthrough reads the driver's build without starting or loading it. It finds SteamVR through `%LOCALAPPDATA%\openvr\openvrpaths.vrpath` (the first `runtime` folder with a lighthouse driver, plus any `external_drivers` folder with one), or through the default Steam folder when that file is missing. In the driver it reads only the `openhouse-version:<version>;` marker that openhouse writes for its installer. Other version-like text in the file belongs to bundled libraries and is ignored. SteamVR's own driver, openhouse drivers older than 1.0.4, stamps that are not a plain version (such as `-local` or `-rc1` builds), network or relative paths, and drivers that name more than one build are treated as "no openhouse driver", and the order above applies. Links inside the SteamVR folder or at the driver file are refused; a linked SteamVR or `openvr` folder on a local disk is followed.

The command line and **Advanced > Replay settings** show your driver's version and whether the replay tool is from that build. If none matches, you may see this message.

> Your SteamVR driver is 1.0.5 (abcdef0). No lhtool.exe from that build was found. Select the lhtool.exe built with it, or set OPENHOUSE_HOME to a folder that has apps\lhtool.exe and the BUILD.json or VERSION.txt from that build.

With `--anonymize`, these messages show versions only, without build hashes or paths.

### lhtool not found

The openhouse installer may not include `lhtool.exe`. Extract the Windows zip from the [openhouse releases](https://github.com/YusufOzmen01/openhouse/releases). Point `--lhtool` to the file inside its `apps` folder, for example `--lhtool "openhouse\apps\lhtool.exe"`. This also lets you pick a newer tool if the one Walkthrough found cannot read your recording.

## What the pages show

| Page | Question it helps with | Evidence |
| --- | --- | --- |
| Timeline | Where did tracking fail or movement speed up? | One-second motion bands, recording-clock evidence and ranked clips. |
| Tracker placement | Which tracker was on which body part? | Check estimated roles against what you wore. You can confirm a placement privately in the app. |
| Wireless details | Which device lost motion samples, when, and where in the room? | Gaps in each device's own clock, plus receiver link logs when available. The map covers only gaps of 0.2 seconds or less with a known position. Receiver direction and high-loss areas are estimates and do not identify a cause. |
| Base-station coverage | Which station reached each device, and what might be in the way? | Recorded light hits. Shadows and blockers are modeled for Lighthouse 2.0 stations. |
| Laser planes | Do both laser planes appear in the same half turn? | Recorded Lighthouse 2.0 hits grouped by sensor and sweep. |
| Driver log and tracking interruptions | Which base had rejected light, and how long was tracking lost? | Replay states and events, plus `logs/openhouse.txt` for the current session and lighthouse lines in `steamvr/vrserver.previous.txt` for the previous session. |
| Body-part map | Where did each body part spend time, have fewer than two bases, or start losing tracking? | Top-down 0.25 m cells per guessed role: seconds with a known position, seconds with fewer than two contributing bases, and replay tracking-loss starts at the last known position. Unvisited cells are unknown. Both totals are reconciled on the page. |
| 3D room viewer | Where do paths, coverage, and loss line up? | Replayed paths, base-station coverage and wireless loss in one view. Needs WebGL 2. |

openhouse reconstructs the device positions during replay. Short sessions and parts of the room you did not visit leave gaps.

## Before you share a report

With `run --anonymize`, Walkthrough replaces device, base station and receiver IDs with labels and removes the recording name, calendar dates and wall-clock times. **Reports still show elapsed time, hardware models, room geometry and motion, so review them before sharing.**

## Options

- `--lhtool PATH` picks the replay tool. Without it, reports and video [prefer an exact build match](#how-walkthrough-picks-a-replay-tool) for a versioned zip. Only recordings without a version use the driver as a guess.
- `--out DIR` sets the report folder. The default for `run` is `<capture-name>-walkthrough`. With `--anonymize`, the default is `walkthrough-` followed by a random suffix. Choose a new folder outside your private library for each report.
- `--room PATH` selects a matching map for a loose recording. Zips always use their embedded map.
- `--scratch-dir DIR` puts temporary copies and replay output on a local drive with enough space. Walkthrough makes its temporary folders private to your account and removes them without following links or junctions. A link found there is removed as a link only. Anything it cannot remove, such as a file another program holds open, stays in place. Either way the run still succeeds, with a note on standard error, or in the desktop app's status line.
- `--open-index` opens the finished local report in your default browser on Windows.
- `--keep-scratch` keeps the recording copy, replay trace, and cache in the temporary folder for debugging. Keep those files private.
- `--reflections JSON` shows a precomputed reflections layer in the 3D room. Walkthrough does not include the analyzer that makes one.

### Replay speed

On Windows, `run`, `trim`, `video` and `compare` accept `--replay-priority`.
Comparisons replay only the recordings that lack a linked report. The desktop app remembers
**Advanced > Replay settings > Replay speed** in `settings.json` for reports and trims.

| Replay speed | Windows priority | When to use it |
|---|---|---|
| `background` | Below Normal | Give other apps first use of the CPU. |
| `normal` (default) | Normal | Share CPU time with other apps at normal priority. |
| `fast` | Above Normal | Give replay priority when the CPU is busy. |

The setting affects scheduling. Recording timestamps and video playback speed stay the same.
Walkthrough requests eight room solver threads for offline replay. Set `LH_SOLVER_THREADS`
before starting Walkthrough to use your own thread count at any priority. Changing the speed
or thread count still allows reuse of a saved analysis.

## Desktop app (optional)

We recommend **64-bit Python 3.12** for the desktop app. Python 3.10 to 3.12 work with the 64-bit Windows app packages.

Open PowerShell in the folder with `pyproject.toml`. Run the first command once, then use the second to start the app.

```powershell
py -3.12 -m pip install ".[app]"
py -3.12 -m walkthrough.app
```

For Python 3.10 or 3.11, replace `-3.12` in both commands with your version. If `py` is missing and `python` starts the right version, replace `py -3.12` with `python` in both. Add `--anonymize` to the start command to replace identifiers in reports and hide paths in messages.

1. Choose **Home > Open recording** for your zip. **Try the demo** is beside it and needs no headset or replay tool.
2. After replay, read the main finding at the top of **Home**. The opening buttons get smaller so you can see your results.
3. Choose a card to see one answer, one picture and one next step. Open **More detail** for every measurement and setting.
4. Choose **Overview > More detail > Open full report** to see all the pages. The app needs OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs.

![The Overview page for the demo. Your right foot lost tracking for 4 seconds, with the foot marked on a figure](docs/images/app-overview.png)

*Built-in demo.*

To pick a tool, go to **Advanced > Replay settings > Choose replay tool...** and select `apps\lhtool.exe`. Walkthrough remembers it in `%LOCALAPPDATA%\Walkthrough\settings.json`. To go back to automatic selection, choose **Search for lhtool automatically**.

**Replay settings** shows the tool version and whether it matches your openhouse driver. The automatic choice can change when you open a [zip with a version](#how-walkthrough-picks-a-replay-tool). You can also choose a scratch folder or a reflections file here.

On Windows, the window and taskbar button use Walkthrough's own icon. To pin it with that icon, choose **About** > **Create Start menu shortcut** and confirm. The shortcut starts the app without a console window. Walkthrough never replaces an existing `Walkthrough.lnk` and never writes through a linked folder; delete an old shortcut first to make a new one. To rebuild the icon from its source, run `python -m walkthrough.app.make_icon` (needs Pillow).

### If something goes wrong

If a desktop package is missing, repeat the install command above with the same Python you use to start Walkthrough. If Edge is missing, open `%LOCALAPPDATA%\Walkthrough\Reports` in File Explorer. Open the newest session or demo folder, then open `report\index.html` in your browser.

Check the status line in the desktop app. On a paused tab, choose **Retry** or **Details**. You can also choose **Open details folder** in **About**. Walkthrough saves details in `%LOCALAPPDATA%\Walkthrough\logs\errors.log`. If the app closed unexpectedly, also check `errors-fatal.log` in the same folder. If saving failed, the closing message says so and there may be no new entry. Read the logs for anything private, even in anonymous mode, before attaching them to an issue.

## Demo pages

| [Tracker placement](docs/images/body-roles.png) | [Wireless details](docs/images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](docs/images/body-roles.png) | ![Wireless loss for the synthetic session](docs/images/wireless-loss.png) |
| **[Base-station coverage](docs/images/base-station-coverage.png)** | **[3D room viewer](docs/images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](docs/images/base-station-coverage.png) | ![3D paths, optical shadows and radio loss in the synthetic room](docs/images/room-3d.png) |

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

- Add a [live tracking panel to OBS](docs/live-overlay.md) in the new **Live overlay** tab. Turn it for sideways cameras and hide base stations you have not seen this session.
- Pick an `lhtool.exe` at least as new as the recording when several are found, name the version used in every check and failure, and remember the tool you choose in the app. Versions ending in `-dirty` are read as modified builds.
- Keep console windows hidden when the desktop app runs lhtool and other tools.
- Make temporary folders private to your account and remove them without following links or junctions.

## Beta 3 (0.2.0b3)

- Video exports check for changes to input files before saving the results.
- The overlay guide saves marks in one step. If another tab saved newer marks, choose **Reload** to see them.
- Walkthrough keeps raw lhtool output out of error messages. If lhtool reports it cannot open the capture, Walkthrough suggests a newer version. Use `--keep-scratch` to retain the private logs.
- Replay warns you if your saved room file is newer than the recording.

## Feedback

Open an issue with your openhouse version, what you opened (zip or raw recording), and the first error or unclear result. Please leave device serials, room maps, and recordings out of public issues.
