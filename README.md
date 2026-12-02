# ESP-NOW Link

A [Tildagon](https://tildagon.badge.emfcamp.org/) (2024 EMF badge) app that turns the
badge into an ESP-NOW radio for a computer. Plug the badge into a Pi, PC or
CardputerZero by USB and start **ESP-NOW Link**: everything the badge hears over
ESP-NOW broadcast goes to the computer, and everything the computer sends goes out
over the radio. [Ace Commander](https://github.com/Corteil/ace_commander) uses it so
its Pi and CardputerZero versions can play multiplayer with badges
(`run.py --bridge`).

## On the badge

- **INFO:** whether the computer is ONLINE (or UNAVAILABLE), the Wi-Fi channel (and
  whether it is hunting for badges or has found them), packets RX (heard over the
  radio) and TX (sent), and the NODES FOUND (radios heard, by address) with how long ago. It knows
  nothing of any program's packets and passes them on as they are. C opens Options; F exits, ending the link.
- **OPTIONS:** (saved)
  - **CHANNEL:** AUTO hunts for the channel the badges are on, or fix it at 1 to 13.
    ESP-NOW only reaches radios on the same channel: a badge on a Wi-Fi network is on
    that network's channel, the others are on 1.
  - **LEAVE WI-FI:** shown while the badge is on a network; takes it off so the
    channel can change.
  - **LEDS:** the ring flashes green for packets heard, blue for packets sent.
  - **RESET COUNTS**, **STOP LINK** (ends the link and gives the radio back).

## On the computer

`link_host.py` (Python 3, needs `pyserial`) finds the badge and sends and receives:

```python
import link_host
link = link_host.Link()           # or link_host.Link("COM5")
link.send(b"hello badges")
who, msg = link.recv()            # (6-byte address, packet) or (None, None)
```

`python3 link_host.py` prints every packet heard. It is the
[espnow-bridge](https://github.com/Corteil/espnow-bridge) library's `host.py` under its
old names, so it also works with that repo's USB dongle (an M5Stack AtomS3 Lite).

The protocol is lines of text on the USB serial port: `>` from the computer, `<` to
it, then the 6-byte address and the packet in hex. The firmware's own messages share
the port and are skipped. Hex never contains Ctrl-C, so `mpremote` still works while
the link runs.

## Install

    python3 tools/install.py /dev/ttyACM0      (Windows: COM5)

Copies the app to `/apps/espnow_link/` and checks every file by SHA-256.

## Tests

    python3 tests/test_link.py

Runs the app on a PC with stand-ins for the badge firmware.

Since 0.2.0 the radio, the loop between it and USB, and the line protocol are the
espnow-bridge library, carried as a copy in `espnow_bridge/` (the badge app store
installs a tarball, so the app can't fetch a dependency). `radio.py` pauses the
firmware's own ESP-NOW service while the link has the radio; `pump.py` reads whole USB
lines and shares each pass between the two sides. To update it, from an espnow-bridge
checkout beside this one: `python3 ../espnow-bridge/tools/vendor.py . --host`; the tests
check the copy matches (`vendor.py --check`). `app.py` is the screen, settings and LEDs.

MIT licence.
