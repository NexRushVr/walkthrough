# Live overlay for OBS (beta)

Put a small view of your tracking over your game or camera. The area outside the panel is transparent. You need one OBS Browser source. You can leave your game and camera sources as they are.

![The Live overlay page with Start (live), Start demo and a preview of where the overlay sits in OBS](images/app-live-overlay.png)

Open the [Walkthrough desktop app](desktop-app.md) and choose **Live overlay**. You can start here without opening a recording.

**Try it first.** Press **Start demo (no trackers needed)** and wait for **Demo**. Press **Open preview in browser**. You should see a walking figure marked DEMO. The walk is synthetic. It uses no VR hardware and leaves your floor calibration alone. Press **Stop** before you start live tracking.

## Step by step: add it to OBS

1. Start SteamVR with openhouse. Turn on your trackers. For a demo, skip this step.
2. In **Live overlay**, press **Start (live)** or **Start demo**. Wait for **LIVE** or **Demo**. Pick your layout under **More detail** and press **Copy OBS address**. Leave Walkthrough running.
3. In an OBS test scene, choose **Sources > + > Browser > Create new**. Name it **Room tracking**.
4. Untick **Local file**. Paste the copied address into **URL**.
5. Set **Width** and **Height** to match the layout.

   | Layout | Width | Height |
   | --- | ---: | ---: |
   | Corner | 1920 | 1080 |
   | Vertical | 1080 | 1920 |

6. Turn on **Use custom frame rate**. Set **FPS** to **30**. Enable **Shutdown source when not visible**. Keep the default transparent CSS and click **OK**.
7. Move **Room tracking** above your game or camera capture. Right-click it and choose **Transform > Fit to Screen**.
8. A floor fit needs tracking for your **head, waist, both knees and both feet**. The panel lists missing roles. With fewer trackers, you still see dots and coverage lines. Move a tracked hand or foot to check the picture. Skip the fit for a partial setup or Demo.
9. With all six roles tracked, stand upright with both feet flat on the floor, hip-width apart. Relax your arms. Hold still until the prompt clears. Lift one knee at a time and check that the picture moves with you.

**Before you record without it**, hide Room tracking or switch scenes. Stopping Walkthrough alone can leave OFFLINE on screen.

## Check your tracker names

Under **More detail**, **Find body parts from how trackers are worn** starts on. The overlay uses SteamVR roles until it recognizes a part. It can keep the last name through a brief interruption.

Face forward, uncross your feet and hold a controller out to each side. Move your head slightly. If a name looks wrong, turn the option off and back on to retry. Lift each foot to check. Walkthrough saves your choice. Leaving it off relies on correct SteamVR roles.

## Match your camera

Open **More detail** for these settings.

- **Layout** places the panel at the bottom right for Corner or across the bottom for Vertical. If you change layouts, update the Browser source dimensions in OBS too.
- **Rotate panel** turns everything, including text. For a sideways phone camera in a landscape scene, keep Corner at 1920 x 1080. Try 90 or 270 degrees. The panel stays in the corner. Leave OBS rotation at zero.
- **View turn** turns just the room in 15-degree steps. Start at zero and move the slider until the figure faces the same way as in your camera.
- **Hide base stations not seen this session** starts on. A placed station appears once openhouse reports seeing it or sends positive coverage during this overlay run. A disconnect keeps that history. A new overlay or a change in room ID or epoch clears it. Openhouse reports a station as seen for the whole SteamVR session, so a station that was on earlier stays shown until SteamVR restarts. The toggle hides leftover stations that never came on. Untick the box to see up to 32 placed stations.

- **Motion** adjusts the delay while the overlay runs. **Balanced** (the default) adds 26 ms. **Fast** adds no delay but can look jittery. **Smooth** gives the steadiest picture and runs about 50 ms behind. Walkthrough remembers your choice.

Use the window that started the overlay to change it live. Other windows can save defaults for next time without changing the picture on air.

## Read the panel

Dots show trackers. Cyan marks your left side and mint marks your right. Blue lines show which base stations report coverage for each tracker. **N / M bases in view** counts how many of the M displayed stations supplied coverage rays in the last second. Gold tags are in view. Grey tags are still shown but have no recent rays. Red indicates lost tracking. Amber warns about weak coverage or a low battery. A dash means there is no battery reading.

The leg lines estimate joint positions. After you move a strap, press **Recalibrate floor** and stand still again. Keep both feet off steps and footrests.

## If something looks wrong

- **Just updated Walkthrough?** Click the Browser source's Refresh button once in OBS.
- **Blank page.** Start the overlay first, then refresh the Browser source once. Check the URL, source visibility and source order.
- **OFFLINE or Waiting for openhouse.** Check that SteamVR is running with openhouse and its local telemetry is enabled. Walkthrough retries automatically. **Paused** means the data stopped after tracking had started.
- **Port busy.** Only one overlay can use the address. Check for another app or command window already serving the page. Stop your previous copy before starting a new one.
- **Moved your setup or changed the floor?** Open **More detail** and use **Forget saved floor**. While tracking live, press this button (**Forget floor** in a narrow window) to delete the old fit. Then stand still with both feet flat on the new floor.
- **Numbered trackers or a standing prompt that stays up.** Check your SteamVR tracker assignments. Restart the overlay after changing them. The floor fit needs the head, waist, both knees and both feet tracking steadily. Unassigned devices can still appear as Tracker 1, Tracker 2 and so on.
- **Timing.** Record a short test with a knee lift or a kick. Play it back beside the game capture. Check the start of the movement and when your foot lands before you stream. If the figure moves late, open **More detail** and set **Motion** to **Fast**. If the lines shake, set it to **Smooth**, which adds delay to steady them.

## From a command window

Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

Run one of these commands instead of pressing Start in the app. The command reads your saved defaults once at startup. Flags override those defaults. Press Ctrl+C to stop it.

```powershell
python -m walkthrough live
python -m walkthrough live --demo
python -m walkthrough live --layout corner --rotate 90 --turn 45 --knees fast
python -m walkthrough live --layout vertical --show-all-stations
```

Use `--no-detect` to keep SteamVR roles for one run. Use `--turn` for a room angle from 0 to 359 degrees. The choices for `--knees` are `balanced` (default), `fast` and `smooth`. To refit the floor while the overlay runs, open a second window and run `python -m walkthrough live calibrate`.

## Privacy

The page listens only on this computer at the loopback address. It shows no serials or raw driver messages. Anyone who can see your stream can still see your movements and room geometry. Check your scene before going live.

The default OBS address is `http://127.0.0.1:8786/`. To use a different page port, set `WALKTHROUGH_LIVE_PORT` to a number from 1024 to 65535 before starting Walkthrough. Keep it separate from the telemetry port.

Walkthrough reads openhouse telemetry locally on port 36840 by default. If you changed `LH_TELEMETRY_PORT` for the driver, start Walkthrough with the same value. It reads SteamVR tracker assignments when you start live tracking. It stores display settings and the latest floor fit, including anonymous station positions, under `%LOCALAPPDATA%\Walkthrough\live`.
