# Keep and compare sessions

Use a private catalog to connect a closed recording to its room map and reports. Nothing runs on a schedule. These commands work locally and leave the recording and zip unchanged.

## Did my change help?

In anonymous mode, the app hides your library. Turn off **Advanced > Replay settings > Hide device IDs and locations**, then reopen your private original recordings to compare them.

1. Pick **Try this test** on Overview, Room map, Trackers, Wireless or Reflections. Record two minutes of a routine that includes the problem move. Did you move or add a base station? Then record at least 15 minutes each time.
2. Open the recording. On **Trackers**, check what you wore. Choose a tracker and its placement, then **Save placement privately**. This adds the recording to your library too. If all placements look right, you can just choose **Did my change help?** on Home and **Add open recording to library**.
3. Change one thing. Repeat the movement for the same time with the same trackers and map. Open the second recording and add it too.
4. On **Compare sessions**, choose **Use as Before** and **Use as After** on the recording cards. The number on each card matches the report selector. Check both tracker IDs and body parts, then choose **Confirm pair and compare**.
5. Read the changes below the two recordings. The first two lines show interruptions and seconds without tracking per tracked minute. Check both because fewer interruptions can still mean longer gaps. When both reports can tell, [time when the tracker was not worn](diagnostics.md#time-when-a-tracker-was-not-worn) is left out of both, and a line below the changes says how many interruptions and jumps that leaves out. When only one report can tell, all time counts in both. Repeat the test to see if the pattern holds. A line about jumps of 15 cm or more appears when both reports measured them and one has some. Two replays of the same recording can differ by a few, so a small difference reads **no clear change**. When the tracked times differ by more than a tenth, the line names the minutes and compares the jumps per minute.

To take a report out of the library, open **Private file links and recording details** on **Compare sessions**, pick the recording and choose **Remove report link**. No file is deleted.

For totals, choose **Compare sessions > Open comparison folder** in the app. Open `compare.html` in your browser and expand **Detailed measurements**.

The cards rate tracking and wireless for the whole recording. The comparison shows the selected tracker's tracking rates, missing motion samples and failed radio exchanges. Coverage and placement ratings cover the whole setup. Coverage needs usable light counts for every tracker at every station in both recordings. A missing measurement leaves that check **not comparable**.

**Light from two or more base stations** shows how much of the time at least two stations reached each body part, before and after. Use it after you moved or added a station. It appears even when a changed room map makes the rest **Not comparable yet**. Two different replay tools do not change it either, because Walkthrough reads the light from the recording itself. If the two reports count a different number of base stations and come from two replay tools, do not trust this part.

- **More** or **Less** means further apart than two ordinary days in a room where nothing was moved.
- **About the same** means at most two points apart.
- **Too close to call** lies in between. Ordinary days can differ that much, for example 100% one day and 70% another. Even two added stations can stay below the limit, so this does not mean that they did nothing. Compare more than one recording from before and after. Numbers that stay higher every time say more than one pair.
- **Can't tell** means too little time, a tracker that was missing for too long, or an unclear placement. Record at least 15 minutes each time. Each tracker needs 10 minutes in use with its motion samples arriving.

Time without light counts as fewer than two stations, even when the tracker lost its position. Time when a tracker [was not worn](diagnostics.md#time-when-a-tracker-was-not-worn) does not count when both reports can tell. A body part marked **Possibly** is neither confirmed nor [shown by the recording](diagnostics.md#how-walkthrough-knows-the-body-part). Shared reports compare only body parts without that mark in both. A difference does not show why, because how and where you move matters too, for example sitting on the floor. Older reports compare without this part. To get it, open the recording again and add it to the library.

**Not comparable yet** means the recordings cannot support a fair comparison. Both reports must come from the same replay tool: two versions can count different interruptions in the same recording. Open both recordings again when the comparison says that two tools made them. Shared copies do not keep which file the tool was, so there the comparison says that it cannot verify this. Use distinct recordings and the original room maps with identifiable stations. Check every tracker's placement, including left and right. A tracker that hardly moved in both recordings looks not worn. It is left out of that check, and the comparison says so. If you wore it, for example while sitting still, confirm its placement. Keep the trackers connected and record at least one minute of tracked movement on each selected tracker. Compare runs with similar recording lengths and tracking times. For each of these measures, the longer time can exceed the shorter by up to 10%. A change alone cannot establish a cause.

**Private placements** are tied to the recording hash. The library keeps confirmations separately from guesses and from body parts that Walkthrough recognized. A correction applies to comparisons immediately. If the open report still shows earlier placements, **Save a copy** requires an updated report. Choose **Save and rebuild report**, then return to **Save a copy**. Earlier reports stay unchanged. After restarting the app, open the library before opening the recording to reuse the placements. Reports still follow your saved analysis and replay speed settings. Use `--catalog library` with `run` or `compare` to use these placements from the command line. Shared copies use anonymous devices and standard body roles. Anonymous mode hides the private library.

## Start a catalog

Run the examples from the Walkthrough source folder. Substitute your own filenames. Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead. Leave out `--report` if you have yet to [build a report](command-line.md#run-one-report).

```powershell
python -m walkthrough catalog add captures\baseline.zip --report check-01 --catalog library
python -m walkthrough catalog add captures\repeat.zip --report check-02 --catalog library
python -m walkthrough catalog list --catalog library
python -m walkthrough catalog show a1b2c3 --catalog library
```

Use a dedicated folder for the catalog. The default is `catalog` under the Walkthrough output root. Put recordings in `captures` and give reports and comparisons their own sibling folders.

Walkthrough checks the destination folder, its parents and its contents before writing the catalog or saving a comparison. The folder cannot be inside, equal to or contain a report folder, a Walkthrough scratch folder or a folder holding recordings. This includes uncataloged `.lhraw` and `.lhraw.gz` copies and report zips with embedded recordings. Walkthrough checks zip member names without extracting anything. An unreadable zip blocks the write. Choose a direct local path without symlinks, junctions or network shares. A refusal names the type of conflict.

Use a unique hash prefix from the list in place of `a1b2c3`. The private file is `library\sessions.json`. Without `--catalog`, the catalog commands use `%LOCALAPPDATA%\Walkthrough\Reports\catalog`. Keep that folder private. It contains local paths, hashes and measurements. Use `catalog list --anonymize` or `catalog show a1b2c3 --anonymize` for a summary that omits paths and identifiers. It names devices by a letter per session and their body role (`session 1 device A`, `right knee`), never by tracker number, because tracker numbers in an anonymized report come from that report alone.

The catalog uses `walkthrough.catalog` version 2. The optional `confirmed_roles` field maps private device IDs to body roles per recording. Catalogs without that field still load. Older apps that reject unknown fields will need an update to open a library with confirmations. Each writer reads the latest version under an exclusive lock and replaces the file in one step. The lock file `.sessions.lock` stays in the folder, and the lock ends with the process that holds it. Retry if another program locks the catalog. Walkthrough leaves foreign files, older versions, duplicate keys and unknown fields untouched. To rebuild, choose a fresh folder and re-add the recordings and their reports. Keep the old folder intact.

Listing, viewing and comparing never run these placement checks. They work even if the catalog folder is no longer a safe place to write. `catalog add` reads its recording and report like replay does: local disks only, with links followed to their local target, which is the path it stores. Stored paths never reserve space. A moved, missing, linked, network or unrecognized file appears as **unverifiable**. Walkthrough skips those paths when counting copies or offering reports to compare. Add a moved recording again at its new location.

- The key is the SHA-256 of the recording member's bytes. Repacking the same member or adding its loose copy finds the existing session. Recompressing the recording itself can change its hash.
- The list and detail views recheck the recording bytes at each known location. This can take time for large files. While the app runs, its library page reads a file again only if its size or modified time changed, or if it changed in the last two minutes. `copies` counts distinct files that still match, including zip members. Hard links and extra report links do not increase the count. Missing, changed and unverifiable sources appear under `stale_sources`. The private detail view keeps the history of source, map and report links under `bindings`. Re-add a renamed file at its new path. A file count cannot confirm an independent backup.
- Capture time comes from a standard recording filename. For a recent capture ending in `-last`, the start is estimated from the end and duration. An unknown time stays blank. Duration runs from the first positive report timestamp through the final 0.1-second bin, as in the report. Device aliases belong to one recording.
- A zip supplies its embedded room map and the openhouse version from `info.txt` when available. For a loose `.lhraw` or `.lhraw.gz`, use `--room matching\roommap.json` or keep a matching map beside it. The catalog groups an explicitly selected map with nearby maps. Without either, replay intake checks the current saved room. Verify that fallback before comparing. If no map is available, you can still catalog a loose recording. Replay needs the map.
- Different source map files for identical recording bytes trigger **MAP MISMATCH** in the catalog. The catalog keeps both bindings. This file check includes formatting. Use **Compare sessions** to check the measured room. The replay tool can update its working copy, so new private reports record the original map hash separately.
- A recording that was cut off shows **CUT OFF** in `catalog list` and `"cut_off": true` in `catalog show` and the anonymous summary, and its card in the app says so. The library learns this from a verified linked report, so a recording without one shows nothing. The library file itself stores nothing new.
- If the room map is malformed, the catalog keeps the recording and flags the map. Check `map_invalid_reason` under the affected binding in `catalog show`. Each base needs three finite position coordinates and a finite unit quaternion. Check the saved map before replay. A zip that lacks the map file altogether still fails intake.
- Supply a private report folder with `--report`, or put it beside the source as `SOURCE-walkthrough` using the stem without the extension. The recording hash must match. Walkthrough also checks the original map hash when present. Re-add the source to link a later report. The detail view lists the longest replay loss and the ten-second bin with the most missing samples per affected device. An open loss has no known duration.

In **Compare sessions**, choose a catalog folder or open the default library. Use **Private file links and recording details** to inspect the sources and reports. Refresh to check the files again. Comparing two verified reports creates a separate comparison and leaves the catalog unchanged.

If a report moves or becomes unavailable, remove its link using the path from `catalog list`. This also clears the intervals from that report. The recording, other links and report files stay intact.

```powershell
python -m walkthrough catalog unlink a1b2c3 --report check-01 --catalog library
```

## Compare two sessions

Check **Tracker placement** against what you wore. Even if the labels look identical, you must confirm the mapping. Choose a new output folder for each comparison.

```powershell
python -m walkthrough compare check-01 check-02 --confirm-role "left foot" --out turns --anonymize
python -m walkthrough compare demo-a demo-b --map "A:Tracker 11=B:Tracker 11" --out demo-change --anonymize
python -m walkthrough compare captures\baseline.zip captures\repeat.zip --report-a check-01 --report-b check-02 --confirm-role head --out head-check
```

- A confirmed role must identify exactly one device on each side. The flag confirms your review even when Walkthrough guessed the role. With `--map`, use each report's exact device key. Repeat either flag for more pairs. A device can appear only once. Never infer a physical match from anonymous numbers.
- The zip example verifies each recording's bytes against its private report. With `--report-a` or `--report-b`, the linked report supplies that side's solved map and measured channels. Verify that you chose the intended report if the same recording has several maps. Omit the linked reports to replay zips with the usual preflight and optional `--lhtool`. Close SteamVR before replay. Report folders alone require no replay.
- Keep all JSON files from one run together, `timeline.json` included. Walkthrough checks the schema, recording title, session ID, which comes from tracked positions, and run ID, which covers the run's JSON files. JSON files from two runs with identical positions are refused when anything in them differs, such as the tracking losses. **HTML pages are only checked for the Walkthrough schema tag**, so a page from another run can pass. **Save a copy** refuses a 3D room page from another run and rebuilds the other pages from the JSON files. Rebuild the set if its origin is uncertain.
- Save the output in a new folder outside any catalog, report, scratch or recording folder. Walkthrough checks only this destination. The inputs are read and left unchanged.
- Read `compare.html` or `compare.json`. Both name the trackers in pair order and each base station by its channel, never by a serial number. A station without a known channel has a letter, such as **Base station K**: the one it has in that report with device IDs hidden, or in A when both recordings know the station. When two or more such stations are missing from the room map, their letters can differ from that report. When another station took over a channel in between, the two are called **7a** and **7b**. The pages of an older report with hidden IDs call a station without a known channel **Base 2** instead. Add `--anonymize` to hide local console details too. Differences are **B minus A**. Percentage differences are percentage points. Missing values are unknown.
- Device minutes use fresh-pose seconds from **Tracker placement**. Role totals add matched device minutes. Metrics cover the whole session, so use comparable activities and durations.
- Wireless counts show missing and expected samples. Replay loss counts include open losses. Total duration is unknown if any loss remains open. Loss rates use tracked minutes. When both reports can tell when the tracker was worn, `worn_time` is true: then the losses, their seconds, the jumps and the tracked minutes cover only that time, `left_out` counts the interruptions left out of each side, and `left_out_jumps` the jumps of 15 cm or more. Otherwise all of them count on both sides. Rejection runs come only from replay with matching parsed and raw counts. Laser splits count assessed device/base pairs. Base coverage uses adjusted seen and expected sweeps and the report's existing minimum. Unidentified stations remain separate across sessions.
- The comparison skips partial receiver readings that start before the recording. It averages complete 30-second windows with at least 15 seconds of position data. Both runs need the same number of windows, with matching start times within three seconds and successive starts at least 27 seconds apart. The single-recording average may include partial windows. An unmeasured motion signal stays unknown.
- Both outputs show the same room result (`room.status` in JSON). **Same** means the parsed station data match. **Differs** lists changes in base count, measured channels, poses or physical IDs. **Unknown** explains missing or ambiguous evidence, including unmeasured or duplicate channels and older reports without rotations. A known difference can still be reported alongside missing evidence.
- Each station contributes its measured channel and map-frame pose. Poses match when every position coordinate agrees within 0.002 m and every rotation matrix entry within 0.0005, because each replay fits the stations again. Private reports skip stations that neither recording saw. A change of map origin can change the result. Formatting, station order and file hashes have no effect.
- Private reports compare known station IDs even if another ID is missing. Unidentified stations stay separate. A channel swap across unchanged poses counts as a channel change. Matching anonymous maps cannot establish physical identity, but two shared reports from one room do show the same station positions. A shared report has its own session ID, so it cannot be matched to your private report by that ID. Someone who holds the private report can still match the two by the paths.
- The technical verdict is **inconclusive** whenever the summary says **Not comparable yet**. Even a descriptive comparison needs repeats and controls to support a cause.

## Disk inventory

```powershell
python -m walkthrough catalog disk captures reports scratch
```

This command prints a **DRY-RUN** table only. It never deletes, moves or changes files. It skips symlinks and junctions and totals unique bytes by full file hash. The duplicate columns distinguish identical files from identical recording members in different zips. Multiple hard links count as one file.

Walkthrough labels a report **regenerable** only when all seven JSON files, `timeline.json` included, agree on the session ID, run ID and title and all nine HTML pages and seven JSON files pass their SHA-256 checks. Each digest covers the filename, session ID and exact file bytes excluding the digest field or tag. A missing file, an edit or an older report without digests makes the whole set **unknown / keep**. These checks detect edits but cannot establish authorship. JSON files and the 3D room page also carry a run ID, but the other pages of two runs that share the same position hash and title cannot be told apart.

With `run --keep-scratch`, Walkthrough marks the new scratch folder and writes `walkthrough-scratch.json` at the end of a successful run. The manifest lists relative paths, sizes and SHA-256 hashes for the marker, replay files, staged reports and any extracted inputs. Scan the entire retained folder. Only a matching set with no extra files qualifies the replay cache, trace and console logs as **scratch / regenerable**. Old or incomplete scratch, edits, unreadable files and unexpected links leave the run **unknown / keep**. Standalone comparisons and other uncertain files stay **unknown / keep**. Keep original captures and companions. Different logs and maps can matter. Rebuilding reports or scratch requires the inputs and compatible tools. The table cannot verify your backups.
