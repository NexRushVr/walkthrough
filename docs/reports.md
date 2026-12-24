# Read and share a report

## What the pages show

| Page | Question it helps with | Evidence |
| --- | --- | --- |
| Timeline | Where did tracking fail or movement speed up? | One-second motion bands, recording-clock evidence and ranked clips. |
| Tracker placement | Which tracker was on which body part? | Check estimated roles against what you wore. You can confirm a placement privately in the app. With four or more VIVE Tracker 3.0, [Tracker health](diagnostics.md#is-one-tracker-different-from-the-rest) shows whether one stores a sensor layout that differs from the others. |
| Wireless details | Which device lost motion samples, when, and where in the room? | Gaps in each device's own clock, plus receiver link logs when available. The map covers only gaps of 0.2 seconds or less with a known position. Receiver direction and high-loss areas are estimates and do not identify a cause. |
| Base-station coverage | Which station reached each device, and what might be in the way? | Recorded light hits. Shadows and blockers are modeled for Lighthouse 2.0 stations. |
| Laser timing | Do both laser planes appear in the same half turn? | Recorded Lighthouse 2.0 hits grouped by sensor and sweep. |
| Driver log and tracking interruptions | Which base had rejected light, and how long was tracking lost? | Replay states and events, plus `logs/openhouse.txt` for the current session and lighthouse lines in `steamvr/vrserver.previous.txt` for the previous session. If the recording has its driver log (`recording-....driver.jsonl.gz`, saved by **Record session**), **While you recorded** shows what the driver reported live for each device: time tracked, coasting, lost, searching and off, and jumps. |
| Body-part map | Where did each body part spend time, have fewer than two bases, or start losing tracking? | Top-down 0.25 m cells per guessed role: seconds with a known position, seconds with fewer than two contributing bases, and replay tracking-loss starts at the last known position. Unvisited cells are unknown. Both totals are reconciled on the page. |
| 3D room viewer | Where do paths, coverage, and loss line up? | Replayed paths, base-station coverage and wireless loss in one view. Needs WebGL 2. |

openhouse reconstructs the device positions during replay. Short sessions and parts of the room you did not visit leave gaps.

Walkthrough also writes JSON for body roles (`body_roles.json`), wireless loss (`loss_map.json`), base-station coverage (`occlusion_map.json`), laser planes (`light_planes.json`), tracking diagnostics (`driver_log.json`), activity (`timeline.json`) and the body-part map (`role_map.json`).

## Before you share a report

In the app, open your recording and choose **Save a copy**. Then choose **Save a shareable copy** and pick a folder. Tracker, station and receiver IDs are replaced. The pages still show your room shape and movement, so review them first. The PNG images can take a few minutes on a busy PC.

On the command line, with `run --anonymize`, Walkthrough replaces device, base station and receiver IDs with labels and removes the recording name, calendar dates and wall-clock times. **Reports still show elapsed time, hardware models, room geometry and motion, so review them before sharing.**

### What is inside each thing you can send

| What you send | Device, station and receiver IDs | Recording name, dates and clock times | Windows user name and folders | Your room and movement | Also inside |
| --- | --- | --- | --- | --- | --- |
| **Report folder, IDs shown** (an ordinary report) | Yes, the real serials | Yes: the recording name with its date and time, and the times your receivers connected | No | Yes | Fingerprints (hashes) of the recording and room map files. No PC name, Steam ID, Wi-Fi or Bluetooth data. |
| **Report with IDs hidden**, or **Save a shareable copy** | No: labels such as Tracker 1, Base station 1, Receiver A | No: only elapsed time | No | Yes: exact station positions, your paths and the tracker heights, so body height and proportions too | Hardware model names, station channel numbers and its own session ID, which differs from the private report's. |
| **Trimmed clip** (a zip from **Save custom clip**, **Save only the active parts** or `trim`) | Yes, the real serials | Raw device timestamps, no recording name | Only if a kept driver log line holds one | Yes, as raw data | Tracker settings such as firmware and board serials, driver log lines from that time span, the saved rooms that hold this recording's base stations, and the serial and calibration of every base station this PC has seen. Left out when a replay ran for the clip, which the app always does: rooms saved in other places and the stations' Bluetooth names and addresses. If `info.txt` in the zip says `Room map copied whole.`, nothing was left out. |
| **openhouse bug-report zip** (the file openhouse exports) | Yes, the real serials | Yes | Its `logs/openhouse.txt` and `steamvr` logs can hold your user name and folder paths | Yes, as raw data | Everything a trimmed clip has for the whole recording, plus every saved room, station and Bluetooth entry of your room map. |
| **Details log** (`details.log`, see [If something goes wrong](desktop-app.md#if-something-goes-wrong). An `errors.log` from beta 11 or earlier is not cleaned: do not send it.) | Only with IDs shown, when an error message names one | UTC time of each error | Not through your user folder: your user, Walkthrough and Python folders are written as `<home>`, `<walkthrough>` and `<python>`. With IDs shown, a name in another path, such as a backup drive or a shared PC, stays. | No | With IDs shown, an error message can name a file outside your user folder. With IDs hidden, only the kind of error and the place in the code. |

Four things to know before you pick one:

- **For a public post, send a report with IDs hidden or a shareable copy.** A trimmed clip and a bug-report zip are raw recordings: send them only to someone you trust to help you.
- **Hidden IDs do not hide the room.** Two shared copies from the same room show the same station positions, and someone who holds your private report can match a shared copy to it by the paths.
- **Hidden reports from beta 11 or earlier carry the private report's session ID**, also when you share them again. Save a new shareable copy from the private report, or analyze the recording again with IDs hidden.
- **Some files never need to leave your PC:** saved analyses, your recording library (`sessions.json`) and radio history keep real IDs, names and paths whatever the switch says.

## Demo pages

| [Tracker placement](images/body-roles.png) | [Wireless details](images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](images/body-roles.png) | ![Wireless loss for the synthetic session](images/wireless-loss.png) |
| **[Base-station coverage](images/base-station-coverage.png)** | **[3D room viewer](images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](images/base-station-coverage.png) | ![3D paths, optical shadows and radio loss in the synthetic room](images/room-3d.png) |
