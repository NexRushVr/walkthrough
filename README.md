# Walkthrough

> **AI-assisted:** built with help from AI coding tools.

Walkthrough turns [openhouse](https://github.com/YusufOzmen01/openhouse) recordings into reports on wireless sample loss, Lighthouse 2.0 coverage, and likely tracker placement. It runs locally on Windows 10 or 11 and has no telemetry.

It is an unofficial extension, independent of the openhouse project.

**[Open the live demo](https://nexrushvr.github.io/walkthrough/)** to spin the 3D room around and look through the reports in your browser.

![3D view of the synthetic demo session with device paths, base-station coverage, a possible blocker and an area with higher wireless loss](docs/images/hero.png)

*Built-in demo. The room and the session are synthetic.*

## Real examples

- **[A dance, replayed](docs/dance-example.md):** a VRChat dance with its tracking, the recording to download, and how the video and tracking were lined up. [Watch the video on X](https://x.com/i/status/2131858299486380403).
- **[A five-minute session](https://github.com/NexRushVr/walkthrough/releases/tag/example-session-1):** full-body play in a room with seven base stations.

## Build the demo yourself

The demo needs Python 3.10 or later. It does not need openhouse, a headset, or a recording. Download this repository (**Code > Download ZIP**) and unzip it, or clone it. Then run this in its folder:

```powershell
pip install numpy
python -m walkthrough demo --out demo-report
```

Open `demo-report\index.html`. The five-minute session has eleven devices, four base stations, a cabinet that mostly blocks one station, and one part of the room with higher wireless loss.

## Use your own session

1. **Save a recording.** In the openhouse overlay, choose **Save last 5 minutes** right after something goes wrong. openhouse puts a bug-report zip in `Documents\openhouse reports`.
2. **Get the replay tool.** Download the Windows zip from the [openhouse releases](https://github.com/YusufOzmen01/openhouse/releases) and unzip it. Walkthrough needs `apps\lhtool.exe`, which the openhouse installer does not keep. Tested with openhouse v1.0.5.
3. **Exit SteamVR**, then run:

```powershell
python -m walkthrough run session.zip --lhtool "path\to\apps\lhtool.exe" --out report
```

Open `report\index.html`. Walkthrough also writes JSON for body roles, wireless loss, and base-station coverage.

You can also pass a `.lhraw` or `.lhraw.gz` recording with its matching `roommap.json` beside it. Replay needs about 2.2 GB of temporary disk space per recorded hour, plus space for input copies.

## What the pages show

| Page | Question it helps with | Evidence |
| --- | --- | --- |
| Body roles | Which tracker was on which body part? | Measured motion and replayed positions. The role and its score are estimates. |
| Wireless loss | Which device lost motion samples, when, and where in the room? | Gaps in each device's own clock, plus receiver link logs when available. The map covers only gaps of 0.2 seconds or less with a known position. Receiver direction and high-loss areas are estimates and do not identify a cause. |
| Base-station coverage | Which station reached each device, and what might be in the way? | Recorded light hits. Shadows and blockers are modeled for Lighthouse 2.0 stations. |
| 3D room | Where do paths, coverage, and loss line up? | All of the above in one view. Needs WebGL 2. |

openhouse reconstructs the device positions during replay. Short sessions and parts of the room you did not visit leave gaps.

## Before you share a report

Reports can include device serials and your room layout. Add `--anonymize` to replace device, base-station, and receiver identifiers with labels and remove the recording name. Hardware model names stay. Use a generic `--out` folder name too. **Anonymized reports still show room geometry and motion, so look through the pages before you post them.**

## Options

- `--lhtool PATH` picks the replay tool. If omitted, Walkthrough checks the openhouse install folders, `PATH`, and `Downloads\openhouse*\apps\lhtool.exe`.
- `--out DIR` sets the report folder. The default is `<capture-name>-walkthrough`. Use a new folder for each run.
- `--keep-scratch` keeps the recording copy, replay trace, and cache in the temporary folder for debugging. Keep those files private.
- `--reflections JSON` shows a precomputed reflections layer in the 3D room. Walkthrough does not include the analyzer that makes one.

## Desktop app (optional)

```powershell
pip install ".[app]"
walkthrough-app
```

Choose **Try the demo**, or open a recording or bug-report zip. The app needs OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs. It still needs `lhtool.exe` for your own sessions.

## Demo pages

| [Body roles](docs/images/body-roles.png) | [Wireless loss](docs/images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](docs/images/body-roles.png) | ![Wireless loss for the synthetic session](docs/images/wireless-loss.png) |
| **[Base-station coverage](docs/images/base-station-coverage.png)** | **[3D room](docs/images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](docs/images/base-station-coverage.png) | ![3D paths, optical shadows and radio loss in the synthetic room](docs/images/room-3d.png) |

## Feedback

Open an issue with your openhouse version, what you opened (zip or raw recording), and the first error or unclear result. Please leave device serials, room maps, and recordings out of public issues.
