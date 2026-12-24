# A dance, replayed

One VRChat dance, recorded twice at the same time: once as video, and once as the raw Lighthouse tracking that openhouse saw. This page explains how the two were put together, what you can download, and how to look at the tracking yourself.

**[Open the dance in your browser](https://nexrushvr.github.io/walkthrough/dance/room3d.html)** · [Download the recording](https://github.com/NexRushVr/walkthrough/releases/tag/example-dance-1) · [Watch the video on X](https://x.com/i/status/2131858299486380403)

## What was recorded

- **Tracking:** nine VIVE Trackers 3.0 (head, chest, waist, elbows, knees and feet), two Index controllers and seven Lighthouse 2.0 base stations, all running on [openhouse](https://github.com/YusufOzmen01/openhouse). openhouse's **Record session** saved the raw light and motion-sensor data.
- **Video:** OBS recording the VRChat camera in 4K at 60 fps, with the song that was playing.
- **Clones:** the copies dancing next to the avatar come from [Echo Easy](https://github.com/NexRushVr/echo-easy), described below.

## How the video and the tracking were lined up

The plan was to clap at the start of the take. That clap didn't make it into the video, so the two were lined up from the movement instead:

1. The OBS file name and the openhouse recording share the PC clock. That puts the start within about a second.
2. Optical flow in the video gives the amount of motion in each frame, with the camera's own movement removed.
3. The replayed trackers give the same thing as summed speed.
4. Sliding one signal over the other finds the offset with the best match. Here it was clear (correlation 0.63, next best 0.16), and it stayed within 0.1 s from start to end.

The tracking was replayed offline at 60 Hz with openhouse's own `lhtool`. The bottom half of the video is a WebGL render of those poses: rays to a device mean it is being tracked by light (they don't show which station it saw), and orange means its pose is briefly coming from its motion sensor alone or is filled in.

## Downloads

The [example-dance-1](https://github.com/NexRushVr/walkthrough/releases/tag/example-dance-1) release has two files:

| File | What it is |
| --- | --- |
| `walkthrough-example-dance.zip` (65 MB) | The 148-second recording in openhouse's bug-report format, for `python -m walkthrough run`. |
| `walkthrough-example-dance-tracks.json.gz` (2 MB) | Poses only: 11 body parts at 60 Hz, positions in metres and rotations as quaternions, plus a per-frame tracking flag. Frame 0 lines up with the first frame of the video. Use it in Blender, Unity or your own scripts. |

Serials, names, pairing data, receiver logs and dates were removed or replaced. The device IDs inside the recording are made up. Replaying the cleaned recording gives the same body roles and wireless results as the original. What remains is real: the room layout, the dance and the dancer's proportions.

Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

To build the reports yourself, get `lhtool.exe` from an [openhouse release](https://github.com/YusufOzmen01/openhouse/releases), close SteamVR, and run:

```powershell
python -m walkthrough run walkthrough-example-dance.zip --lhtool "path\to\apps\lhtool.exe" --out dance-report
```

## The clones: Echo Easy

[Echo Easy](https://github.com/NexRushVr/echo-easy) is a free, open-source Unity tool. It lets a PC VRChat avatar record a few seconds of you and leave a clone that keeps replaying it where you stood. Everyone in the instance sees it.

- **Setup:** drag your avatar into the window and pick a goal: longest loop, most clones, smoothest, or still poses. Press **Add** and upload as usual. In game it's **Action Menu > Clones > Place 01**.
- **How it works:** each clone is a copy of your avatar's meshes on its own skeleton. While you record, VRChat constraints snapshot your 21 humanoid bones many times a second, then play the snapshots back in a loop. It all runs in your avatar's own animator with 2 synced bits per clone: no OSC, no app, no server.
- **Faces and swapping:** a clone's face follows yours live (talking, blinking, expressions), while its body plays the recording. The menu fits up to 7 clones, and **Swap places** moves you to a clone's spot while the clone takes yours.
- **Limits:** VRChat allows 2,000 constraints per avatar, so loop length × poses per second × clones has to fit. That's about 10 s at 8 poses per second for one clone on a typical avatar. **Quick check** makes the estimate match the real build. Echo Easy is PC only and needs VRCFury (free). People who join after a clone is placed don't see it.
- **Download and licence:** [v0.1.0](https://github.com/NexRushVr/echo-easy/releases/tag/v0.1.0) under Apache-2.0, which asks anyone who redistributes it to keep its credit notice. Clips and avatars you make with it need no credit.

When you film clips, set **Clones > Settings > Indicator** to **Off**, or your own camera records the palm light.

## Try it with your own dance

1. Choose **Record session** in openhouse before you start OBS, and clap where the camera can see it.
2. Choose **Stop recording** afterwards. openhouse saves the recording and a bug-report zip in `Documents\openhouse reports`.
3. Run Walkthrough on the zip to see coverage, wireless loss and body roles for that dance.

Before you share a recording, read [Before you share a report](reports.md#before-you-share-a-report). A raw recording shows your room and how you move.
