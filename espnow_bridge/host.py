"""The computer's side: send and hear ESP-NOW broadcast packets from any Python 3
program, through a bridge on USB (a badge running ESP-NOW Link, or an ESP32 running
dongle/main.py). Needs pyserial.

    from espnow_bridge import host
    link = host.Link()               # finds the bridge (or name the port: "COM5")
    link.send(b"hello badges")
    who, msg = link.recv()           # (6-byte address, packet) or (None, None)
    print(link.id.hex())             # the bridge's radio address: what others see
    link.close()

    python3 -m espnow_bridge.host    # prints every packet heard, as hex

The line format is protocol.py's. After recv() has read the answers: .channel (0: the
bridge has no radio), .found (radios heard on it) and .protocol (0: a bridge from
before protocol numbers). A program that only listens still asks INFO every QUIET_S,
so the bridge shows the computer as there.
"""
import os
import threading
import time

from .protocol import (ADDR, BROADCAST, MAC_ASK, MAC_IS, INFO_ASK, INFO_IS, STOP,
                       OUT, IN, frame, parse)

QUIET_S = 1.0               # nothing written this long: INFO_ASK (see above)
REOPEN_S = 0.5              # a port gone (the bridge restarted): opened again this often
OPEN_WAIT_S = 3.0           # a port not there yet (just restarting): waited for this long
SLOW_S = 1.0                # an open taking this long: said so (a badge still starting)
JOIN_S = 0.02               # a reopen waited for this long, then left to finish in the background
AWAY_S = 20.0               # the address waited for this much longer while the port is away
ESPRESSIF = 0x303A          # the USB vendor id of an ESP32-S3's own USB (a dongle)
TILDAGON = 0x16D0           # the 2024 badge's


class Frames:
    """Packets out of the lines of a byte stream that comes in pieces: feed(bytes),
    then next(). A line that isn't a mark and whole bytes of hex is skipped. marks: the
    marks taken; from a bridge only "<": a bridge at its REPL echoes the computer's own
    ">" lines back (MAC_ASK came back as a packet from "MAC?!!")."""

    def __init__(self, marks=(IN,)):
        self.buf = bytearray()
        self.marks = marks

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
            line = bytes(b[:i])
            del b[:i + 1]
            got = parse(line, self.marks)
            if got is not None:
                return got


def ports():
    """Serial ports that might be a bridge: Espressif's (dongles) first, then badges."""
    try:
        from serial.tools import list_ports
        ps = sorted(list_ports.comports(), key=lambda p: p.device)
        return ([p.device for p in ps if p.vid == ESPRESSIF]
                + [p.device for p in ps if p.vid == TILDAGON])
    except Exception:
        pass
    d = "/dev/serial/by-id"
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    first = [n for n in names if "espressif" in n.lower() or "micropython" in n.lower()]
    return ([os.path.join(d, n) for n in first]
            + [os.path.join(d, n) for n in names if "tildagon" in n.lower() and n not in first])


def answers(device, wait=1.5):
    """Does something on device answer MAC_ASK? (A badge in a game ignores it.)"""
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
    """The bridge's serial port, or None: the first port (Espressif's, then the badges')
    whose program answers MAC_ASK. Linux, Windows and macOS alike (pyserial's list)."""
    for d in ports():
        if answers(d):
            return d
    return None


def _timeout(e):
    """pyserial's write timeout (the bridge busy): not a port gone."""
    return "Timeout" in type(e).__name__


def _close(ser):
    """Close a port without waiting: a booting badge leaves it 5 s in the kernel (below)."""
    def run():
        try:
            ser.close()
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


class _Job:
    """One call on a thread of its own: .done, then .port or .error."""

    def __init__(self, fn, keep=lambda: True):
        self.done = False
        self.port = self.error = None
        self.t = time.time()
        self.thread = threading.Thread(target=self._run, args=(fn, keep), daemon=True)
        self.thread.start()

    def _run(self, fn, keep):
        try:
            p = fn()
            if keep():
                self.port = p
            else:
                _close(p)       # (the link was closed meanwhile)
        except BaseException as e:
            self.error = e
        self.done = True

    def wait(self, s):
        self.thread.join(s)
        return self.done


class Link:
    def __init__(self, device="auto", baud=115200, ser=None, opener=None):
        """device: a port name, or "auto" (find_link). ser: an open serial port
        (anything with write, read, in_waiting, close) instead: tests. opener: makes
        a fresh port when this one fails (the default for a named device: the same
        name again).

        A bridge that restarts (a badge reset, a dongle flashed, ESP-NOW Link started:
        its USB goes and comes back) leaves the port we have dead, every write an
        I/O error: it is closed and opened again by name every REOPEN_S. Measured on
        an AtomS3 (2026-12-02): opened at once after a reset, the old port, dead; at
        0.5 s, no port; from ~1 s, the new one. So a port not there yet is waited
        for (OPEN_WAIT_S) too.

        Opening and closing are done on threads of their own (0.1.3): for ~40 s of a
        badge's boot (measured on a Tildagon, 2026-12-02) its USB doesn't answer the
        computer's control requests (DTR/RTS, line coding) and each open or close waits
        out the kernel's 5 s timeout, where even Ctrl-C can't reach it. So a reopen
        never holds up the caller (sends just fail until it is done), and the first open
        is waited for in a way Ctrl-C can stop, saying so if it is slow."""
        self.opener = opener
        self.job = None             # a reopen under way (a _Job)
        if ser is None:
            import serial           # pyserial (python3-serial)
            if device in (None, "auto"):
                device = find_link()
                if device is None:
                    raise OSError("no bridge found: start ESP-NOW Link on a badge, or plug in a dongle")
            if opener is None:
                def opener():
                    s = serial.Serial(device, baud, timeout=0, write_timeout=0.05)
                    s.reset_input_buffer()
                    return s
                self.opener = opener
            ser = self._first_open(device)
        self.ser = ser
        self.device = device
        self.lost_t = None          # when the port failed (None: it works)
        self.reopens = 0
        self.frames = Frames()
        self.warned = False
        self.held = []              # packets read while waiting for the address
        self.channel = None         # from INFO_IS (info()): 0 = the bridge has no radio
        self.found = False
        self.protocol = None        # from INFO_IS: 0 = before protocol numbers
        self.wrote_t = 0.0          # when a line last went to the bridge (QUIET_S)
        self.id = self._ask_mac()

    def _first_open(self, device):
        """The port, tried until OPEN_WAIT_S has passed (each try waited for to its end)."""
        end = time.time() + OPEN_WAIT_S
        said = False
        while True:
            job = _Job(self.opener)
            while not job.wait(0.1):        # (short waits: Ctrl-C gets through)
                if not said and time.time() - job.t >= SLOW_S:
                    said = True
                    print("espnow_bridge: %s is slow to open (the bridge still starting?)"
                          % device, flush=True)
            if job.error is None:
                return job.port
            if isinstance(job.error, KeyboardInterrupt) or time.time() >= end:
                raise job.error
            time.sleep(0.1)

    def _lost(self, e):
        """The port failed: closed, to be opened again (if we can) every REOPEN_S."""
        if not self.warned:
            self.warned = True
            print("espnow_bridge: can't send:", e, flush=True)
        if self.opener is None:
            return
        _close(self.ser)
        self.ser = None
        self.lost_t = time.time()

    def _port(self):
        """The port, or None while it is away: once REOPEN_S has passed since it failed,
        opened again on a thread (waited for JOIN_S: a quick open is ready at once)."""
        if self.ser is None and self.opener is not None:
            job = self.job
            if job is None:
                if time.time() - self.lost_t < REOPEN_S:
                    return None
                job = self.job = _Job(self.opener, lambda: self.opener is not None)
            if not job.wait(JOIN_S):
                return None
            self.job = None
            if job.port is None:
                self.lost_t = time.time()
                return None
            self.ser = job.port
            self.reopens += 1
            self.frames = Frames()
            self.warned = False
            print("espnow_bridge: %s opened again" % self.device, flush=True)
        return self.ser

    def _write(self, line):
        self.wrote_t = time.time()
        ser = self._port()
        if ser is None:
            return False
        try:
            ser.write(line)
            return True
        except Exception as e:      # unplugged or restarted, or the bridge stopped reading
            if _timeout(e):
                if not self.warned:
                    self.warned = True
                    print("espnow_bridge: can't send:", e, flush=True)
            else:
                self._lost(e)
            return False

    def _ask_mac(self, wait=6.0, every=0.5):
        """Ask again every `every` s: a bridge just plugged in is still starting
        (3 s for Ctrl-C, then its screen) and misses what comes before."""
        end = time.time() + wait
        last = end + AWAY_S         # (while the port is away the wait is put off, to this)
        asked = 0
        while time.time() < end:
            if self.ser is None:
                end = min(max(end, time.time() + every), last)
            if time.time() >= asked + every:
                self._write(frame(MAC_ASK, b""))
                asked = time.time()
            f = self._next()
            if f is None:
                time.sleep(0.01)
                continue
            addr, msg = f
            if addr == MAC_IS and len(msg) == ADDR:
                return bytes(msg)
            self.held.append(f)
        print("espnow_bridge: the bridge didn't give its address (is it running?)", flush=True)
        return os.urandom(ADDR)

    def _next(self):
        f = self.frames.next()
        if f is None:
            ser = self._port()
            if ser is None:
                return None
            try:
                n = ser.in_waiting
                if n:
                    self.frames.feed(ser.read(n))
            except Exception as e:  # (pyserial: "returned no data (device disconnected?)")
                self._lost(e)
                return None
            f = self.frames.next()
        return f

    def info(self):
        """Ask the bridge its channel (the answer lands in .channel, .found, .protocol)."""
        self._write(frame(INFO_ASK, b""))

    def send(self, msg):
        """Broadcast one packet (at most protocol.MAX bytes). False if it couldn't be
        written to the bridge."""
        return self._write(frame(BROADCAST, msg))

    def recv(self):
        """(radio address, packet) for the next packet heard, or (None, None)."""
        if time.time() - self.wrote_t >= QUIET_S:
            self.info()
        while True:
            f = self.held.pop(0) if self.held else self._next()
            if f is None:
                return None, None
            addr, msg = f
            if addr == INFO_IS:
                if len(msg) >= 2:
                    self.channel, self.found = msg[0], bool(msg[1])
                    self.protocol = msg[2] if len(msg) >= 3 else 0
                continue
            if addr == MAC_IS:
                continue
            return addr, msg

    def stop_bridge(self):
        """Ask the bridge program to stop, if it can (a dongle's REPL is then free;
        ESP-NOW Link ignores it)."""
        self._write(frame(STOP, b""))

    stop_dongle = stop_bridge       # (the name Ace Commander uses)

    def close(self):
        """Closed without waiting (see __init__): the port is let go on a thread."""
        self.opener = None          # (not opened again; a reopen under way lets it go)
        if self.ser is not None:
            _close(self.ser)
            self.ser = None


def main(argv):
    print("opening %s ..." % (argv[1] if len(argv) > 1 else "the bridge (auto)"), flush=True)
    link = Link(argv[1] if len(argv) > 1 else "auto")
    print("bridge on %s, address %s" % (link.device, link.id.hex()), flush=True)
    shown = None
    while True:
        who, msg = link.recv()
        if (link.channel, link.found) != shown and link.channel is not None:
            shown = (link.channel, link.found)
            print("channel %d, %s, protocol %s" % (link.channel,
                  "radios heard" if link.found else "hunting", link.protocol), flush=True)
        if who is None:
            time.sleep(0.01)
            continue
        print(bytes(who).hex(), bytes(msg).hex(), flush=True)


if __name__ == "__main__":
    import sys
    main(sys.argv)
