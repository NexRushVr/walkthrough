# Walkthrough

**Find out which tracker dropped, when it happened and what to try next.** A Windows app for full-body tracking with base stations. It reads the recordings that [openhouse](https://github.com/YusufOzmen01/openhouse) saves. openhouse is a tracking driver for SteamVR, and you need it to check your own tracking. The demo works without it.

**[Try the live 3D demo](https://nexrushvr.github.io/walkthrough/)** | **[Get the app](#get-the-app)** | **[Guides](#guides)** | **[What's new](docs/whats-new.md)**

![Home for the demo recording. The main finding says your right foot lost tracking for 4 seconds, above six rated cards](docs/images/app-home.png)

Open a recording from openhouse and the main problem is at the top. Each card opens one answer, one picture and one next step.

> **AI-assisted:** built with help from AI coding tools. Your recordings are analyzed on your PC, without telemetry. All pictures here use made-up demo data.

## What happened?

<table>
<tr>
<td width="50%"><p><b>Did I lose tracking?</b><br>See the body part and how long it was gone.</p><img src="docs/images/app-overview.png" alt="Overview marks the right foot on a figure. It lost tracking for 4 seconds"></td>
<td width="50%"><p><b>When did it happen?</b><br>Go to the moment, then trim a clip of it.</p><img src="docs/images/app-timeline.png" alt="Timeline shows the right foot lost from 2:00 to 2:04 while the left foot stayed tracked"></td>
</tr>
<tr>
<td><p><b>Did a tracker jump?</b><br>See it even when tracking was never lost.</p><img src="docs/images/app-jump.png" alt="Timeline says your right foot jumped by 23 cm at 3:12. The curve shows it frozen before that, then the jump in red"></td>
<td><p><b>What happened just now?</b><br>Ready in seconds, while SteamVR is still open.</p><img src="docs/images/app-first-look.png" alt="First look says Tracker 11 lost tracking 3 times while you recorded, the longest for 12 seconds. Below it is the button Run the full check"></td>
</tr>
<tr>
<td><p><b>Which base station should I check?</b><br>Spot a station that may be blocked.</p><img src="docs/images/app-room-map.png" alt="Room map marks base station 1 as possibly blocked"></td>
<td><p><b>Which tracker is where?</b><br>Check the body part for each tracker.</p><img src="docs/images/app-trackers.png" alt="Trackers shows a figure with green checks on the head, both hands and both feet"></td>
</tr>
<tr>
<td><p><b>Did a base station move?</b><br>With your own recording, find out if one got bumped.</p><img src="docs/images/app-station-moved.png" alt="Room map says one of four checked stations is not where the map says. Base station 9 moved about 6 cm"></td>
<td><p><b>Can I keep just that part?</b><br>Save a clip of your recording, or only the active parts.</p><img src="docs/images/app-custom-clip.png" alt="Timeline controls for saving a clip from 1:45 to 2:15 or only the active parts"></td>
</tr>
<tr>
<td><p><b>Did my batteries last?</b><br>See each tracker's charge, and if a power pack stopped.</p><img src="docs/images/app-battery.png" alt="Battery has a bar for every device with its charge at the start and the end. No tracker ran low, and the right foot was lowest at 63%"></td>
<td><p><b>Would another openhouse version have done better?</b><br>Replay your own recording with your version and another one (made-up result here).</p><img src="docs/images/app-another-version.png" alt="Another version says openhouse 9.9.0 did better than 9.8.0: 43 seconds less without tracking. Bars compare both feet and the waist"></td>
</tr>
</table>

## Watch it again

<table>
<tr>
<td width="58%"><img src="docs/images/app-watch.png" alt="A 3D figure stands on a floor grid. A dashed red ring marks where the right foot was last seen. Buttons for Play, Loop and Slow are above it and a slider is below"></td>
<td><b>See the moment in 3D</b><br><br>Press <b>Watch it</b> when a tracker lost tracking or jumped.<br><br>It plays the seconds around the problem, and marks the spot where the tracker was last seen. This is the replay of your recording, not your avatar.</td>
</tr>
</table>

## Is it the tracker or where I wear it?

<table>
<tr>
<td width="58%"><img src="docs/images/app-tracker-health.png" alt="Health compares eight trackers. The left foot tracker stores a sensor layout that differs from the other seven"></td>
<td><b>Compare your trackers</b><br><br>See if one tracker stores a different sensor layout than the rest.<br><br>Swap two trackers for one song to find out if the trouble moves along.<br><br>Find it under <b>Trackers &gt; More detail &gt; Health</b>. For now it needs four or more Vive Tracker 3.0 (model name VIVE Tracker 3.0 MV). The picture shows a demo model.</td>
</tr>
</table>

## Is it the radio?

<table>
<tr>
<td width="50%"><p><b>Which tracker has it worst?</b><br>Some failed radio exchanges are normal. See if yours are too many.</p><img src="docs/images/app-wireless.png" alt="Wireless is rated Check because tracker 4 had 4.33% missing motion samples"></td>
<td width="50%"><p><b>When does the radio get noisy?</b><br>Import scans and see when it was worse than usual.</p><img src="docs/images/app-radio-history.png" alt="Radio history shows some channels getting noisier from 09:16 to 09:31"></td>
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

## Did my change help?

<table>
<tr>
<td width="58%"><img src="docs/images/app-compare.png" alt="Did my change help? The right foot lost no tracking after the change and had fewer failed radio exchanges"></td>
<td><b>Compare two recordings</b><br><br>Change one thing and record the same routine again.<br><br>Pick one recording as Before and one as After.<br><br>The changes are listed below them.<br><br><a href="docs/sessions.md#did-my-change-help">How to compare</a></td>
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
<td><p><b>What did the driver say?</b><br>Losses, recoveries and jumps.</p><img src="docs/images/app-driver-events.png" alt="Driver events says when tracking stopped and returned, and that the right foot jumped by 23 cm at 3:12"></td>
</tr>
<tr>
<td><p><b>Make it fit your PC</b><br>Hide device IDs, check storage, pick the replay tool and speed.</p><img src="docs/images/app-replay-settings.png" alt="Replay settings with a switch to hide device IDs, storage, replay tool, speed and folder choices"></td>
<td><p><b>What does that word mean?</b><br>Search every term in plain words.</p><img src="docs/images/app-glossary.png" alt="Help and glossary with a search box"></td>
</tr>
<tr>
<td><p><b>Is light bouncing off something?</b><br>See where possible reflections line up.</p><img src="docs/images/app-reflections.png" alt="Reflections shows 23 possible bounces closest to base station 4"></td>
<td><p><b>Shown in the demo</b><br>Your own room needs a reflections file, and Walkthrough does not include the tool that makes one.</p></td>
</tr>
</table>
</details>

## And more

- **Make a tracking video.** Put your VRChat footage above your moving trackers, or draw tracking over it. This one runs from the command line and needs FFmpeg. [Watch one on X](https://x.com/i/status/2131858299486380403) or [make your own](docs/video.md).
- **Share without your serials.** [Save a copy](docs/reports.md#before-you-share-a-report) replaces device IDs with labels. Review it before you send it.
- **Ask a friend.** **Copy answer** on **Overview** copies five plain lines for a chat. They name no device, file or person.
- **Ask an AI.** Use [ready-made prompts](docs/ai-prompts.md) or [connect an AI client](docs/mcp.md).
- **Look at real recordings.** Open [a dance](docs/dance-example.md) or [a five-minute session](https://github.com/NexRushVr/walkthrough/releases/tag/example-session-1).

## Get the app

You need Windows 10 or 11, an internet connection for the install, and 64-bit Python 3.12.

1. **Get Python.** On the [Python 3.12 page](https://www.python.org/downloads/release/python-31210/), scroll to **Files**, download **Windows installer (64-bit)** and run it. Already have a Python? See the note under step 6.
2. **Get Walkthrough.** Download [walkthrough-0.2.0-beta.14.zip](https://github.com/NexRushVr/walkthrough/releases/download/v0.2.0-beta.14/walkthrough-0.2.0-beta.14.zip). Right-click it, choose **Extract All** and pick a folder you will keep, not one you clean out. The app runs from that folder.
3. **Open PowerShell there.** Open the extracted folder. If it only holds another folder, open that too, until you see `pyproject.toml`. Click the address bar, type `powershell` and press Enter.
4. **Install.** Paste this line and press Enter. You do this once for each version.

   ```powershell
   py -3.12 -m pip install ".[app]"
   ```

5. **Start.** Paste this line and press Enter. Leave the PowerShell window open while you use the app.

   ```powershell
   py -3.12 -m walkthrough.app
   ```

6. Choose **Try the demo**. It needs no headset and no openhouse.

   <img src="docs/images/app-start.png" width="620" alt="Home before a recording is open, with Try the demo, Open recording, Live overlay and six empty checks">

Already have Python? Run `py --list` in PowerShell. 64-bit Python 3.10 and 3.11 work too: put your version in place of `-3.12`, for example `py -3.11`. Python 3.13 and newer can't run the app yet, so install 3.12 beside it.

### Start it next time

Choose **About > Create Start menu shortcut**, then **Create shortcut**. From then on, open the Start menu and type `Walkthrough`. No PowerShell window opens.

<img src="docs/images/app-about.png" width="300" alt="About shows the version and the button Create Start menu shortcut">

The shortcut starts the copy in the folder you extracted.

### Update to a newer version

**About** shows the version you have. [What's new](docs/whats-new.md) lists what changed.

1. Download the newer zip from the [releases page](https://github.com/NexRushVr/walkthrough/releases) and extract it to a new folder you will keep.
2. Open PowerShell in the new folder and run the lines from steps 4 and 5 again.
3. Make the shortcut again with **About > Create Start menu shortcut**. Walkthrough says one is already there and never replaces it. Choose **Open Start menu folder**, delete `Walkthrough` there, then create the shortcut again. Until you do, the old shortcut starts the old version. Pinned Walkthrough to the taskbar? Unpin it and pin the new one.
4. If you ever ran commands in the old folder, first move your reports, clips and videos out of it. Commands save them there. The app itself keeps its reports and settings in `%LOCALAPPDATA%\Walkthrough`.
5. Now you can delete the old folder.

### Check your own tracking

**Once: get the replay tool.** Walkthrough plays your recording back with `lhtool.exe`, a tool that comes with openhouse. The openhouse installer leaves it out, so it comes from the release zip.

1. Download the Windows zip from the [openhouse releases page](https://github.com/YusufOzmen01/openhouse/releases). Take the version you use or a newer one. The openhouse overlay shows yours under **About**.
2. In Downloads, right-click the zip and choose **Extract All**. Keep the folder name: Walkthrough looks in Downloads for folders whose name starts with `openhouse`. Extracted somewhere else? Pick the file with **Advanced > Replay settings > Choose replay tool...**.

**Each time:**

1. Right after something goes wrong, open the openhouse overlay (the openhouse window that starts with SteamVR) and choose **Save last 5 minutes**. openhouse always keeps the last few minutes, so you don't have to start anything first. For a whole dance, choose **Record session** before it and **Stop recording** after it.
2. Wait until the overlay no longer says **Saving recording...**, then exit SteamVR. Leaving earlier cuts the recording off. Walkthrough does not replay a recording while SteamVR is running. A first look works while it runs.
3. In Walkthrough choose **Your newest recording** on **Home**. For another one choose **Open recording** and pick the zip in `Documents\openhouse reports`. Leave it zipped.

   <img src="docs/images/app-newest.png" width="620" alt="The button Your newest recording, saved at 21:43 on Home">

4. Wait for the progress bar. Then read the line at the top of **Home** and choose a card.

Stuck? See [the desktop app guide](docs/desktop-app.md).

## Words you will meet

| Word | Meaning |
| --- | --- |
| openhouse | The tracking software whose recordings and diagnostic information Walkthrough analyzes. |
| Report ZIP | A package that can contain the recording, its room map and diagnostic logs. |
| Replay | A reconstruction of tracking using a saved recording and room information. |
| lhtool | The openhouse replay program Walkthrough uses to reconstruct a recording. |
| Room map | The file where openhouse keeps the places of your base stations. It can hold several saved rooms. |
| Base station | A fixed unit that sends out infrared laser light for your trackers to detect. |

The app explains more words under **Help & glossary**.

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
| Compare stock and openhouse (command line) | [Stock and openhouse](docs/ab-test.md) |
| Show tracking in OBS | [Live overlay](docs/live-overlay.md) |
| Make a video (command line) | [Tracking video](docs/video.md) |
| Track radio noise over time | [Radio history](docs/radio-history.md) |
| See what changed in each beta | [What's new](docs/whats-new.md) |

Guides with commands write `python`. If you installed Walkthrough as shown above, type `py -3.12` in its place.

## Feedback

Open an issue with your Walkthrough version (**About** shows it), your openhouse version, what you opened (zip or raw recording), and the first error or unclear result. Please leave device serials, room maps, and recordings out of public issues.
