"""Synthetic Doorman observations around the evening and morning boundaries."""

TELEMETRY = """\
2026-01-05 19:59:45.100 [INFO] Doorman Dongle OHDG-00000000 link (30 s): slot 0: loss 1.7%, 14.2 kB/s, drops 0.0/s, rssi -48/-51 dBm, 77 answers from a repeater (1.1%); slot 3: loss 8.9%, 15.8 kB/s, drops 0.1/s, rssi -53/-49 dBm, 160 answers from a repeater (2.4%); slot 4: loss 2.6%, 16.1 kB/s, drops 0.0/s, rssi -45/-47 dBm, 93 answers from a repeater (1.4%)
2026-01-05 19:59:45.100 [INFO] Doorman Dongle OHDG-00000000 channels (30 s): home 0217, mask 0013 (3/5 on), avg loss%: 2404=7 2409=1 2414=off 2424=8 2449=off
2026-01-05 19:59:55.200 [INFO] Doorman Dongle OHDG-1A2B3C4D channels (30 s): home EC00, mask A400 (3/5 on), avg loss%: 2454=2 2459=off 2469=7 2474=off 2479=12
2026-01-05 20:00:01.300 [INFO] Doorman Dongle OHDG-00000000 sync (30 s): following, 1000 listen windows, 990 with leader beacon, 2 sync losses, 0 cycle restarts, shared slot 720 us x 3 (640-720 us, 6 changes), repeater reserve 800 us
2026-01-05 20:00:05.400 [INFO] Doorman Dongle OHDG-11223344 channels (30 s): home 01E8, mask 0160 (3/5 on), avg loss%: 2419=off 2429=8 2434=1 2439=0 2444=7
2026-01-06 05:59:41.500 [INFO] Doorman Dongle OHDG-11223344 sync (30 s): leading, 0 sync losses, 3 cycle restarts, shared slot 480 us x 1 (160-480 us, 2 changes), repeater reserve 0 us
2026-01-06 05:59:42.600 [INFO] Doorman Dongle OHDG-11223344: repeaters in use 0x3, repeater 0, repeater 1 (DEADBEEF) joined, relaying
2026-01-06 05:59:43.700 [INFO] Doorman Dongle OHDG-11223344 link (30 s): slot 0: loss 2.3%, 16.3 kB/s, drops 0.0/s, rssi -52/-55 dBm, 207 answers from a repeater (2.9%)
2026-01-06 05:59:43.700 [INFO] Doorman Dongle OHDG-11223344 channels (30 s): home 01E8, mask 0160 (3/5 on), avg loss%: 2419=off 2429=9 2434=0 2439=off 2444=2
2026-01-06 06:00:13.700 [INFO] Doorman Dongle OHDG-11223344 channels (30 s): home 01E8, mask 00A8 (3/5 on), avg loss%: 2419=5 2429=1 2434=off 2439=3 2444=off
"""

CHANNEL_ROWS_IN_FIXTURE = 5
A, B, C, D = 'OHDG-00000000', 'OHDG-11223344', 'OHDG-1A2B3C4D', 'OHDG-ABCDEF01'
