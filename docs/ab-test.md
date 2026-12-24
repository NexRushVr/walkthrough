# Compare stock and openhouse

Measure both drivers through OpenVR, the interface a game uses. Warning counts differ
between drivers. `LH_STOCK_FILTER=1` still runs openhouse. In 1.0.5 that filter drops
light more than 20 ms late, while LH2 light can reach the filter about 56 ms behind
the IMU. That combination can cause repeated losses. Use the real stock driver.

Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

## Set up matched runs

1. From the Walkthrough folder, install the optional recorder with `python -m pip install ".[ab]"`.
   Offline comparison needs only NumPy.
2. With SteamVR closed, use `openhouse-installer.exe` from the openhouse release.
   **Uninstall Driver** restores stock. **Install Driver** selects openhouse.
   Close SteamVR before every switch. Restore your usual driver afterward.
3. Start SteamVR. Check the **current startup** in `Steam\logs\vrserver.txt` for
   `openhouse <version>: liblh session started`. Expect it for openhouse and no such
   line for stock. Verify the installer selection too. Discard runs with uncertain identity.
4. Keep the room setup, base positions, devices, calibration, lighting and starting
   pose fixed. Alternate stock, openhouse, stock, openhouse. Use the same routine
   and polling rate every time.

## Record and compare

Run these with SteamVR already running. The recorder connects as a background app.
First leave all devices stationary and in view for 90 seconds. Then repeat a timed
motion routine for three minutes. For example, spend 30 seconds each reaching forward,
raising both arms, reaching behind you, crouching, turning slowly and returning to rest.

```powershell
python -m walkthrough ab record --label stock-still-1 --seconds 90
python -m walkthrough ab record --label stock-motion-1 --seconds 180
```

Repeat with `oh-still-1` and `oh-motion-1` after switching, then with `-2` for both.
Check the device list and achieved rate after each take. Aim for 250 Hz. Repeat a run
below 200 Hz before comparing glitches against faster runs. Keep the CSVs private.
`compare --anonymize` hides names across the table. `record --anonymize` assigns
labels in discovery order, which may change between runs. Verify the correspondence
before comparing those files.

```powershell
python -m walkthrough ab compare runs\stock-motion-1.csv runs\oh-motion-1.csv runs\stock-motion-2.csv runs\oh-motion-2.csv
python -m walkthrough ab compare --still runs\stock-still-1.csv runs\oh-still-1.csv runs\stock-still-2.csv runs\oh-still-2.csv
```

**Tracked** is the share of polls with a valid `Running_OK` pose. A transition out of
that state counts once. Motion glitches measure departures from constant velocity
above 1, 2 or 5 cm, or 5 degrees, per minute. The check uses triples of fresh poses
with no intervening invalid poll. Each interval must be shorter than three times
the median fresh-pose interval. The two intervals may differ by less than half
that median plus 0.1 ms. Flags less than four median fresh-pose intervals apart count as one event
unless an invalid poll intervenes. Fast movement can affect the result.
`nan` means no usable triple of fresh, valid poses. Still results need at least 10 valid poses and give RMS,
p99 and maximum distance from the median position, plus angular RMS around the middle valid orientation; with
fewer, only tracked % is shown.

Compare each device with itself. Look for differences larger than the spread between
repeat runs of the same driver and consistent in both rounds. Report a tie as inconclusive.
