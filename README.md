# Walkthrough

**Find out which tracker dropped, when it happened and what to try next.** A Windows app for people who use [openhouse](https://github.com/YusufOzmen01/openhouse) with base stations and body trackers.

**[Try the live 3D demo](https://nexrushvr.github.io/walkthrough/)** | **[Get the app](#get-the-app)** | **[Guides](#guides)**

![Home for the demo recording. The main finding says your right foot lost tracking for 4 seconds, above six rated cards](docs/images/app-home.png)

Open a recording and the main problem is at the top. Each card opens one answer, one picture and one next step.

> **AI-assisted:** built with help from AI coding tools. Your recordings are analyzed on your PC, without telemetry. All pictures here use made-up demo data.

## What happened?

<table>
<tr>
<td width="50%"><p><b>Did I lose tracking?</b><br>See the body part and how long it was gone.</p><img src="docs/images/app-overview.png" alt="Overview marks the right foot on a figure. It lost tracking for 4 seconds"></td>
<td width="50%"><p><b>When did it happen?</b><br>Jump to the moment, then trim a clip of it.</p><img src="docs/images/app-timeline.png" alt="Timeline shows the right foot lost from 2:00 to 2:04 while the left foot stayed tracked"></td>
</tr>
<tr>
<td><p><b>Which base station should I check?</b><br>Spot a station that may be blocked.</p><img src="docs/images/app-room-map.png" alt="Room map marks base station 1 as possibly blocked"></td>
<td><p><b>Which tracker is where?</b><br>Check the body part for each tracker.</p><img src="docs/images/app-trackers.png" alt="Trackers shows a figure with the left and right foot trackers confirmed"></td>
</tr>
<tr>
<td><p><b>Is it the radio?</b><br>Find the tracker with the most failed exchanges.</p><img src="docs/images/app-wireless.png" alt="Wireless shows tracker 4 with 4.31% failed radio exchanges"></td>
<td><p><b>Is light bouncing off something?</b><br>See where possible reflections line up.</p><img src="docs/images/app-reflections.png" alt="Reflections shows 23 possible bounces closest to base station 4"></td>
</tr>
</table>

## See your whole room in 3D

Your movement, what each base station reached and where the radio struggled, all in one view. **[Spin it around in your browser](https://nexrushvr.github.io/walkthrough/)**.

[![3D view of the demo room with tracker paths, base stations, a possible blocker and an area with higher wireless loss](docs/images/hero.png)](https://nexrushvr.github.io/walkthrough/)

## Show your tracking on stream

<table>
<tr>
<td width="58%"><img src="docs/images/live-overlay.png" alt="The live overlay in demo mode. A glowing figure with lines to four base stations and 11 of 11 trackers tracked"></td>
<td><b>Live overlay for OBS</b><br><br>Your trackers and base stations, live over your game or camera.<br><br>It can work out which tracker is on which body part.<br><br>Try it with <b>Start demo</b>. No headset needed.<br><br><a href="docs/live-overlay.md">Add it to OBS</a></td>
</tr>
</table>

## Improve your setup

<table>
<tr>
<td width="50%"><p><b>Did my change help?</b><br>Change one thing, record again and compare.</p><img src="docs/images/app-compare.png" alt="Compare sessions asks for a recording from before and one from after a change"></td>
<td width="50%"><p><b>When does the radio get noisy?</b><br>Import scans and see when it was worse than usual.</p><img src="docs/images/app-radio-history.png" alt="Radio history shows some channels getting noisier from 09:16 to 09:31"></td>
</tr>
</table>

<details>
<summary><b>See the other screens</b></summary>
<br>
<table>
<tr>
<td width="50%"><p><b>Where was it lost?</b><br>See the last known spot on a map.</p><img src="docs/images/app-tracker-map.png" alt="By tracker marks the last known spot on a top-down map"></td>
<td width="50%"><p><b>How is each base station doing?</b><br>Check them one by one.</p><img src="docs/images/app-base-stations.png" alt="Base station details shows a possible obstruction at station 1 and too little data for the other three"></td>
</tr>
<tr>
<td><p><b>Was the laser timing steady?</b><br>Compare how two trackers saw the same station.</p><img src="docs/images/app-laser-timing.png" alt="Laser timing compares both feet on one station"></td>
<td><p><b>What did the driver say?</b><br>Losses, recoveries and rejected light.</p><img src="docs/images/app-driver-events.png" alt="Driver events lists tracking losses and rejected light"></td>
</tr>
<tr>
<td><p><b>Make it fit your PC</b><br>Pick the replay tool, speed and folders.</p><img src="docs/images/app-replay-settings.png" alt="Replay settings with tool, speed and folder choices"></td>
<td><p><b>What does that word mean?</b><br>Search every term in plain words.</p><img src="docs/images/app-glossary.png" alt="Help and glossary with a search box"></td>
</tr>
</table>
</details>

## And more

- **Make a tracking video.** Put your VRChat footage above your moving trackers, or draw tracking over it. [Watch one on X](https://x.com/i/status/2131858299486380403) or [make your own](docs/video.md).
- **Share without your serials.** [Save a copy](docs/reports.md#before-you-share-a-report) replaces device IDs with labels. Review it before you send it.
- **Ask an AI.** Use [ready-made prompts](docs/ai-prompts.md) or [connect an AI client](docs/mcp.md).
- **Look at real recordings.** Open [a dance](docs/dance-example.md) or [a five-minute session](https://github.com/NexRushVr/walkthrough/releases/tag/example-session-1).

## Get the app

You need Windows 10 or 11 and 64-bit Python 3.12. On the [Python 3.12 page](https://www.python.org/downloads/release/python-31210/), scroll to **Files** and get **Windows installer (64-bit)**.

Already have Python? Run `py --list` in PowerShell. 64-bit Python 3.10 and 3.11 work too: put your version in place of `-3.12` below, for example `py -3.11`. Python 3.13 and newer can't run the app yet, so install 3.12 beside it.

1. Download [walkthrough-0.2.0-beta.11.zip](https://github.com/NexRushVr/walkthrough/releases/download/v0.2.0-beta.11/walkthrough-0.2.0-beta.11.zip). Right-click it and choose **Extract All**.
2. Open the folder that contains `pyproject.toml`. Type `powershell` in the address bar and press Enter.
3. Run the first command once. Use the second to start the app.

```powershell
py -3.12 -m pip install ".[app]"
py -3.12 -m walkthrough.app
```

4. Choose **Try the demo**. It needs no headset.

### Use your own session

1. Right after something goes wrong, choose **Save last 5 minutes** in the openhouse overlay.
2. Download the [openhouse Windows release](https://github.com/YusufOzmen01/openhouse/releases) zip. Right-click it in Downloads and choose **Extract All**. Keep the folder name, so Walkthrough can find the `lhtool.exe` inside. Use a release at least as new as your recording.
3. Exit SteamVR. In Walkthrough choose **Open recording** and pick your zip from `Documents\openhouse reports`.

Why two downloads? Walkthrough replays your recording with `lhtool.exe`, a tool that comes with openhouse. The openhouse installer leaves it out, so it comes from the release zip.

Stuck? See [the desktop app guide](docs/desktop-app.md).

## Guides

| I want to | Guide |
| --- | --- |
| Set up the app or fix a problem | [Desktop app](docs/desktop-app.md) |
| Use commands instead | [Command line](docs/command-line.md) |
| Open other recordings or pick a replay tool | [Recordings and replay](docs/recordings-and-replay.md) |
| Understand a report or share it | [Reports](docs/reports.md) |
| Work out why tracking dropped | [Diagnostics](docs/diagnostics.md) |
| Cut out the interesting part | [Timeline and trim](docs/timeline-and-trim.md) |
| Compare two sessions | [Compare sessions](docs/sessions.md) |
| Compare stock and openhouse | [Stock and openhouse](docs/ab-test.md) |
| Show tracking in OBS | [Live overlay](docs/live-overlay.md) |
| Make a video | [Tracking video](docs/video.md) |
| Track radio noise over time | [Radio history](docs/radio-history.md) |
| See what changed in each beta | [What's new](docs/whats-new.md) |

## Feedback

Open an issue with your openhouse version, what you opened (zip or raw recording), and the first error or unclear result. Please leave device serials, room maps, and recordings out of public issues.
