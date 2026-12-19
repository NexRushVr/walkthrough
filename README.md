# Walkthrough

> **AI-assisted:** built with help from AI coding tools.

## I have an openhouse report zip

Use Walkthrough on Windows 10 or 11 to see which device lost tracking, when it happened and what to try next. Report analysis runs locally without telemetry and is independent of [openhouse](https://github.com/YusufOzmen01/openhouse).

If something just went wrong, choose **Save last 5 minutes** in the openhouse overlay now. Note the time, body part and movement. For a planned test, start **Record Session** beforehand. Find the finished report in `Documents\openhouse reports`.

### Which three zips do I need?

| File | What to do |
| --- | --- |
| Your report, for example `openhouse-report-20000101-120000-12345.zip` | Leave it zipped. It needs one recording under `recording/` and `config/roommap.json`. |
| Walkthrough source, for example `walkthrough-main.zip` | On this repository's main page choose **Code > Download ZIP**, then **Extract All**. Find the folder containing `pyproject.toml`. |
| [openhouse Windows release](https://github.com/YusufOzmen01/openhouse/releases) such as `openhouse-windows-x64.zip` | Extract it separately. Find `apps\lhtool.exe`. The installer leaves it out. Use a release at least as new as the recording. |

### Run one report

1. **Exit SteamVR.** In File Explorer, open the Walkthrough folder containing `pyproject.toml`. Type `powershell` in the address bar and press Enter.
2. Run `python --version`. Use Python 3.10 or later. If `python` is missing or opens the Microsoft Store, try `py --version`. If that works, use `py` in place of `python` below. Otherwise, get the Windows installer from [python.org](https://www.python.org/downloads/windows/), tick **Add python.exe to PATH**, then reopen PowerShell.
3. For first-time setup run `python -m pip install numpy`. Prefer a window with buttons? See the [optional desktop app](#desktop-app-optional).
4. Replace the two example paths below with the full paths to the closed report and the extracted tool. Choose a new output name each time. Run this one command in PowerShell.

```powershell
python -m walkthrough run "path\to\openhouse-report.zip" --lhtool "path\to\apps\lhtool.exe" --out check-01 --open-index
```

Walkthrough checks the zip, the replay version, SteamVR, free space and that the room map can be read before replay. It cannot tell whether a room map matches the recording; a report zip carries its own. Progress appears in PowerShell. Your browser opens `check-01\index.html` with **What went wrong?** Select **See evidence** for the relevant row. Check a guessed role against what you wore. The files stay on your PC. [Review privacy before sharing](#before-you-share-a-report).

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
Then start `walkthrough mcp` through your stdio client.
The optional server offers offline reports, comparisons and the 21 analysis prompts. It runs without a local model.
Results hide identifiers by default. Your client may send them to its model provider.
See [MCP setup, allowed folders and privacy](docs/mcp.md).

## Keep and compare sessions

Choose **Did my change help?** on Home. Add the open recording to your private library. Change one thing, repeat the routine for the same length of time and add the second recording. Choose **Before** and **After**, check both placements and confirm the pair. [Compare sessions](docs/sessions.md) explains when the measurements are comparable.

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

## Radio over time (beta)

Which Doorman receiver channels lose tracker updates, and at what time of day? openhouse keeps only its last two driver logs, so Walkthrough saves every Doorman channel, link, sync and repeater reading it sees into its own history, `%LOCALAPPDATA%\Walkthrough\radio\history.jsonl`. The desktop app does this each time it starts. Open Walkthrough at least every other SteamVR session, or turn on **Watch while playing**, to keep the history complete.

In the [desktop app](#desktop-app-optional), open **Advanced** and choose **Radio history**. This tab shows channel loss by hour of day and as a timeline, day and evening coverage and sync health per receiver, and a day/evening channel split when there is enough data. **Import logs, scans or bug reports** adds saved `openhouse.txt` logs, bug-report zips, watch files and all-channel scan JSONL files. A reading seen twice counts once. You can set the days shown, timeline bins, day and evening start times, receivers, excluded channels, settings file and watch options. The startup update runs in the background.

You can also drop a scan JSONL file onto the app. Open **Ambient noise, all channels** and choose the **Scanning receiver**. Each cell shows how far that channel's median reading moved from the receiver's usual level across the chart. Blank columns mean no scans. A missed reply gives no evidence of a quiet channel. Scan rows need a date and an explicit time of day.

To check a receiver's response, keep it still and choose the expected channel centres in MHz before starting a scan with your scan tool. Use a nearby 2.4 GHz source on a fixed channel. Record six local times in order as you start with the source off, turn it on with traffic, turn it off, turn it on again, turn it off again and finish. Allow at least three scans per phase.

Import the file in the private app and expand **Check the scan readings**. Enter **Start date** (`YYYY-MM-DD`), **Local times** (six space-separated `HH:MM:SS` values) and **Expected MHz** (space-separated), then choose **Run scan check**. Each selected channel's median must rise at least 6 dB in both on phases compared with both adjacent off phases. A pass checks response only. It does not calibrate absolute power. Walkthrough saves the last complete result privately per receiver. Insufficient coverage leaves that result unchanged.

The same controls are available on the command line. Replace the example file, receiver, date, times and channels with your own.

```powershell
walkthrough radio report --out radio-page  # update the history from openhouse's logs, then write the page
walkthrough radio import openhouse-report-20000101-120000-12345.zip  # add saved logs, bug reports or watch files
walkthrough radio import --scan scan.jsonl
walkthrough radio check --dongle OHDG-00000000 --date 2024-04-03 --times 11:00:00 11:01:00 11:02:00 11:03:00 11:04:00 11:05:00 --channels 2414 2419
walkthrough radio report --out checked-radio-page  # include the saved scan check
walkthrough radio suggest  # day and evening channel split, or why there is not enough data yet
walkthrough radio watch  # save new readings until Ctrl+C
walkthrough radio clear --yes  # remove the history and scan checks
```

The history and the split settings contain receiver serials: keep them private. With `--anonymize` (or `walkthrough-app --anonymize`) pages and messages show receiver aliases and numbered days (day 1, day 2, each split into day and evening) instead of serials, dates and times, and the settings to paste are withheld. Logs from older or stock openhouse have no channel rows; the page says so. Loss is a proxy: these logs cannot identify the cause, and a suggested split is not a measurement of the new split. The history is kept below 32 MB (about two months of daily play with three receivers) and 400 days, oldest readings first. Logs larger than 32 MB, also inside a bug-report zip, are read from their newest part; Walkthrough unpacks at most 256 MB from one bug-report zip. Walkthrough reads openhouse's logs folder even when you moved it to another drive with a junction, and only ever reads there; its own radio folder must be a plain folder, never a link. A damaged history is left unchanged until you clear it.

## Real examples

- **[A dance, replayed](docs/dance-example.md):** a VRChat dance with its tracking, the recording to download, and how the video and tracking were lined up. [Watch the video on X](https://x.com/i/status/2131858299486380403).
- **[A five-minute session](https://github.com/NexRushVr/walkthrough/releases/tag/example-session-1):** full-body play in a room with seven base stations.

## Diagnose a session

- Start at **What went wrong?** in the index or desktop Overview. Follow the device link to check its role. Check the evidence before trying the suggested test.
- [Read the diagnostics](docs/diagnostics.md) for motion gaps, laser timing, rejected light and tracking losses. The recording and the live log use separate clocks.
- [Compare stock and openhouse](docs/ab-test.md) using matched live pose measurements.
- [Prompts for AI tools](docs/ai-prompts.md) covers session search, diagnosis, sharing and specialist checks. Try P09 for a loss or P10 for a possible plane split.

## Reopen a recording

Choose **Use saved analysis** on Overview to reuse an offline replay. Walkthrough checks the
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

Open **Timeline** to find tracking losses, fast movement and long stretches you can skip. Adjust
the lead-in and tail in the desktop app, then choose **Trim this clip**. Or use the clip number
from the report or a range in seconds from the start of the recording.

```text
walkthrough trim report.zip --clip 1 --out problem.zip
walkthrough trim report.zip --from 45 --to 75 --pre-roll 15 --out movement.zip
walkthrough trim report.zip --active-only --out active-clips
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

When `run` or `video` uses your saved room, Walkthrough compares its last write time with the recording's. If the room file is newer, replay continues with this warning.

> Your saved room file is newer than this recording. If you moved a base station since then, its position in this report may be wrong.

Use the matching room map or the original bug-report zip when you can.

The desktop file picker starts in `Documents\openhouse reports` when that folder exists. Walkthrough can find `lhtool.exe` in Downloads even when Windows **Extract All** puts the release in a folder inside another folder.

By default, the command creates the report folder in the folder you run it from. Use `--out` to put it elsewhere. Replay needs about 2.2 GB of temporary disk space per recorded hour, plus space for input copies.

Preflight reads the release's `BUILD.json` beside the executable or above its `apps` folder, or `VERSION.txt` in the same folders when `BUILD.json` is missing or unreadable, and the zip's `info.txt`. It never starts a tool to learn its version. A build from modified sources (a version ending in `-dirty`) is shown as `modified`, for example `lhtool 1.2.3 (1a2b3c4, modified)`.

Without `--lhtool`, Walkthrough reads the version of every `lhtool.exe` it finds and picks one as follows.

For a bug-report zip, whose `info.txt` names the recording's version:

1. Tools at least as new as the recording: an exact version and build match first, then unmodified builds newest first, then modified builds newest first.
2. Tools whose version cannot be read, in search order.
3. Tools known to be older, newest first. The run stops before replay only in this case, when every tool found is older.

For a loose `.lhraw`, a dropped recording and map, a zip without a version, or `walkthrough video`, none of which carry a version, Walkthrough first reads the build of your live SteamVR lighthouse driver (see [Side-loaded openhouse builds](#side-loaded-openhouse-builds)). If it is an openhouse driver, Walkthrough guesses that the recording was made with it, says so (*Your SteamVR driver is 1.0.5 (abcdef0); guessing the recording was made with it.*) and puts a tool from exactly that build (same version and build hash) first. Every other tool keeps the order below, because a version number alone cannot tell two builds apart. A driver stamp without a build hash, such as a release, never counts as a build match. A guess never stops a replay: if no tool found is from the driver's build, the run continues and tells you how to add it. The order after that tool, and without an openhouse driver, is:

1. Tools in the openhouse install folders and on `PATH`, in search order.
2. Extracted releases in Downloads with a readable version, newest first.
3. Other extracted releases in Downloads, newest folder first.

Search order is `OPENHOUSE_HOME`, the install folders, then `PATH`, then Downloads releases, newest folder first. `walkthrough video` reads the version from a bug-report zip's `info.txt` and ranks tools as preflight does, guessing from the driver only when there is none. It does not stop on an older tool.

Version checks happen before replay starts:

- **Found automatically and older than the recording:** the run stops before replay with *This lhtool (X) is older than the recording (Y)*, because every tool found is older.
- **Selected with `--lhtool` or Browse, or remembered by the app:** the run continues with the same warning, since an older tool can sometimes still read a recording. If the automatic search would use a new enough tool, or one whose version cannot be read, the warning names it. Omit `--lhtool`, or choose **Search for lhtool automatically** in the app, to use it. To try a tool that was found automatically anyway, select it with `--lhtool` or Browse.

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

The run and the app's **Overview** then show your driver's version and whether the replay tool is from that build. If none is, you see:

> Your SteamVR driver is 1.0.5 (abcdef0). No lhtool.exe from that build was found. Browse to the lhtool.exe built with it, or set OPENHOUSE_HOME to a folder that has apps\lhtool.exe and the BUILD.json or VERSION.txt from that build.

With `--anonymize`, these messages show versions only, without build hashes or paths.

### lhtool not found

The openhouse installer may not include `lhtool.exe`. Extract the Windows zip from the [openhouse releases](https://github.com/YusufOzmen01/openhouse/releases). Point `--lhtool` to the file inside its `apps` folder, for example `--lhtool "openhouse\apps\lhtool.exe"`. This also lets you pick a newer tool if the one Walkthrough found cannot read your recording.

## What the pages show

| Page | Question it helps with | Evidence |
| --- | --- | --- |
| Timeline | Where did tracking fail or movement speed up? | One-second motion bands, recording-clock evidence and ranked clips. |
| Body roles | Which tracker was on which body part? | Measured motion and replayed positions. The role and its score are estimates. |
| Wireless loss | Which device lost motion samples, when, and where in the room? | Gaps in each device's own clock, plus receiver link logs when available. The map covers only gaps of 0.2 seconds or less with a known position. Receiver direction and high-loss areas are estimates and do not identify a cause. |
| Base-station coverage | Which station reached each device, and what might be in the way? | Recorded light hits. Shadows and blockers are modeled for Lighthouse 2.0 stations. |
| Laser planes | Do both laser planes appear in the same half turn? | Recorded Lighthouse 2.0 hits grouped by sensor and sweep. |
| Driver log and tracking losses | Which base had rejected light, and how long was tracking lost? | Replay states and events, plus `logs/openhouse.txt` for the current session and lighthouse lines in `steamvr/vrserver.previous.txt` for the previous session. |
| Body-part map | Where did each body part spend time, have fewer than two bases, or start losing tracking? | Top-down 0.25 m cells per guessed role: seconds with a known position, seconds with fewer than two contributing bases, and replay tracking-loss starts at the last known position. Unvisited cells are unknown. Both totals are reconciled on the page. |
| 3D room | Where do paths, coverage, and loss line up? | Replayed paths, base-station coverage and wireless loss in one view. Needs WebGL 2. |

openhouse reconstructs the device positions during replay. Short sessions and parts of the room you did not visit leave gaps.

## Before you share a report

Reports can include device serials and your room layout. Add `--anonymize` to replace device, base-station, and receiver identifiers with labels and remove the recording name. Hardware model names stay. Use a generic `--out` folder name too. **Anonymized reports still show room geometry and motion, so look through the pages before you post them.**

## Options

- `--lhtool PATH` picks the replay tool. If omitted, Walkthrough checks `OPENHOUSE_HOME`, the openhouse install folders, `PATH`, and extracted openhouse releases in Downloads, and then picks the newest tool that is at least as new as the recording, or the one built with your SteamVR driver for a recording without a version (see above).
- `--out DIR` sets the report folder. The default is `<capture-name>-walkthrough`. Use a new folder for each run.
- `--room PATH` selects a matching map for a loose recording. Zips always use their embedded map.
- `--scratch-dir DIR` puts temporary copies and replay output on a local drive with enough space. Walkthrough makes its temporary folders private to your account and removes them without following links or junctions. A link found there is removed as a link only. Anything it cannot remove, such as a file another program holds open, stays in place. Either way the run still succeeds, with a note on standard error, or in the desktop app's status line.
- `--open-index` opens the finished local report in your default browser on Windows.
- `--keep-scratch` keeps the recording copy, replay trace, and cache in the temporary folder for debugging. Keep those files private.
- `--reflections JSON` shows a precomputed reflections layer in the 3D room. Walkthrough does not include the analyzer that makes one.

### Replay speed

On Windows, `run`, `trim`, `video` and `compare` accept `--replay-priority`.
Comparisons replay only the recordings that lack a linked report. The desktop app remembers
**Overview > Expert > Replay speed** in `settings.json` for reports and trims.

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

Start the app with `walkthrough-app --anonymize` to replace identifiers in reports and hide paths in messages.

```powershell
pip install ".[app]"
walkthrough-app
```

Choose **Try the demo**, or open a recording or bug-report zip. The app needs OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs. **Overview** shows which lhtool and version the next replay will use, and, with an openhouse SteamVR driver, the driver's version and whether the tool is from that build. Without a selected tool, it shows the tool the search picks for a recording without a version, and it checks again when you open a recording and when a job ends. A bug-report zip prefers an exact build match, then the newest unmodified and then the newest modified tool at least as new as its recording, then a tool of unknown version, and stops only if every found tool is older. Choose **Browse for lhtool.exe** to select one. Walkthrough remembers a browsed `lhtool.exe` in `%LOCALAPPDATA%\Walkthrough\settings.json` and checks it again at each start. Choose **Search for lhtool automatically** to go back to the search. With `--anonymize`, the app shows versions but not paths. **Expert** lets you choose a scratch folder or supply a reflections file. After replay, check **Overview** or select **Open index**.

On Windows, the window and taskbar button use Walkthrough's own icon. To pin it with that icon, choose **About** > **Create Start menu shortcut** and confirm. The shortcut starts the app without a console window. Walkthrough never replaces an existing `Walkthrough.lnk` and never writes through a linked folder; delete an old shortcut first to make a new one. To rebuild the icon from its source, run `python -m walkthrough.app.make_icon` (needs Pillow).

### If something goes wrong

Check the status line in the desktop app. On a paused tab, choose **Retry** or **Details**. You can also choose **Open details folder** in **About**. Walkthrough saves details in `%LOCALAPPDATA%\Walkthrough\logs\errors.log`. If the app closed unexpectedly, also check `errors-fatal.log` in the same folder. If saving failed, the closing message says so and there may be no new entry. Read the logs for anything private, even in anonymous mode, before attaching them to an issue.

## Demo pages

| [Body roles](docs/images/body-roles.png) | [Wireless loss](docs/images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](docs/images/body-roles.png) | ![Wireless loss for the synthetic session](docs/images/wireless-loss.png) |
| **[Base-station coverage](docs/images/base-station-coverage.png)** | **[3D room](docs/images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](docs/images/base-station-coverage.png) | ![3D paths, optical shadows and radio loss in the synthetic room](docs/images/room-3d.png) |

## Changes since beta 5

- The live overlay can recognize where you wear your trackers after you swap them.
- Choose the motion delay in **Live overlay** and use less CPU and local traffic when the OBS picture stays still.

## Beta 5 (0.2.0b5)

- Process recordings faster: Walkthrough decodes the recording while lhtool replays it, so reports are ready seconds after the replay ends instead of minutes.
- Keep a private **radio history** from your openhouse logs and see sync and coverage per receiver and channel over days in the new **Radio over time** tab.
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
