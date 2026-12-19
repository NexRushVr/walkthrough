# Keep and compare sessions

Use a private catalog to connect a closed recording to its room map and reports. Nothing runs on a schedule. These commands work locally and leave the recording and zip unchanged.

## Start a catalog

Run the examples from the Walkthrough source folder. Substitute your own filenames. Leave out `--report` if you have yet to [build a report](../README.md#run-one-report).

```powershell
python -m walkthrough catalog add captures\baseline.zip --report check-01 --catalog library
python -m walkthrough catalog add captures\repeat.zip --report check-02 --catalog library
python -m walkthrough catalog list --catalog library
python -m walkthrough catalog show a1b2c3 --catalog library
```

Use a dedicated folder for the catalog. The default is `catalog` under the Walkthrough output root. Put recordings in `captures` and give reports and comparisons their own sibling folders.

Walkthrough checks the destination folder, its parents and its contents before writing the catalog or saving a comparison. The folder cannot be inside, equal to or contain a report folder, a Walkthrough scratch folder or a folder holding recordings. This includes uncataloged `.lhraw` and `.lhraw.gz` copies and report zips with embedded recordings. Walkthrough checks zip member names without extracting anything. An unreadable zip blocks the write. Choose a direct local path without symlinks, junctions or network shares. A refusal names the type of conflict.

Use a unique hash prefix from the list in place of `a1b2c3`. The private file is `library\sessions.json`. Without `--catalog`, the catalog commands use `%LOCALAPPDATA%\Walkthrough\Reports\catalog`. Keep that folder private. It contains local paths, hashes and measurements. Use `catalog list --anonymize` or `catalog show a1b2c3 --anonymize` for a summary that omits paths and identifiers. It names devices by a letter per session and their body role (`session 1 device A`, `right knee`), never by tracker number, because tracker numbers in an anonymized report come from that report alone.

The catalog uses `walkthrough.catalog` version 2. Each writer reads the latest version under an exclusive lock and replaces the file in one step. The lock file `.sessions.lock` stays in the folder, and the lock ends with the process that holds it. Retry if another program locks the catalog. Walkthrough leaves foreign files, older versions, duplicate keys and unknown fields untouched. To rebuild, choose a fresh folder and re-add the recordings and their reports. Keep the old folder intact.

Listing, viewing and comparing never run these placement checks. They work even if the catalog folder is no longer a safe place to write. `catalog add` reads its recording and report like replay does: local disks only, with links followed to their local target, which is the path it stores. Stored paths never reserve space. A moved, missing, linked, network or unrecognized file appears as **unverifiable**. Walkthrough skips those paths when counting copies or offering reports to compare. Add a moved recording again at its new location.

- The key is the SHA-256 of the recording member's bytes. Repacking the same member or adding its loose copy finds the existing session. Recompressing the recording itself can change its hash.
- The list and detail views recheck the recording bytes at each known location. This can take time for large files. `copies` counts distinct files that still match, including zip members. Hard links and extra report links do not increase the count. Missing, changed and unverifiable sources appear under `stale_sources`. The private detail view keeps the history of source, map and report links under `bindings`. Re-add a renamed file at its new path. A file count cannot confirm an independent backup.
- Capture time comes from a standard recording filename. For a recent capture ending in `-last`, the start is estimated from the end and duration. An unknown time stays blank. Duration runs from the first positive report timestamp through the final 0.1-second bin, as in the report. Device aliases belong to one recording.
- A zip supplies its embedded room map and the openhouse version from `info.txt` when available. For a loose `.lhraw` or `.lhraw.gz`, use `--room matching\roommap.json` or keep a matching map beside it. The catalog groups an explicitly selected map with nearby maps. Without either, replay intake checks the current saved room. Verify that fallback before comparing. If no map is available, you can still catalog a loose recording. Replay needs the map.
- Different source map files for identical recording bytes trigger **MAP MISMATCH** in the catalog. The catalog keeps both bindings. This file check includes formatting. Use **Compare** to check the measured room. The replay tool can update its working copy, so new private reports record the original map hash separately.
- If the room map is malformed, the catalog keeps the recording and flags the map. Check `map_invalid_reason` under the affected binding in `catalog show`. Each base needs three finite position coordinates and a finite unit quaternion. Check the saved map before replay. A zip that lacks the map file altogether still fails intake.
- Supply a private report folder with `--report`, or put it beside the source as `SOURCE-walkthrough` using the stem without the extension. The recording hash must match. Walkthrough also checks the original map hash when present. Re-add the source to link a later report. The detail view lists the longest replay loss and the ten-second bin with the most missing samples per affected device. An open loss has no known duration.

In **Sessions**, choose a catalog folder or load the default, then select a recording to inspect its sources and reports. Refresh to check the files again. With two verified reports, pick both devices and confirm the pair. This creates a separate comparison and leaves the catalog unchanged. Anonymous mode hides the private catalog.

If a report moves or becomes unavailable, remove its link using the path from `catalog list`. This also clears the intervals from that report. The recording, other links and report files stay intact.

```powershell
python -m walkthrough catalog unlink a1b2c3 --report check-01 --catalog library
```

## Compare two sessions

Check the Body page and what you wore. Even if the labels look identical, you must confirm the mapping. Choose a new output folder for each comparison.

```powershell
python -m walkthrough compare check-01 check-02 --confirm-role "left foot" --out turns --anonymize
python -m walkthrough compare demo-a demo-b --map "A:Tracker 11=B:Tracker 11" --out demo-change --anonymize
python -m walkthrough compare captures\baseline.zip captures\repeat.zip --report-a check-01 --report-b check-02 --confirm-role head --out head-check
```

- A confirmed role must identify exactly one device on each side. The flag confirms your review even when the Body page guessed the role. With `--map`, use each report's exact device key. Repeat either flag for more pairs. A device can appear only once. Never infer a physical match from anonymous numbers.
- The zip example verifies each recording's bytes against its private report. With `--report-a` or `--report-b`, the linked report supplies that side's solved map and measured channels. Verify that you chose the intended report if the same recording has several maps. Omit the linked reports to replay zips with the usual preflight and optional `--lhtool`. Close SteamVR before replay. Report folders alone require no replay.
- Keep all JSON files from one run together, `timeline.json` included. Walkthrough checks the schema, recording title, session ID, which comes from tracked positions, and run ID, which covers the run's JSON files. JSON files from two runs with identical positions are refused when anything in them differs, such as the tracking losses. **HTML pages are only checked for the Walkthrough schema tag**, so a page from another run can pass. Share refuses a 3D room page from another run and rebuilds the other pages from the JSON files. Rebuild the set if its origin is uncertain.
- Save the output in a new folder outside any catalog, report, scratch or recording folder. Walkthrough checks only this destination. The inputs are read and left unchanged.
- Read `compare.html` or `compare.json`. Both always use fresh aliases in pair order. Add `--anonymize` to hide local console details too. Differences are **B minus A**. Percentage differences are percentage points. Missing values are unknown.
- Device minutes use the Body page's fresh-pose seconds. Role totals add matched device minutes. Metrics cover the whole session, so use comparable activities and durations.
- Wireless counts show missing and expected samples. Replay loss counts include open losses. Total duration is unknown if any loss remains open. Loss rates use pose minutes. Rejection runs come only from replay with matching parsed and raw counts. Laser splits count assessed device/base pairs. Base coverage uses adjusted seen and expected sweeps and the report's existing minimum. Unidentified stations remain separate across sessions.
- Both outputs show the same room result (`room.status` in JSON). **Same** means the parsed station data match. **Differs** lists changes in base count, measured channels, poses or physical IDs. **Unknown** explains missing or ambiguous evidence, including unmeasured or duplicate channels and older reports without rotations. A known difference can still be reported alongside missing evidence.
- Each station contributes its measured channel and map-frame pose. Position coordinates are rounded to the nearest 0.001 m and rotation matrix entries to the nearest 0.0001. Values in the same rounding bin match. A change of map origin can change the result. Formatting, station order and file hashes have no effect.
- Only two private reports with physical station IDs can compare those IDs. Otherwise Walkthrough compares channel and pose assignments and keeps station metrics separate. A channel swap across unchanged poses counts as a channel change. A matching anonymous map cannot prove that the same physical hardware was used.
- Fewer than 60 pose seconds on either side, inconsistent or unknown roles, missing tracking evidence, duplicate recordings or detected room changes make the verdict **inconclusive**. The one-minute minimum is a screening rule. Even a descriptive comparison needs repeats and controls to support a cause.

## Disk inventory

```powershell
python -m walkthrough catalog disk captures reports scratch
```

This command prints a **DRY-RUN** table only. It never deletes, moves or changes files. It skips symlinks and junctions and totals unique bytes by full file hash. The duplicate columns distinguish identical files from identical recording members in different zips. Multiple hard links count as one file.

Walkthrough labels a report **regenerable** only when all seven JSON files, `timeline.json` included, agree on the session ID, run ID and title and all nine HTML pages and seven JSON files pass their SHA-256 checks. Each digest covers the filename, session ID and exact file bytes excluding the digest field or tag. A missing file, an edit or an older report without digests makes the whole set **unknown / keep**. These checks detect edits but cannot establish authorship. JSON files and the 3D room page also carry a run ID, but the other pages of two runs that share the same position hash and title cannot be told apart.

With `run --keep-scratch`, Walkthrough marks the new scratch folder and writes `walkthrough-scratch.json` at the end of a successful run. The manifest lists relative paths, sizes and SHA-256 hashes for the marker, replay files, staged reports and any extracted inputs. Scan the entire retained folder. Only a matching set with no extra files qualifies the replay cache, trace and console logs as **scratch / regenerable**. Old or incomplete scratch, edits, unreadable files and unexpected links leave the run **unknown / keep**. Standalone comparisons and other uncertain files stay **unknown / keep**. Keep original captures and companions. Different logs and maps can matter. Rebuilding reports or scratch requires the inputs and compatible tools. The table cannot verify your backups.
