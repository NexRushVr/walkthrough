# Radio history (beta)

Which Doorman receiver channels lose tracker updates, and at what time of day? openhouse keeps only its last two driver logs, so Walkthrough saves every Doorman channel, link, sync and repeater reading it sees into its own history, `%LOCALAPPDATA%\Walkthrough\radio\history.jsonl`. The desktop app does this each time it starts. Open Walkthrough at least every other SteamVR session, or turn on **Watch while playing**, to keep the history complete.

In the [desktop app](desktop-app.md), open **Advanced > Radio history** or **Wireless > More detail > History**. Check channel loss by hour and compare day and evening coverage for each receiver. With enough data, Walkthrough suggests a channel split for each period.

Choose **Import logs, scans or bug reports** to add saved `openhouse.txt` logs, bug-report zips, watch files or all-channel scan JSONL files. A reading seen twice counts once. You can set the days shown, timeline bins, day and evening start times, receivers, excluded channels, settings file and watch options. The startup update runs in the background.

You can also drop a scan JSONL file onto the app. Open **Ambient noise, all channels** and choose the **Scanning receiver**. Each cell shows how far that channel's median reading moved from the receiver's usual level across the chart. Blank columns mean no scans. A missed reply gives no evidence of a quiet channel. Scan rows need a date and an explicit time of day.

To check a receiver's response, keep it still and choose the expected channel centres in MHz before starting a scan with your scan tool. Use a nearby 2.4 GHz source on a fixed channel. Record six local times in order as you start with the source off, turn it on with traffic, turn it off, turn it on again, turn it off again and finish. Allow at least three scans per phase.

Import the file in the private app and expand **Check the scan readings**. Enter **Start date** (`YYYY-MM-DD`), **Local times** (six space-separated `HH:MM:SS` values) and **Expected MHz** (space-separated), then choose **Run scan check**. Each selected channel's median must rise at least 6 dB in both on phases compared with both adjacent off phases. A pass checks response only. It does not calibrate absolute power. Walkthrough saves the last complete result privately per receiver. Insufficient coverage leaves that result unchanged.

The same controls are available on the command line. Replace the example file, receiver, date, times and channels with your own. Commands on this page start with `python`. If you installed Walkthrough as the [README](../README.md#get-the-app) shows, type `py -3.12` instead.

```powershell
python -m walkthrough radio report --out radio-page  # update the history from openhouse's logs, then write the page
python -m walkthrough radio import openhouse-report-20000101-120000-12345.zip  # add saved logs, bug reports or watch files
python -m walkthrough radio import --scan scan.jsonl
python -m walkthrough radio check --dongle OHDG-00000000 --date 2024-04-03 --times 11:00:00 11:01:00 11:02:00 11:03:00 11:04:00 11:05:00 --channels 2414 2419
python -m walkthrough radio report --out checked-radio-page  # include the saved scan check
python -m walkthrough radio suggest  # day and evening channel split, or why there is not enough data yet
python -m walkthrough radio watch  # save new readings until Ctrl+C
python -m walkthrough radio clear --yes  # remove the history and scan checks
```

The history and the split settings contain receiver serials: keep them private. With `--anonymize` (or `py -3.12 -m walkthrough.app --anonymize`) pages and messages show receiver aliases and numbered days (day 1, day 2, each split into day and evening) instead of serials, dates and times, and the settings to paste are withheld. Logs from older or stock openhouse have no channel rows; the page says so. Loss is a proxy: these logs cannot identify the cause, and a suggested split is not a measurement of the new split. The history is kept below 32 MB (about two months of daily play with three receivers) and 400 days, oldest readings first. Logs larger than 32 MB, also inside a bug-report zip, are read from their newest part; Walkthrough unpacks at most 256 MB from one bug-report zip. Walkthrough reads openhouse's logs folder even when you moved it to another drive with a junction, and only ever reads there; its own radio folder must be a plain folder, never a link. A damaged history is left unchanged until you clear it.
