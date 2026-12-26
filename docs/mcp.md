# Walkthrough over MCP

Connect an AI client to the same offline analysis that builds the Walkthrough reports. The server contains no model and needs no local model. The client chooses tools, interprets the results and presents the answer. Walkthrough does the calculations.

**Privacy depends on your client.** The server works locally over standard input and output (stdio). Nothing leaves the machine unless your AI client sends it to its model provider. Check the client's permissions, logging and data policy first. Even a path you type into chat can be sent. Use an approved local-only client for private data.

## Connect a client

In the Python environment your client will use, choose one source for Walkthrough. The package with the same name on PyPI is unrelated. Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

- From the source checkout, run `python -m pip install ".[mcp]"` in the folder containing `pyproject.toml`.
- With Git available, run `python -m pip install "walkthrough[mcp] @ git+https://github.com/NexRushVr/walkthrough"`. This works once a release with the MCP server is published to that repository. Until then it installs a build without `python -m walkthrough mcp`, so use the source checkout.

The `[mcp]` extra adds the official MCP Python SDK 2.x and installs the `walkthrough` command used in the client settings below. The normal CLI still needs only NumPy.

Have the client launch the server. It waits for MCP messages on stdin. There is no listening port or browser window.

### Claude Code

```sh
claude mcp add walkthrough -- python -m walkthrough mcp
```

### Claude Desktop

Merge this entry into the client's MCP configuration. If the desktop client cannot find the command, set `command` to the full path of the installed Walkthrough executable.

```json
{
  "mcpServers": {
    "walkthrough": {
      "command": "walkthrough",
      "args": ["mcp"]
    }
  }
}
```

### Generic stdio client

Select stdio, set the executable to `walkthrough` and supply `mcp` as the first argument. For example, a client that accepts a launch object can use this configuration after you replace the example paths.

```json
{
  "transport": "stdio",
  "command": "walkthrough",
  "args": ["mcp", "--root", "D:/Review/Copies", "--output-root", "D:/Review/Reports",
           "--lhtool", "D:/Tools/openhouse/apps/lhtool.exe"]
}
```

Use the same options after `python -m walkthrough mcp` in Claude Code or after `"mcp"` in the Desktop `args` list.

## Try the demo example

Ask the client to call `preflight` with `{"source":"demo"}`, then `run_report` with the same input. No replay executable is needed. Poll `job_status` with the returned `job_id` until the state is `complete`, `failed` or `cancelled`. Use the completed job's relative `report` directory in `get_findings`. Look for the right foot's four-second tracking loss and compare the left foot. The `index` path opens the same report locally.

All [21 analysis prompts](ai-prompts.md) are available by name from P01 through P21. Each includes the shared safety instructions and suggests relevant tools. Try P09 for a tracking loss. Prompts may require additional evidence or your judgment. Selecting a prompt does not run a tool.

## Choose the files the client can use

- The default read and write folder is Walkthrough's `%LOCALAPPDATA%\Walkthrough\Reports`. Change it with `--output-root`. Relative tool paths start there.
- Add `--root DIR` once per extra **read-only** input directory. Give tools absolute paths for those copies. Grant only folders you intend to share. Use physical local directories without symlinks, junctions or network paths. Keep inputs closed and unchanged during analysis.
- For recordings, set `--lhtool` at launch to a trusted matching or newer [release executable](command-line.md#which-three-zips-do-i-need). A tool call cannot select a program. Use a report zip with its embedded map, or supply a copied matching `roommap.json` beside a loose recording or via `room`. For an extracted report, grant the parent containing the recording, config and log directories.
- Replay refuses to run while SteamVR is active. The server never closes SteamVR. Existing reports and the demo can be read without replay.

## Tools

| Tool | What to request |
| --- | --- |
| `preflight` | Check a `source`, optional `room`, replay compatibility, duration and scratch space. Use `demo` for a synthetic check. `checks` says so if the recording was cut off. |
| `run_report` | Queue a report for a source in a new directory. Optional `pre_roll` and `post_roll` set Timeline buffers for recordings. |
| `job_status`, `cancel_job` | Check progress or request cancellation by `job_id`. Cancellation takes effect at a safe stage. Check the final state. A finished job has `messages`: fixed sentences about the recording, such as that it was cut off or that its driver log is incomplete, or an empty list. |
| `get_findings` | Read the symptom-first findings from a report directory. Each row contains the finding, role text and role link. |
| `get_section` | Read one JSON section by name. Choose `body_roles`, `loss_map`, `occlusion_map`, `light_planes`, `driver_log`, `timeline` or `role_map`. `body_roles` has `"cut_off": true` when the recording was cut off and the report covers only the part that was saved. Its `replay_tool` and `live_openhouse` say [which versions the report comes from](reports.md#what-the-pages-show). In `body_roles`, `health` holds each tracker's [stored sensor layout](diagnostics.md#is-one-tracker-different-from-the-rest) against the others of its model. Reports made before that check have no `health`. `battery` holds each device's [charge, charging and drain](diagnostics.md#did-my-batteries-last): `power` lists when it was charging and `levels` when its percentage changed, both in recording seconds. Reports made before that have no `battery`. In `driver_log`, `worn` lists the times each device [was not worn](diagnostics.md#time-when-a-tracker-was-not-worn). An interruption with `worn_s` 0 lies in such a time and does not count. Another `worn_s` is the part of it in seconds that counts, and without `worn_s` all of it counts. `judged` false means that nobody can tell when that device was worn, so all of its time counts. `radio_link` rows with `worn_only`, and `worn` in the devices of `while_recording`, hold the numbers without that time. `not_received` names the trackers [that SteamVR did not get](diagnostics.md#while-you-recorded). `no_position` names those [that the replay never found](diagnostics.md#a-tracker-got-no-position). `jumps` counts only worn time too: `left_out` holds the rest. `role_map` leaves such times out: `not_worn` holds their seconds and interruptions. |
| `timeline`, `suggest_clips` | Read the recording-clock activity data or ranked clips and highlights. Check the buffers before trimming. A nonzero `unplaced_problems` counts problems the driver log gives without a recording time, so no clip covers them. |
| `trim` | Write a new private zip with `source`, `out`, and `start` and `end` in recording seconds (end excluded). Alternatively use a one-based `clip` number or `active_only` with a new directory. `out` must be a new name inside the `clips` folder of the output root, such as `clips/new.zip` or `clips/run1`. Other destinations are refused. Match the Timeline buffers. Review each clip's `actual` bounds and any `messages` before sharing. |
| `catalog_add` | Register a copied source and optionally its matching private `report` without replay. A loose recording without a map is added with `map_missing` and a warning in `warnings`. Supply a matching map before replay. Check for map conflicts. `warnings` repeats what `python -m walkthrough catalog add` prints. Only a private report can be linked, as described under [linking reports](#linking-reports-to-the-catalog). |
| `catalog_list`, `catalog_show` | List sessions or pass the returned `session` number. Anonymous results are the `catalog list --anonymize` summary. It names each worst-interval device by session and letter with its body role, such as `session 1 device A` and `right knee`, never by tracker number. Identifier mode adds the hash, stored paths and `bindings`, as in `catalog show`. A session has `"cut_off": true` when a verified linked report says its recording was cut off. |
| `compare_sessions` | Supply report directories `a` and `b`. Confirm `mappings` such as `["A:Tracker 3=B:Tracker 2"]` or unique `roles` such as `["left foot"]`. Equal labels alone prove nothing. Read `verdict`, `reasons` and `warnings`, which name a side whose recording was cut off. A pair with `worn_time` true counts interruptions and jumps only while the tracker [was worn](diagnostics.md#time-when-a-tracker-was-not-worn), and `left_out` and `left_out_jumps` say how many that leaves out of each side. `base` names a station as an anonymized report does: `Base ch` and its channel, or a letter such as `Base K` when the channel is not known. When both reports measured it, `summary.two_stations` says how much of the time [two or more base stations](sessions.md#did-my-change-help) reached each body part. Set `out` to a new folder to also save `compare.json` and `compare.html`; `saved` then names it. |
| `disk_inventory` | Dry run over `folders`. Check listed and unique bytes. Matching group numbers identify equal files, captures or physical files. An unreadable file has no groups and counts under `unreadable`. Anonymous results omit paths. Every file is read, so a large recordings folder takes minutes. See [long calls](#long-calls). |
| `radio_summary` | Read Walkthrough's saved [radio history](radio-history.md) as the app and page show it, the newest 90 days: readings, days with readings, per receiver day and evening channel readings and sync health, and per period `enough_for_split` with `split_reasons` and `split`, the same answer as `python -m walkthrough radio suggest`, with each estimate followed by how many of the home's five channels were measured. To apply openhouse's channel rules it reads `%APPDATA%\lh\settings.json` read only; if that file cannot be read, the reason says so. Read only: it never reads openhouse's logs or changes the history. Anonymous results name receivers `Receiver A`, `Receiver B` and so on and contain no dates; identifier mode adds the serials and the `first` and `last` reading times. |
| `ab_compare` | Score existing pose CSV `files` in order. Set `still` for stationary jitter. Each available run includes `duration_s`, `hz`, the CLI `warning` and its full `summary` alongside the metrics. Keep the warning with the numbers. Missing metrics are null. |

Both `run_report` and `trim` accept an optional `replay_priority` for the Windows replay process.
Use `background` (Below Normal), `normal` (the default) or `fast` (Above Normal).
The choice applies to that request, including any clip validation retries.
The demo and unvalidated manual cuts skip replay.

### Long calls

`run_report` is a job: it returns at once, and `job_status` and `cancel_job` follow it. Two other tools do their work inside the call.

- `disk_inventory` reads every file in the folders once. While that pass runs, another call with the same folders joins it instead of starting a second one, and for a minute after it ends the same call returns the same result without reading the files again, unless a file in the folders was added, changed or is gone. A call waits up to 45 seconds; if the pass needs longer, the error says the inventory is still reading files, and calling again within a minute, with the same folders, waits for the rest. Cancelling the request stops the pass, unless another call is still waiting for it. A pass nobody asks about for a minute stops by itself. Other folders wait until the running pass has ended.
- `trim` with validation replays the clip inside the call, so it can take as long as that replay. Set `no_validate` for a quick cut, or use a client that allows long tool calls.

### What each trim includes

The `clips` list follows output order. Each entry gives its `clip` number and three intervals with `start_s` and exclusive `end_s` on the recording clock.

- `requested` gives your explicit interval or the selected Timeline interval for a numbered or active clip.
- `comparison` includes the requested pre-roll and post-roll. Replay checks this interval unless you set `no_validate`.
- `actual` describes the whole private recording, including any extra `warmup_s` needed to match the original replay. For example, a request for seconds 10 through 12 with 10 seconds of warm-up writes seconds 0 through 12, excluding 12.

Check `parity` and `details` for each clip. A pass includes sample, transition and pose counts and the maximum position error. A skipped check is labeled `unvalidated`. `messages` repeats other lines `python -m walkthrough trim` prints, such as the `active_only` warning that some problem events have no time on the recording clock, so a skipped quiet stretch may still contain one, or that the recording was cut off.

### Reading results

Each tool returns one JSON text block under 20 KB. Check `mode` and read `data` or `error`. Errors name the tool parameters, such as `out`, `mappings` and `roles`, or the launch options only the person running the server can change. A call with a wrong argument says which argument is missing, unknown, of the wrong type or out of range, using only the names and limits of the tool's own schema, never the value that was sent. A report name that leads to no report is answered with the report folders `run_report` has made in the output root, newest first. In anonymous mode an error repeats Walkthrough's own message only if it contains no path, drive, quoted value, device serial or device name. Otherwise the error is a generic message. For a large result, collect `json_chunk`, repeat the same call with `cursor` set to `next_cursor` and continue until it is null. Concatenate the decoded strings before parsing the JSON. The server keeps the last four paged results in memory. Restart a read if its cursor expires. Paging a trim reads the saved response. If it expires, check `info.txt` and `validation.txt` in each new zip. Jobs and cursors belong to one server process.

## Safety and sharing

Recordings and existing reports stay read-only. There are no delete, move, settings, live capture or hardware tools. Reports, private trims, comparisons, the catalog and working files are written under the output root, and the server removes its own temporary work afterwards. Keep enough space for a full replay.

The server also uses Walkthrough's private [saved analyses](recordings-and-replay.md#reopen-a-recording) across restarts. These live separately in `%LOCALAPPDATA%\Walkthrough\Analyses` and can contain raw identifiers even in anonymous mode. Keep this folder outside the roots you grant. Start `python -m walkthrough mcp --no-cache` to disable both reading and saving. In the app, choose **Advanced > Replay settings > Clear saved analyses** to remove them.

The output root, each destination folder and the server's working folders are checked again during long jobs, on every progress step, replay second and copied chunk, and right before a report or clip is published. If one has moved or become a link, the job stops and publishes nothing there. On Windows the server also keeps those folders open while it writes, so they and their parents cannot be renamed, deleted or replaced by a link until it finishes. The replay, intake and page folders that the analysis creates inside a working folder are held the same way. Other subfolders, such as those the replay tool or a renderer makes for itself, are not. Cleanup of every temporary folder never follows a link: a link found there, or swapped in while cleanup runs, is removed as a link only, and anything that cannot be removed is left in place and reported. Like `python -m walkthrough run --scratch-dir`, the server still assumes no other program changes its output root while it runs: a local program that replaces an unheld subfolder with a link at the right moment can redirect temporary files written there. Give the server an output root that only you write to. Path checks cannot detect hard links. A hard link inside an allowed folder to a file elsewhere reads that file, so do not grant folders that contain hard links to private files.

The server writes only JSON-RPC messages to standard output. Walkthrough's progress lines and other prints go to standard error for the whole life of the server, also after a client disconnects while a job is finishing.

The catalog is `catalog/sessions.json` under the output root. With the default output root, it is the same file `python -m walkthrough catalog` uses without `--catalog`. `catalog_add` calls the same writer as `python -m walkthrough catalog add`, with its lock and [placement checks](sessions.md#start-a-catalog). The catalog folder and its parents cannot hold report files, recordings or report zips with embedded recordings. The server writes clips only inside `clips/` and reports into their own `report-` folders, so its own outputs never block the next add. The server cannot unlink or delete catalog entries. Use `python -m walkthrough catalog unlink`.

Reading the catalog runs no placement checks. The server refuses to read the catalog at all if the `catalog` folder or `sessions.json` is a link, junction or hard link, or lies outside the output root. A moved, missing, linked or network path stored inside the catalog appears as unverifiable. So does any stored path outside the allowed folders, which the server never opens. Keep the catalog and raw clips private.

A comparison folder from `compare_sessions` follows the same placement rule as `python -m walkthrough compare --out`. It cannot be inside, equal to or contain a catalog, report, scratch or recording folder, so `clips/` is refused too. Use a folder such as `comparisons/run1`.

Results default to `anonymized`. The server copies each report's JSON files into private temporary storage and checks the set as `python -m walkthrough compare` does. This includes the schema, the shared session ID and, when present, a `timeline.json` from the same session. `timeline` and `suggest_clips` need one. It then runs the same anonymizer as `run --anonymize` and Share on the copy, including their final identifier checks. Labels in a previously anonymized report survive only if its digest still verifies. The server never serves HTML. Only the person starting the server can enable `--show-identifiers`, which allows identifiers and paths and makes new recording reports private. Even anonymous reports describe motion and room geometry.

**Raw trims retain identifiers in both modes.** Never treat a clip as a sanitized export. Review the [sharing guidance](reports.md#before-you-share-a-report) before sending anything.

## Linking reports to the catalog

`catalog_add` links only a private report. The catalog proves the link with the recording hash that a private report stores. Anonymized reports omit it, so they cannot be linked, and the server says so. In the default anonymous mode, `run_report` writes anonymized reports. To link a report, ask the person running the server to build it with `--show-identifiers` set at launch, or with `python -m walkthrough run` without `--anonymize`. Then pass that folder as `report`. Catalog results in anonymous mode still omit paths and identifiers.
