# Walkthrough

A walkthrough of your openhouse sessions. Walkthrough is an unofficial extension for openhouse recordings and is independent of the openhouse project. Replay and reports run locally on Windows 10 or 11.

## Run a session

Use Python 3.10 or later. From this folder, run `pip install numpy`. Unzip an openhouse release and find `apps\lhtool.exe` inside it. The openhouse installer does not keep this executable.

Use an openhouse bug-report zip that includes one recording and `config/roommap.json`, or a `.lhraw` or `.lhraw.gz` recording with its matching `roommap.json` beside it. Exit SteamVR before replaying.

```powershell
python -m walkthrough run session.zip --lhtool "path\to\apps\lhtool.exe" --out report --anonymize
```

Open `report/index.html` for the HTML pages. Walkthrough also writes JSON for body roles, wireless loss, and base-station coverage.

- `--lhtool PATH` picks the replay executable and raises an error if the file is missing. If omitted, Walkthrough checks openhouse install paths, `PATH`, and `Downloads\openhouse*\apps\lhtool.exe`.
- `--out DIR` chooses the report folder. The default is `<capture-name>-walkthrough` in the current directory. Choose a generic directory name for sharing and a new directory to rerun the same capture.
- `--anonymize` replaces device, base-station, and receiver identifiers with labels, uses `Shared session` as the recording name, and removes input names and hashes from the analysis JSON.
- `--keep-scratch` preserves copies of the original recording and room map, the raw replay trace, and the analysis cache in the temporary folder for debugging. Keep this folder private.
- `--reflections JSON` accepts a precomputed `.reflections.json` from a separate analyzer that processes hit logs. This release only displays the supplied layer.

## What the pages show

| Page | What to look for |
| --- | --- |
| Body roles | Likely tracker positions on the body, with height, swing, gyro, acceleration, and step-rate summaries. |
| Wireless loss | Missing wireless samples over time and place, receiver handoffs if logged, and estimated receiver direction when the data supports a fit. |
| Base-station coverage | Where each base station was seen, likely shadows, and candidate blockers. |
| 3D room | Station positions and replay paths, layered with coverage, inferred blockers, radio loss, and optional reflections. |

The evidence includes recorded light hits, device-clock sample gaps, and receiver diagnostics when available. Openhouse reconstructs poses during replay. Walkthrough uses that evidence to infer body roles, receiver bearings, shadows, and blockers. The 3D room displays inferred reflective surfaces when you supply the separate analyzer's results. The browser 3D view requires WebGL 2. Short sessions and limited motion or coverage can leave gaps in the analysis. Allow about 2.2 GB of temporary disk space per recorded hour for replay, plus space for input copies.

**Privacy.** Reports can include device serials and room layout. Before sharing, use `--anonymize` and choose a generic `--out` directory because the default includes the input name. Anonymized reports still show room geometry and motion.

## Desktop app (optional)

From this folder, install the optional Windows app with `pip install ".[app]"` and launch `walkthrough-app`. The Dear ImGui app opens recordings and bug-report zips, shows replay progress and the analysis in tabs, and offers anonymized sharing. The app requires OpenGL 3.3 and uses Microsoft Edge to open reports and create optional PNGs.

## Synthetic example

These images are from an artificial test recording and room made for Walkthrough's test suite.

| [Body roles](docs/images/body-roles.png) | [Wireless loss](docs/images/wireless-loss.png) |
| --- | --- |
| ![Body roles for the synthetic session](docs/images/body-roles.png) | ![Wireless loss for the synthetic session](docs/images/wireless-loss.png) |
| **[Base-station coverage](docs/images/base-station-coverage.png)** | **[3D room](docs/images/room-3d.png)** |
| ![Base-station coverage for the synthetic session](docs/images/base-station-coverage.png) | ![3D replay paths and one station in the synthetic room](docs/images/room-3d.png) |
