"""The computer's side of ESP-NOW Link (app.py on a 2024 badge, plugged in by USB):
send and hear ESP-NOW broadcast packets from any Python 3 program. Needs pyserial.

    import link_host
    link = link_host.Link()          # finds the badge (or name the port: "COM5")
    link.send(b"hello badges")
    who, msg = link.recv()           # (6-byte address, packet) or (None, None)
    print(link.id.hex())             # the link badge's address: what others see
    link.close()

    python3 link_host.py             # prints every packet heard, as hex

Since 0.2.0 this is the espnow-bridge library's host.py (espnow_bridge/host.py here, a
copy), under the names it had: Link, Frames, frame, find_link and the protocol's
constants. After recv(): .channel (0: the badge has no ESP-NOW), .found and .protocol
(1 from 0.2.0; 0 from an older link). It works with any espnow-bridge bridge, the
AtomS3 dongle too.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from espnow_bridge.protocol import (ADDR, BROADCAST, MAC_ASK, MAC_IS, INFO_ASK,  # noqa: E402,F401
                                    INFO_IS, STOP, MAX, OUT, IN, PROTOCOL, frame, parse)
from espnow_bridge.host import (Frames, Link, find_link, ports, main,  # noqa: E402,F401
                                ESPRESSIF, TILDAGON, QUIET_S)

if __name__ == "__main__":
    main(sys.argv)
