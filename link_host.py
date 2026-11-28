"""The computer's side of ESP-NOW Link (app.py on a 2024 badge, plugged in by USB):
send and hear ESP-NOW broadcast packets from any Python 3 program. Needs pyserial.

    import link_host
    link = link_host.Link()          # finds the badge (or name the port: "COM5")
    link.send(b"hello badges")
    who, msg = link.recv()           # (6-byte address, packet) or (None, None)
    print(link.id.hex())             # the link badge's address: what others see
    link.close()

    python3 link_host.py             # prints every packet heard, as hex

On the wire each packet is a line: ">" going to the badge, "<" coming from it, the
6-byte address (the sender's; going out, broadcast) and the packet in hex, newline.
The badge firmware's own prints share the port and are skipped. MAC_ASK / MAC_IS give
the badge's address (Link.id), INFO_ASK / INFO_IS its channel (Link.info(), then
.channel and .found once recv has read the answer; channel 0: the badge has no ESP-NOW). Ace Commander's
hosts/pi/net_bridge.py is the same with the game's NETWORK INFO lines.
"""
import binascii

ADDR = 6
BROADCAST = b"\xff" * ADDR
MAC_ASK = b"MAC?!!"         # to the link: what is your radio address?
MAC_IS = b"MAC=!!"          # from it: the address, as the packet
INFO_ASK = b"INFO?!"        # to the link: its channel and whether it found badges
INFO_IS = b"INFO=!"         # from it: channel, found (0 / 1)
STOP = b"STOP!!"            # to the 2022 dongle: stop (its REPL free afterwards)
MAX = 250 - ADDR            # ESP-NOW carries at most 250 bytes
OUT, IN = b">", b"<"        # a line's mark going to the link, coming from it


def frame(addr, msg, mark=OUT):
    """One line: mark, address and packet in hex, newline."""
    msg = bytes(msg)
    if len(msg) > MAX:
        raise ValueError("packet too long for ESP-NOW: %d bytes" % len(msg))
    return mark + binascii.hexlify(bytes(addr) + msg) + b"\n"


class Frames:
    """Packets out of the lines of a byte stream that comes in pieces: feed(bytes),
    then next(). A line that isn't a mark and whole bytes of hex is skipped."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data

    def next(self):
        """(address, packet) for the next whole line, or None."""
        b = self.buf
        while True:
            i = b.find(b"\n")
            if i < 0:
                if len(b) > 4096:           # no newline in all that: junk
                    del b[:]
                return None
            line = bytes(b[:i]).strip()
            del b[:i + 1]
            if len(line) < 1 + 2 * ADDR or line[:1] not in (OUT, IN):
                continue
            try:
                raw = binascii.unhexlify(line[1:])
            except (binascii.Error, ValueError):
                continue
            return raw[:ADDR], raw[ADDR:]


ESPRESSIF = 0x303A          # the USB vendor id of an ESP32-S3's own USB (the 2022 dongle)
TILDAGON = 0x16D0           # the 2024 badge's


def _ports():
    """Serial ports that might be a link: Espressif's first, then badges."""
    try:
        from serial.tools import list_ports
        ps = sorted(list_ports.comports(), key=lambda p: p.device)
        return ([p.device for p in ps if p.vid == ESPRESSIF]
                + [p.device for p in ps if p.vid == TILDAGON])
    except Exception:
        pass
    import os
    d = "/dev/serial/by-id"
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    return ([os.path.join(d, n) for n in names if "espressif" in n.lower()]
            + [os.path.join(d, n) for n in names if "tildagon" in n.lower()])


def _answers(device, wait=1.5):
    """Does something on device answer MAC_ASK? (A badge in the game ignores it.)"""
    import time
    import serial
    try:
        s = serial.Serial(device, 115200, timeout=0, write_timeout=0.2)
    except Exception:
        return False
    try:
        s.reset_input_buffer()
        f = Frames()
        end = time.time() + wait
        asked = 0
        while time.time() < end:
            if time.time() >= asked + 0.5:
                s.write(frame(MAC_ASK, b""))
                asked = time.time()
            n = s.in_waiting
            if n:
                f.feed(s.read(n))
            while True:
                got = f.next()
                if got is None:
                    break
                if got[0] == MAC_IS:
                    return True
            time.sleep(0.02)
        return False
    except Exception:
        return False
    finally:
        s.close()


def find_link():
    """The link's serial port, or None: the first port (Espressif's, then the badges')
    whose program answers MAC_ASK: ESP-NOW Link (or a dongle speaking the same lines). Linux,
    Windows and macOS alike (pyserial's list)."""
    for d in _ports():
        if _answers(d):
            return d
    return None


class Link:
    def __init__(self, device="auto", baud=115200):
        import serial           # pyserial (python3-serial)
        if device in (None, "auto"):
            device = find_link()
            if device is None:
                raise OSError("no link found: start ESP-NOW Link on a badge")
        self.ser = serial.Serial(device, baud, timeout=0, write_timeout=0.05)
        self.ser.reset_input_buffer()
        self.frames = Frames()
        self.warned = False
        self.held = []              # packets read while waiting for the address
        self.channel = None         # the dongle's channel, from INFO_IS (info())
        self.found = False
        self.device = device
        self.id = self._ask_mac()

    def _ask_mac(self, wait=6.0, every=0.5):
        """Ask again every `every` s: a dongle just plugged in is still starting
        (3 s for Ctrl-C, then its screen) and misses what comes before."""
        import os
        import time
        end = time.time() + wait
        asked = 0
        while time.time() < end:
            if time.time() >= asked + every:
                self.ser.write(frame(MAC_ASK, b""))
                asked = time.time()
            f = self._next()
            if f is None:
                time.sleep(0.01)
                continue
            addr, msg = f
            if addr == MAC_IS and len(msg) == ADDR:
                return bytes(msg)
            self.held.append(f)
        print("bridge: the link didn't give its address (an old ESP-NOW Link?)")
        return os.urandom(ADDR)

    def _next(self):
        f = self.frames.next()
        if f is None:
            try:
                n = self.ser.in_waiting
                if n:
                    self.frames.feed(self.ser.read(n))
            except Exception:
                return None
            f = self.frames.next()
        return f

    def info(self):
        """Ask the dongle for its channel (the answer lands in .channel / .found)."""
        try:
            self.ser.write(frame(INFO_ASK, b""))
        except Exception:
            pass

    def send(self, msg):
        try:
            self.ser.write(frame(BROADCAST, msg))
        except Exception as e:      # unplugged, or the dongle stopped reading
            if not self.warned:
                self.warned = True
                print("bridge: can't send:", e)

    def recv(self):
        while True:
            f = self.held.pop(0) if self.held else self._next()
            if f is None:
                return None, None
            addr, msg = f
            if addr == INFO_IS:
                if len(msg) >= 2:
                    self.channel, self.found = msg[0], bool(msg[1])
                continue
            if addr == MAC_IS:
                continue
            return addr, memoryview(msg)

    def stop_dongle(self):          # (the 2022 badge dongle's; the app ignores it)
        """Tell the dongle program to stop (its REPL is free afterwards): a frame from
        tools/bridge/main.py's STOP_ADDR."""
        self.ser.write(frame(STOP, b""))

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass


if __name__ == "__main__":
    import sys
    import time
    link = Link(sys.argv[1] if len(sys.argv) > 1 else "auto")
    print("link on %s, address %s" % (link.device, link.id.hex()))
    while True:
        who, msg = link.recv()
        if who is None:
            time.sleep(0.01)
            continue
        print(bytes(who).hex(), bytes(msg).hex())
