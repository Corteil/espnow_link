"""The line protocol between a bridge (the device with the radio) and the computer.

Each packet is one line of text on the USB serial port:
    mark, then the 6-byte radio address and the packet in hex, then a newline.
The mark is ">" going to the bridge and "<" coming from it. Going out the address is
ignored (everything is broadcast); coming in it is the sender's.

Text, not binary, because a badge's firmware prints its own messages on the same port
(the computer skips any line that isn't a mark and whole bytes of hex), and because no
byte of it is Ctrl-C, so mpremote can still stop the program on the bridge.

Special addresses from the computer (the packet empty):
    MAC_ASK   answered with MAC_IS: the bridge's radio address as the packet
    INFO_ASK  answered with INFO_IS: channel (0: no radio), found (0 / 1), PROTOCOL
    STOP      a bridge program that can end does (its REPL is free afterwards)
PROTOCOL is this file's version of all that. A bridge from before it had a number
answers INFO with two bytes: the computer reads that as 0.

Works on MicroPython and CPython alike.
"""
from binascii import hexlify, unhexlify

PROTOCOL = 1                # INFO_IS's third byte; 0 = a bridge from before the number
ADDR = 6
BROADCAST = b"\xff" * ADDR
MAC_ASK = b"MAC?!!"         # to the bridge: what is your radio address?
MAC_IS = b"MAC=!!"          # from it: the address, as the packet
INFO_ASK = b"INFO?!"        # to the bridge: channel, found, protocol
INFO_IS = b"INFO=!"         # from it: channel, found (0 / 1), PROTOCOL
STOP = b"STOP!!"            # to the bridge: stop, if you can
MAX = 250 - ADDR            # the longest packet sent (ESP-NOW carries 250 bytes)
LINE_MAX = 600              # a longer line is junk
OUT, IN = b">", b"<"        # a line's mark going to the bridge, coming from it


def frame(addr, msg, mark=OUT):
    """One line: mark, address and packet in hex, newline."""
    msg = bytes(msg)
    if len(msg) > MAX:
        raise ValueError("packet too long for ESP-NOW: %d bytes" % len(msg))
    return mark + hexlify(bytes(addr) + msg) + b"\n"


def parse(line, marks=(OUT, IN)):
    """(address, packet) from one line (with or without its newline), or None if it
    isn't one: no mark, too short or long, or not whole bytes of hex."""
    line = line.strip()
    if len(line) < 1 + 2 * ADDR or len(line) > LINE_MAX or line[:1] not in marks:
        return None
    try:
        raw = unhexlify(line[1:])
    except ValueError:          # (CPython's binascii.Error is a ValueError)
        return None
    return raw[:ADDR], raw[ADDR:]
