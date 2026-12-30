# Make a tracking video (beta)

**Beta for Windows 11.** You can turn an OBS take and an openhouse recording into a vertical video. Timing and body roles are estimates. Fast camera moves, short takes and crossed limbs can fool them. If something looks wrong, open **Issues > New issue** on the Walkthrough GitHub page. Include your openhouse version, the options you used and the first error or the time of the mismatch. Remove personal paths and device IDs. Keep recordings and room maps private.

The default `--style split` shows your video above a rotating room. Orange indicates lost tracking or an estimated position. Split rays show device tracking state. For a fixed camera, the [guided overlay](#guided-overlay-beta) draws tracking directly over the footage.

## Get ready once

1. Download [walkthrough-0.2.0-beta.14.zip](https://github.com/NexRushVr/walkthrough/releases/download/v0.2.0-beta.14/walkthrough-0.2.0-beta.14.zip) and choose **Extract All**. Open the folder containing `pyproject.toml`, right-click an empty area and choose **Open in Terminal**.
2. Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead. No Python yet? Run `python --version`. If the command is missing or the version is below 3.10, [install Python for Windows](https://www.python.org/downloads/windows/), reopen Terminal and check again. Then run `python -m pip install ".[video]"` with the same Python you start Walkthrough with. This adds OpenCV for motion matching and Playwright to drive Microsoft Edge. Walkthrough uses the Edge that comes with Windows 11, with WebGL 2 enabled. It draws offscreen using the included Three.js files.
3. Get FFmpeg with FFprobe. In PowerShell, run `winget install --id Gyan.FFmpeg -e` and reopen Terminal. If you already have them, you can add `--ffmpeg "tools\bin\ffmpeg.exe"` to the video command. Keep `ffprobe.exe` in the same folder as `ffmpeg.exe`.
4. Download `openhouse-windows-x64.zip` under **Assets** on the [openhouse releases page](https://github.com/YusufOzmen01/openhouse/releases). Extract the ZIP and use `apps\lhtool.exe` inside it. The installer leaves it out. Point `--lhtool` to the extracted `apps\lhtool.exe` file.

## Film one take

1. Start SteamVR and VRChat. We recommend **Record session** in openhouse. Start it before OBS and allow a little extra time on both ends.
2. Record an MP4 in OBS. Landscape at 60 fps works well. Keep the camera steady and your whole body near the center. The top half crops the sides of a wide shot.
3. Clap where the camera can see your hands at the start and end. Include some distinct movement between the claps. These give you two easy points to check by eye. Walkthrough matches motion without listening to your audio.
4. Stop OBS first. Then choose **Stop recording** in openhouse. It saves the report with the recording and its room map. Look in `Documents\openhouse reports`. Keep the original OBS and recording filenames for timing.
5. Exit SteamVR before replaying. Leave it closed while the video is being made.

If you forgot to start recording, try **Save last 5 minutes** immediately after a short take, before exiting SteamVR. The `-last` filename gives the time you saved it. Walkthrough subtracts the actual span of tracking reports to estimate the start. The buffer can contain less than five minutes. If the beginning is missing, choose a shorter cut inside the recording or film again with **Record session**.

## Run one command

Do not edit or re-record input files during an export. Walkthrough checks for changes at the end but cannot catch every edit.

In the Walkthrough terminal, replace the three quoted paths with your own. In File Explorer, **Copy as path** gives you the full path including quotes. Leave the report zipped. Use local files and folders, including for tools and output. URLs, network drives and UNC paths are unsupported. Walkthrough searches absolute folders on `PATH` for FFmpeg and skips the current directory. Use `--ffmpeg` to pick a specific copy.

```powershell
python -m walkthrough video "2026-01-01 15-30-00.mp4" --recording "session.zip" --lhtool "openhouse\apps\lhtool.exe"
```

For dollar signs or backticks, replace the outer double quotes with single quotes so PowerShell keeps the path literal. Double an apostrophe inside single quotes.

```powershell
python -m walkthrough video 'D:\Clips\$dance`1\2026-01-01 15-30-00.mp4' --recording 'D:\Clips\Pat''s take.zip' --lhtool 'openhouse\apps\lhtool.exe' --preview
```

Add `--preview --start 5` to try ten seconds from second 5. Add `--start 20 --end 50` for a 30-second cut. Times are seconds from the start of the OBS video.

A preview measures motion and can reuse a [saved analysis](#before-sharing). If none matches, Walkthrough replays the recording. Allow several minutes and several GB of free disk space. CPU encoding can be much slower than NVIDIA hardware encoding.

The folder named after your video with `-walkthrough-video` added appears in the folder where you ran the command. Use `--out "second-cut"` to choose another folder. Existing videos stay intact.

| File | What to do with it |
| --- | --- |
| `split-check.jpg` | Check the crop and tracking panel at three points. |
| `split-x-web.mp4` | For X on the web, use this 1062 x 1888, 30 fps H.264 copy. Available for cuts up to 140 seconds. |
| `split-share-1080.mp4` | Use this 1080 x 1920, 30 fps H.264 copy for general sharing. |
| `split-master-hevc.mp4` | Keep the 2160 x 3840, 60 fps HEVC master for editing. |

[X's web limits](https://help.x.com/en/using-x/x-videos) include a maximum portrait height of 1900 pixels and a frame rate of 40 fps. The X copy keeps the same proportions within those limits. Both H.264 copies target 12 Mbps with a 16 Mbps video ceiling. For cuts over 140 seconds, Walkthrough warns you and skips the X copy. The master and 1080 copy keep the whole cut. Use `--start 0 --end 140` to make a shorter version in a new output folder.

Preview files start with `preview-`. The panel labels stations by channel or as Station 1, Station 2 and so on. Check the roles printed in Terminal. A device without a clear role stays visible as Tracker 1, Tracker 2 and so on, without a stick-figure link.

## Guided overlay (beta)

Use a **fixed camera** for the entire shot. Keep the same zoom and avoid cuts.
Add `--style overlay --guided` to the video command above. Keep Terminal open
while you follow the four steps on the local page.

1. **Sync** a jump or clap with the replay. Try a clearer stretch or pair the move by hand if needed.
2. **Landmarks** are your clicks. Mark the head, waist, hands and visible feet in 6-10 different poses. Skip hidden joints.
3. **Check** that the crosses follow the whole body, including between marked poses. Fix any warnings.
4. **Approve** when the alignment looks right. Wait for Terminal to list the exported files.

Closed the tab? Reopen the private link in Terminal to resume your saved
marks. Keep the output folder private. Use a fresh folder for another export,
for example `--out "second-cut"`.

## Fixed-camera overlay

Use an unedited shot with a stationary camera, constant zoom and constant field
of view. Include sideways steps, turns and reaches at different depths. A camera
that follows the avatar will break the alignment. The video extra includes SciPy
for fitting. Use the guided beta for your first overlay.

```powershell
python -m walkthrough video "2026-01-01 15-30-00.mp4" --recording "session.zip" --lhtool "openhouse\apps\lhtool.exe" --style overlay --guided --start 5 --preview
```

Keep the terminal open. When replay finishes, a page opens on this computer.
It uses a random port on 127.0.0.1 and a private, single-session link. Nothing
needs a network connection. Do not share the link. Use `--no-browser` to print
the link and open it yourself. Ctrl+C in the terminal cancels the session.

1. **Sync.** Step through a distinctive move with the timeline or arrow keys.
   Compare the video with each stick figure. The view is from the room, so it
   may face a different direction. Choose the closest match and confirm it.
   A high score can belong to a different repeat. Try a clearer interval in
   seconds from the start of the original video, or pair one event by moving
   the replay to the same gesture. Confirm the pair before continuing.
2. **Landmarks.** Visit the suggested poses. Choose a role and click the
   middle of the matching body part. Use the person's own left and right.
   Mark the head, waist and both hands where visible. Add feet when you can.
   Head clicks alone cannot check how well the rest of the body follows.
   Skip hidden points, undo mistakes or select the same role and click again.
   Expand Fix tracker roles to swap labels or assign a missing role. Use the
   slider to add frames. With the video focused, Shift+arrows move a crosshair,
   Ctrl+Shift+arrows move one pixel and Enter places a mark.
3. **Check.** Compare gold rings with the replay across the entire body.
   Check a marked frame and a frame between marks. The held-out test fits
   a second camera without some whole frames and measures its misses there.
   Red means tracking was lost. Replace skipped marks on nearby frames.
   Follow any warnings, then edit points or change the timing and check again.
4. **Approve.** Confirm that the joints follow the motion. Approval is blocked
   until the checks pass. The page closes its connection and the same command
   uses exactly the displayed calibration and projections. Your camera JSON
   includes clicks, exclusions, role assignments, timing and SHA-256 hashes
   of local inputs. A detected change invalidates approval. Start a new session
   for a new cut, changed files or another render. Keep this JSON private.
   If the tab disconnects during approval, check Terminal for export progress.

Use `--fit-only` for just the camera and alignment picture. `--preview` limits
the cut to ten seconds. Add `--tracker-labels` to put names beside trackers
in the finished video. Labels are off by default.

### Scripted landmarks

Use `--points points.json` instead of `--guided` for scripted runs.

1. Choose the cut first. Use the same start, end and rotation for marking,
   checking and rendering. Rotate sideways footage with `--rotate cw` or `--rotate ccw`.
2. Mark the upright 720 x 1280 view. Fit the full height, crop excess width
   equally from both sides or pad narrow footage with black sides. Count x right
   and y down from the top left. Include any padding in the coordinates.
3. Save a JSON array of `[frame, role, x, y]` rows in points.json. Each frame
   is an integer at 60 Hz relative to the cut. Frame 0 is the first frame at
   `--start`. For example, frame 90 is 1.5 seconds into the cut, also for a
   30 fps source. Pixel coordinates may be fractional. Use 0 <= x < 720 and
   0 <= y < 1280. A preview shortens the cut, so all marks must fit in it.
4. Use at least 12 distinct frame/role pairs over six or more frames.
   Aim for 6-10 varied poses with the head, waist and both hands marked
   wherever visible. Use the person's own left and right. Match the role
   names printed during replay, including spaces, such as "left hand",
   "right hand" or "Tracker 1". Capitalization is ignored. Skip uncertain
   or hidden landmarks. Avoid matching foot trackers to shoe soles.

This example shows the format only. Replace the coordinates with your own.

```json
[
  [0, "head", 280, 312],   [0, "waist", 286, 652],
  [35, "head", 362, 294],  [35, "right hand", 178, 407],
  [87, "head", 443, 317],  [87, "left hand", 608, 288],
  [133, "head", 391, 478], [133, "waist", 352, 729],
  [195, "head", 298, 338], [195, "right hand", 165, 259],
  [249, "head", 266, 301], [249, "waist", 289, 665]
]
```

Check the alignment before encoding a full clip.

```powershell
python -m walkthrough video "2026-01-01 15-30-00.mp4" --recording "session.zip" --lhtool "openhouse\apps\lhtool.exe" --style overlay --points points.json --start 5 --end 15 --fit-only --out "fit"
```

`overlay-camera.json` stores the reference size, cut, rotation, camera, room
center, clock correction, optional offsets and reprojection errors in input row
order (null for lost marks). The eight camera values are yaw and pitch (radians), horizontal and
vertical scale, x and y origin, perspective and shear. Positive clock correction
samples tracking later, within one second of motion sync. Keep this file private.
`overlay-alignment.jpg` shows six marked frames. Compare the orange rings
(your clicks) with cyan plus signs (tracked projections). Small circles show
other tracked joints. A red X marks an estimated position during a tracking
loss. The fit excludes those clicks, so there is no error line to a red X.

The median and 90th percentile are distances in the 720 x 1280 view. A median
above 30 px stops rendering because a typical miss exceeding four percent of
the frame width can visibly shift a limb. A low median can still hide mistakes.
Check the rotation, cut, role guesses and sync. Add marks across varied poses.
Both paths require 12 tracked points across six frames after exclusions,
a converged fit, enough motion and depth, and a clear timing result away
from the search limits. Per-role and held-out medians must also be at most
30 px. This cannot certify the location of a joint you never marked.

The second fit sets aside every fifth marked frame starting with the third.
For six or seven poses it also sets aside the last. It needs at least four
tracked clicks across at least two held-out frames, with two different joints
each checked on at least two frames. The guide lists exactly which clicks
counted and which lost tracking. Each joint checked at least twice must also
have a held-out median of 30 px or less. Add the same hands or feet across
poses if only the head is marked.

`--fit-offsets` allows a small rotating mount correction for roles with at
least six tracked marks and changing orientation. Unmarked devices keep
their measured positions.

An unclear overlay match stops the scripted run even with `--accept-sync`.
Review the candidate timings in the guide, or compare the same event in
both sources independently. Supply the reviewed `--sync-offset` in seconds
relative to the initial clock estimate (positive selects later tracking).
The estimate is the OBS start minus the recording start plus 0.7 seconds,
rounded to the nearest 60 Hz frame. The printed candidates use that same
origin. Camera checks still apply. Use split for a moving camera or a
persistently poor fit.

To render from a points file, repeat the command without `--fit-only` and use a fresh `--out`
folder. This refits the points and delivers both checks, the JSON and the
usual videos with an `overlay-` prefix (`preview-` for `--preview`).
Audio and duration limits are the same as split. The overlay has no title,
logo or floor mask. Top-half zoom, logos and title options are split only.

The renderer projects the room stations through the fitted camera and puts
off-screen stations at the edge in their estimated directions. Margin labels
can shift to avoid each other and the body. Brightness follows decoded optical
hits within 100 ms on either side for unique numeric channels. For a letter
or an unnamed station, rays use nearby valid replay station associations.
Missing evidence leaves a ray dark. Lost poses are orange without rays.
Streaks and traveling highlights are visual effects. These are estimates of
coverage, not measurements of physical alignment.

## Adjust the result

- **Timing looks off.** Try `--sync-from 10 --sync-to 40` on a stretch with clear, varied movement and no menus. This changes what the program measures, independently of the cut. For split only, if the match is still uncertain, try `--accept-sync --preview` and check the claps. A single time offset cannot fix pauses, edits or gradual drift.
- **Recording does not cover the video.** Use a cut inside the recorded interval. Check that the report is from the same take. For renamed files, set `--video-start "2026-01-01 15:30:00"` or `--recording-start "2026-01-01 15:29:35"` to the local time each recording **began**. The recording time comes from the capture inside the zip. The report creation time can be several minutes later.
- **You have a file from Record session.** You can pass a `.lhraw` or `.lhraw.gz` file to `--recording` with the matching `roommap.json` beside it. Otherwise Walkthrough may use your current saved room, which can differ from the recorded room.
- **Camera was rolled.** Try `--rotate cw` or `--rotate ccw`. A narrow view gets black side bars. Use `--top-zoom 1.2` to zoom in.
- **Audio and titles.** Use `--audio "mix.wav"` for a replacement soundtrack starting at video second zero. Use `--label "IN VR"`, `--logo "logo.png"` or `--end-title "Thanks for watching"` to personalize the video. By default there is no logo. Clips of at least 12 seconds get a title over the final 5.5 seconds unless you add `--no-end-card`.

## Before sharing

**Previews and exports can leave a saved analysis on your PC.** Walkthrough
can reuse it to speed up later cuts. It can include device identifiers,
your room map and movements. It stays in `%LOCALAPPDATA%\Walkthrough\Analyses`
even if you remove the video output folder.

- Add `--no-cache` to the video command to skip reading and saving analyses for that run. Existing copies stay in place.
- To remove saved analyses, open the desktop app and choose **Advanced > Replay settings > Clear saved analyses**. This keeps your recordings and exports.

**Keep the output folder private.** During export, a private `.scratch-*`
folder inside it holds the replay capture, room map, trace and temporary
video files. Walkthrough tries to remove that folder on exit unless you choose
`--keep-scratch`. It never follows a link there: a link or junction found in
it is removed as a link only, and anything it cannot remove stays in place.
The export then still finishes and exits normally, with a note on standard
error. Earlier versions stopped with an error when they found a link there.
The guide saves your clicks and tracker assignments in
`overlay-marks.json` (or `preview-marks.json`) in the output folder. This
file stays there after the session. If another tab saves newer marks,
choose **Reload** to load them and discard unsaved edits in this tab.
The link works only while the guide is running. Share only the video you
have checked.

Your video shows your room layout and movements. It includes the first OBS audio track by default, including your voice and any other voices on that track. Listen to it and check what appears on screen. Keep raw recordings, bug-report zips and any retained scratch files private. See [Before you share a report](reports.md#before-you-share-a-report) for the separate report privacy controls.
