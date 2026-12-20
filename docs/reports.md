# Read and share a report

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

Walkthrough also writes JSON for body roles (`body_roles.json`), wireless loss (`loss_map.json`), base-station coverage (`occlusion_map.json`), laser planes (`light_planes.json`), tracking diagnostics (`driver_log.json`), activity (`timeline.json`) and the body-part map (`role_map.json`).

## Before you share a report

In the app, open your recording and choose **Save a copy**. Then choose **Save a shareable copy** and pick a folder. Tracker, station and receiver IDs are replaced. The pages still show your room shape and movement, so review them first.

On the command line, with `run --anonymize`, Walkthrough replaces device, base station and receiver IDs with labels and removes the recording name, calendar dates and wall-clock times. **Reports still show elapsed time, hardware models, room geometry and motion, so review them before sharing.**

## Demo pages

| [Tracker placement](images/body-roles.png) | [Wireless details](images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](images/body-roles.png) | ![Wireless loss for the synthetic session](images/wireless-loss.png) |
| **[Base-station coverage](images/base-station-coverage.png)** | **[3D room viewer](images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](images/base-station-coverage.png) | ![3D paths, optical shadows and radio loss in the synthetic room](images/room-3d.png) |
