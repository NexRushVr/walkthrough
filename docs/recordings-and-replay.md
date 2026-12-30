# Recordings and replay

Use this page to open your own recording, choose a replay tool, reuse an earlier analysis and change replay options.

## Use your own session

Choose the input that matches your files.

- Open a bug-report zip. It holds both the recording and its room map.
- Open a single `.lhraw` or `.lhraw.gz` recording. Use `--room` to select the matching map. Without that option or a map beside the recording, Walkthrough uses your current saved room map and shows a warning. If you ran room setup again after recording, the positions in the report may not match the original room.
- In the desktop app, drop a recording and its matching `roommap.json` together.

**Inside the zip**, Walkthrough needs one `.lhraw` or `.lhraw.gz` file directly in `recording/`, for example `recording/turn-1.lhraw`.

- Use only A-Z, a-z, 0-9, hyphens, underscores and dots. No spaces or accents.
- Avoid a leading dot and reserved Windows names such as `CON`, `NUL` or `COM1`.
- The outer zip name and its folder can contain spaces and accented letters.

If the zip has no room map, export a new report with its saved map. If it has several recordings, extract the one you want and its matching `roommap.json`. Drop both into the app together.

When `run` or `video` uses your saved room, Walkthrough compares its last write time with the recording's. If the room file is newer, replay continues with this warning.

> Your saved room file is newer than this recording. If you moved a base station since then, its position in this report may be wrong.

Use the matching room map or the original bug-report zip when you can.

If SteamVR closed or crashed while openhouse was still saving, the recording stops early. Walkthrough opens it anyway, uses the part that was saved and tells you that the recording was cut off: in the app, on the command line and on the overview page of the saved report. The same goes for a recording that ends in empty space because the PC itself crashed or lost power. The saved report remembers it, so the private library, a comparison and the [MCP tools](mcp.md) say it too.

Some recordings cannot be used, and Walkthrough says why:

- The file is empty, or the recording was cut off at the very start, before any tracking data was saved. Choose another recording.
- The recording is damaged partway through, not just cut off at the end. Walkthrough says that it is damaged, and in some cases about how much of it can be read. Copy it again from the PC that recorded it, or use another recording. This check needs a compressed recording, which is what openhouse writes today. An old uncompressed recording has nothing that tells damage from a cut: it opens as cut off, or Walkthrough only says that it cannot read it.

The driver log beside a recording (`.driver.jsonl.gz`) is optional. If it stops early or is damaged, the report is still built: Walkthrough uses the part of the log that can be read. If only the log is affected, the command line says that it is incomplete, and so do the `messages` of a finished [MCP](mcp.md) job. In the app that line is gone after a moment. The **Driver log** page of the report says it too, under **While you recorded**. That part is only there if the log holds something about your devices.

The desktop file picker starts in `Documents\openhouse reports` when that folder exists. Walkthrough asks Windows where your Documents and Downloads folders are, so it also finds them in OneDrive or on another drive. A folder on a network drive is not used.

In Downloads, Walkthrough looks for `lhtool.exe` in folders whose name starts with `openhouse`, also when Windows **Extract All** puts the release in a folder inside another folder. A release you extracted somewhere else has to be chosen by hand.

By default, `run` creates the report folder in the folder you run it from. Use `--out` to put it elsewhere. Replay needs about 2.2 GB of temporary disk space per recorded hour, plus space for input copies.

Preflight reads the release's `BUILD.json` beside the executable or above its `apps` folder, or `VERSION.txt` in the same folders when `BUILD.json` is missing or unreadable, and the zip's `info.txt`. It never starts a tool to learn its version. A build from modified sources (a version ending in `-dirty`) is shown as `modified`, for example `lhtool 1.2.3 (1a2b3c4, modified)`.

### How Walkthrough picks a replay tool

If you leave out `--lhtool`, Walkthrough checks `OPENHOUSE_HOME`, the install folders, `PATH` and extracted releases in Downloads. It checks newer Downloads folders first.

**Zip with a version in `info.txt`.** Reports and video exports both prefer an exact version and build match. If none matches, Walkthrough tries these groups in order.

1. Tools at least as new as the recording, newest unmodified build first, then modified builds from newest to oldest.
2. Tools with an unknown version, in search order.
3. Older tools, newest first. If every tool is older, automatic report replay stops. Video can still try the older tool.

**Loose recording or zip without a version.** For both reports and video, Walkthrough uses your [openhouse driver](#side-loaded-openhouse-builds) as a guess. This also applies when you drop a recording and map together. A tool from that exact driver build goes first. A version alone, without a build hash, cannot establish a match.

If there's no match, replay continues. Walkthrough uses this order for the remaining tools or when it finds no openhouse driver.

1. Tools in `OPENHOUSE_HOME`, the openhouse install folders and on `PATH`, in search order.
2. Extracted releases in Downloads with a readable version, newest first.
3. Other extracted releases in Downloads, newest folder first.

If you see *This lhtool (X) is older than the recording (Y)* before a report, try a newer tool. To try the older one anyway, select it with `--lhtool` or **Advanced > Replay settings > Choose replay tool...**. Report replay warns you and continues with a selected or remembered tool. To use an alternative named in the warning, omit `--lhtool` or choose **Search for lhtool automatically**.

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

The command line and **Advanced > Replay settings** show your driver's version and whether the replay tool is from that build. If none matches, you may see this message on the command line. The app says which release zip to extract or which button to use.

> Your SteamVR driver is 1.0.5 (abcdef0). No lhtool.exe from that build was found. Select the lhtool.exe built with it, or set OPENHOUSE_HOME to a folder that has apps\lhtool.exe and the BUILD.json or VERSION.txt from that build.

With `--anonymize`, these messages show versions only, without build hashes or paths.

## Try another openhouse version

`lhtool.exe` replays a recording with the tracking code of its own openhouse version. In the app, **Overview > More detail > Another version** replays the open recording with your replay tool and with a second `lhtool.exe`, and compares the time without tracking.

1. Download the openhouse Windows release zip of the other version and choose **Extract All**. Walkthrough downloads nothing by itself.
2. Open your recording, go to **Overview > More detail > Another version** and choose **Choose the other lhtool.exe**. It is in the `apps` folder.
3. Wait for both replays. Each takes about as long as a fresh replay of the recording. The other version goes first, so one that cannot read your recording says so at once. **Cancel** ends the running one. For a recording longer than 15 minutes you can choose **First 10 minutes** under **More detail**.

Pick the `lhtool.exe` only from a release you trust: Walkthrough starts it on your PC.

**What is counted.** All time in which a version used no base station light for a quarter of a second or longer. That is a little more than the interruptions on **Overview**, which start when a version itself says *lost*. Versions differ in how long they bridge a gap before that, so *lost* alone would favour the more patient one. Trackers that look not worn are left out, and so is time in which a tracker sent nothing, because it was switched off or out of radio reach. Time when a tracker [was not worn](diagnostics.md#time-when-a-tracker-was-not-worn) is left out for both versions, and the answer says so.

**At the start.** Counting starts when both versions have found a tracker. If one of them needs up to 30 seconds longer, the card says so but does not count it: two real versions started 8 seconds apart, on all trackers. If it needs longer, or never finds the tracker, that time counts as without tracking. A tracker that only one of the versions knows is named and not compared. So is one that neither version found.

**When a difference counts.** Two replays from the same start usually give the same numbers. Chance shows when the start moves a little: we compared 72 pairs of replays of the same version that started 0.7 or 1.4 seconds apart, 2 minutes each, and they differed by up to 4.1 seconds. So a difference counts only when all of this is true:

- It is more than 5 seconds for all trackers together. With many interruptions the margin grows to 5% of the time without tracking. One interruption adds at most 1 second to it, so a controller that lies in a drawer does not hide what happened to a foot.
- It comes from at least three separate moments of about the same length that point the same way. More are needed when some point the other way, or when one is much longer than the rest. Moments less than 5 seconds apart count as one, also on different trackers: maybe somebody just stood in the way.
- It is more than twice the margin, or both versions were replayed again.

| Answer | Meaning |
|---|---|
| Better, Worse | The difference counts. The card also names trackers that went the other way. |
| About the same | The difference is within the margin. Single trackers can still differ by more than 5 seconds: the card names them. |
| Can't tell | The difference is close to the margin, it comes from too few moments, or the replays cannot be compared. The card says which. |

**Repeat both replays** helps when the difference is close to the margin. Each repeat starts 0.7 seconds later than the one before, so chance can show. The difference must then be larger than what each version differed from itself. A repeat adds no new moments, so when there were too few, try another recording.

If a version stops before the end of the recording, there is no answer. The card says where it stopped. An older version can meet something in a newer recording that it does not know.

**What this cannot show.** A replay is not the live session: SteamVR, a busy PC and settings of the other version are not part of it. The lights, base stations, radio and room map are those of the recording, so it cannot show what a version changes there. It does not tell how steady or exact the positions were. One recording is one session: try a second one before you decide.

These replays are never mixed with your reports or saved analyses. They are kept in memory until you open another recording.

## Reopen a recording

Choose **Advanced > Replay settings > Use saved analysis** to reuse an offline replay. Walkthrough checks the
recording and room map contents, the replay tool and options, SteamVR's
[size corrections](diagnostics.md#read-the-session-diagnostics), the analysis version and the
anonymization setting. The app shows the saved headline while it checks the recording.
It rebuilds the pages if you moved, deleted or edited the report or changed any input, including logs, placements or Timeline settings.

An analysis that beta 12 or earlier saved does not have the size corrections. So the first time you open such a
recording again, it is replayed once more. After that it opens quickly. On a PC without SteamVR's file the older
analysis is used, and Walkthrough only adds what that version did not read yet: battery reports and jumps.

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

## Options

- `--lhtool PATH` picks the replay tool. Without it, reports and video [prefer an exact build match](#how-walkthrough-picks-a-replay-tool) for a versioned zip. Only recordings without a version use the driver as a guess.
- `--out DIR` sets the report folder. The default for `run` is `<capture-name>-walkthrough`. With `--anonymize`, the default is `walkthrough-` followed by a random suffix. Choose a new folder outside your private library for each report.
- `--room PATH` selects a matching map for a loose recording. Zips always use their embedded map.
- `--scratch-dir DIR` puts temporary copies and replay output on a local drive with enough space. Walkthrough makes its temporary folders private to your account and removes them without following links or junctions. A link found there is removed as a link only. Anything it cannot remove, such as a file another program holds open, stays in place. Either way the run still succeeds, with a note on standard error, or in the desktop app's status line.
- `--open-index` opens the finished local report in your default browser on Windows.
- `--keep-scratch` keeps the recording copy, replay trace, and cache in the temporary folder for debugging. Keep those files private.
- `--reflections JSON` shows a precomputed reflections layer in the 3D room. Walkthrough does not include the analyzer that makes one.

### Replay speed

On Windows, `run`, `trim`, `video`, `compare` and `stations` accept `--replay-priority`.
Comparisons replay only the recordings that lack a linked report. The desktop app remembers
**Advanced > Replay settings > Replay speed** in `settings.json` for reports and trims.

| Replay speed | Windows priority | When to use it |
|---|---|---|
| `background` | Below Normal | Give other apps first use of the CPU. Can take about twice as long. |
| `normal` (default) | Normal | Share CPU time with other apps at normal priority. |
| `fast` | Above Normal | Give replay priority when the CPU is busy. |

With `normal` and `fast`, Walkthrough also asks Windows not to save energy on the replay. On a CPU with
efficiency cores, Windows otherwise runs it on those slower cores. `background` leaves that to Windows.

The setting affects scheduling. Recording timestamps and video playback speed stay the same.
Walkthrough requests eight room solver threads for offline replay. Set `LH_SOLVER_THREADS`
before starting Walkthrough to use your own thread count at any priority. Changing the speed
or thread count still allows reuse of a saved analysis.
