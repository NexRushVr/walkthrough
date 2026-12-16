# Make a tracking video (beta)

**Beta for Windows 11.** You can turn an OBS take and an openhouse recording into a vertical split video. Timing and body roles are estimates. Fast camera moves, short takes and crossed limbs can fool them. If something looks wrong, open **Issues > New issue** on the Walkthrough GitHub page. Include your openhouse version, the options you used and the first error or the time of the mismatch. Remove personal paths and device IDs. Keep recordings and room maps private.

The top half shows your video. Below it, the camera circles your room as a stick figure follows the trackers. Orange indicates lost tracking or an estimated position. Rays show a device's tracking state. They do not prove that every station saw it. The camera-matched style with lines drawn over the avatar is outside this beta.

## Get ready once

1. Download Walkthrough from GitHub with **Code > Download ZIP** and choose **Extract All**. Open the folder containing `pyproject.toml`, right-click an empty area and choose **Open in Terminal**.
2. Run `python --version`. If the command is missing or the version is below 3.10, [install Python for Windows](https://www.python.org/downloads/windows/), reopen Terminal and check again. Then run `python -m pip install ".[video]"`. This adds OpenCV for motion matching and Playwright to drive Microsoft Edge. Walkthrough uses the Edge that comes with Windows 11, with WebGL 2 enabled. It draws offscreen using the included Three.js files.
3. Get FFmpeg with FFprobe. In PowerShell, run `winget install --id Gyan.FFmpeg -e` and reopen Terminal. If you already have them, you can add `--ffmpeg "tools\bin\ffmpeg.exe"` to the video command. Keep `ffprobe.exe` in the same folder as `ffmpeg.exe`.
4. Download `openhouse-windows-x64.zip` under **Assets** on the [openhouse releases page](https://github.com/YusufOzmen01/openhouse/releases). Extract the ZIP and use `apps\lhtool.exe` inside it. The driver installer alone leaves this tool out.

## Film one take

1. Start SteamVR and VRChat. We recommend **Record Session** in openhouse. Start it before OBS and allow a little extra time on both ends.
2. Record an MP4 in OBS. Landscape at 60 fps works well. Keep the camera steady and your whole body near the center. The top half crops the sides of a wide shot.
3. Clap where the camera can see your hands at the start and end. Include some distinct movement between the claps. These give you two easy points to check by eye. Walkthrough matches motion without listening to your audio.
4. Stop OBS first. Stop the openhouse recording and save the report with the recording and its room map. Look in `Documents\openhouse reports`. Keep the original OBS and recording filenames for timing.
5. Exit SteamVR before replaying. Leave it closed while the video is being made.

If you forgot to start recording, try **Save last 5 minutes** immediately after a short take, before exiting SteamVR. The `-last` filename gives the time you saved it. Walkthrough subtracts the actual span of tracking reports to estimate the start. The buffer can contain less than five minutes. If the beginning is missing, choose a shorter cut inside the recording or film again with **Record Session**.

## Run one command

In the Walkthrough terminal, replace the three quoted paths with your own. In File Explorer, **Copy as path** gives you the full path including quotes. Leave the report zipped. Use local files and folders, including for tools and output. URLs, network drives and UNC paths are unsupported. Walkthrough searches absolute folders on `PATH` for FFmpeg and skips the current directory. Use `--ffmpeg` to pick a specific copy.

```powershell
python -m walkthrough video "2026-01-01 15-30-00.mp4" --recording "session.zip" --lhtool "openhouse\apps\lhtool.exe"
```

For dollar signs or backticks, replace the outer double quotes with single quotes so PowerShell keeps the path literal. Double an apostrophe inside single quotes.

```powershell
python -m walkthrough video 'D:\Clips\$dance`1\2026-01-01 15-30-00.mp4' --recording 'D:\Clips\Pat''s take.zip' --lhtool 'openhouse\apps\lhtool.exe' --preview
```

Add `--preview --start 5` to try ten seconds from second 5. Add `--start 20 --end 50` for a 30-second cut. Times are seconds from the start of the OBS video. A preview still replays the recording and measures motion. Allow several minutes and several GB of free disk space. CPU encoding can be much slower than NVIDIA hardware encoding.

The folder named after your video with `-walkthrough-video` added appears in the folder where you ran the command. Use `--out "second-cut"` to choose another folder. Existing videos stay intact.

| File | What to do with it |
| --- | --- |
| `split-check.jpg` | Check the crop and tracking panel at three points. |
| `split-x-web.mp4` | For X on the web, use this 1062 x 1888, 30 fps H.264 copy. Available for cuts up to 140 seconds. |
| `split-share-1080.mp4` | Use this 1080 x 1920, 30 fps H.264 copy for general sharing. |
| `split-master-hevc.mp4` | Keep the 2160 x 3840, 60 fps HEVC master for editing. |

[X's web limits](https://help.x.com/en/using-x/x-videos) include a maximum portrait height of 1900 pixels and a frame rate of 40 fps. The X copy keeps the same proportions within those limits. Both H.264 copies target 12 Mbps with a 16 Mbps video ceiling. For cuts over 140 seconds, Walkthrough warns you and skips the X copy. The master and 1080 copy keep the whole cut. Use `--start 0 --end 140` to make a shorter version in a new output folder.

Preview files start with `preview-`. The panel labels stations by channel or as Station 1, Station 2 and so on. Check the roles printed in Terminal. A device without a clear role stays visible as Tracker 1, Tracker 2 and so on, without a stick-figure link.

## Adjust the result

- **Timing looks off.** Try `--sync-from 10 --sync-to 40` on a stretch with clear, varied movement and no menus. This changes what the program measures, independently of the cut. If the match is still uncertain, try `--accept-sync --preview` and check the claps. A single time offset cannot fix pauses, edits or gradual drift.
- **Recording does not cover the video.** Use a cut inside the recorded interval. Check that the report is from the same take. For renamed files, set `--video-start "2026-01-01 15:30:00"` or `--recording-start "2026-01-01 15:29:35"` to the local time each recording **began**. The recording time comes from the capture inside the zip. The report creation time can be several minutes later.
- **You have a Record Session file.** You can pass a `.lhraw` or `.lhraw.gz` file to `--recording` with the matching `roommap.json` beside it. Otherwise Walkthrough may use your current saved room, which can differ from the recorded room.
- **Camera was rolled.** Try `--rotate cw` or `--rotate ccw`. A narrow view gets black side bars. Use `--top-zoom 1.2` to zoom in.
- **Audio and titles.** Use `--audio "mix.wav"` for a replacement soundtrack starting at video second zero. Use `--label "IN VR"`, `--logo "logo.png"` or `--end-title "Thanks for watching"` to personalize the video. By default there is no logo. Clips of at least 12 seconds get a title over the final 5.5 seconds unless you add `--no-end-card`.

## Before sharing

Your video shows your room layout and movements. It includes the first OBS audio track by default, including your voice and any other voices on that track. Listen to it and check what appears on screen. Keep raw recordings, bug-report zips and any retained scratch files private. See [Before you share a report](../README.md#before-you-share-a-report) for the separate report privacy controls.
