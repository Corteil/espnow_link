"""The bridge's loop: packets between the radio and the USB serial port, as lines
(protocol.py). Call Pump.step() often; it never waits.

    from espnow_bridge import radio, pump
    p = pump.Pump(radio.Link(pump.HUNT[0]), sys.stdin.buffer, sys.stdout.buffer)
    while not p.step():         # True: the computer sent STOP
        ...                     # a screen, LEDs: p.found(), p.pi_ok(), p.to_pi ...

Each step is fair to both sides: at most RADIO_MAX packets from the radio to USB and
USB_LINES lines from USB to the radio, so neither starves the other. USB is read a
whole line at a time (readline: the computer writes each line at once), ~4x cheaper
than a byte at a time (measured on a badge). Before ESP-NOW Link 0.1.2 a byte at a
time until USB was empty left the radio side unread under ~10 KB/s of lines.

Channel hunting (hunt: the channels to try, or None to stay put): while no radio is
heard it moves on every HOP_MS, and stays while radios are heard there (STAY_MS).
A radio on a Wi-Fi network is on that network's channel, so none of this then.

radio may be None (not started yet, or it won't start): lines are still read and
answered (INFO says channel 0), and packets for the radio are counted as fails.
On MicroPython and CPython (the tests) alike.
"""
try:
    from time import ticks_ms, ticks_diff
except ImportError:         # CPython
    import time as _time

    def ticks_ms():
        return int(_time.monotonic() * 1000)

    def ticks_diff(a, b):
        return a - b

from binascii import hexlify
from . import protocol as P

HUNT = (1, 6, 11, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13)    # channels tried, in this order
HOP_MS = 1500               # this long on a channel with nobody heard, then the next
STAY_MS = 8000              # stays this long after the last radio heard
GONE_MS = 10000             # a radio not heard for this long is off live()
FORGET_MS = 60000           # and forgotten after this long
PI_MS = 3000                # the computer counts as talking this long after a line
RADIO_MAX = 32              # each step: at most this many packets from the radio,
USB_LINES = 24              # and this many lines from USB


class Pump:
    def __init__(self, radio, inp, out, poll=None, hunt=HUNT, mac=None):
        """radio: radio.Link or anything with send / recv / current_channel /
        set_channel / on_wifi (None: no radio yet). inp, out: the USB stream's binary
        ends (sys.stdin.buffer, sys.stdout.buffer). poll: a select.poll with inp
        registered (made if not given). mac: the address MAC_ASK answers (radio.id
        if not given)."""
        self.radio = radio
        self.inp = inp
        self.out = out
        if poll is None:
            import select
            poll = select.poll()
            poll.register(inp, select.POLLIN)
        self.poll = poll
        self.hunt = hunt
        self.hunt_i = 0
        self.mac = mac
        self.notify = None      # notify(kind, now), kind "in" / "out" / "fail": LEDs
        now = ticks_ms()
        self.on_ch = now        # when this channel was picked
        self.swept = now
        self.last_badge = None  # when a radio was last heard (on this channel)
        self.reset_counts()

    def reset_counts(self):
        self.to_pi = 0          # packets heard and passed to the computer
        self.from_pi = 0        # packets from the computer
        self.usb_in = 0         # bytes read from the computer
        self.fails = 0          # packets the radio refused (or no radio)
        self.pi_t = None        # when the computer last sent a line
        self.heard = {}         # radio address -> when last heard (ms)

    # ---- state, for a screen or LEDs
    def found(self, now=None):
        """Radios heard on this channel lately."""
        if now is None:
            now = ticks_ms()
        return self.last_badge is not None and ticks_diff(now, self.last_badge) < STAY_MS

    def pi_ok(self, now=None):
        """The computer sent a line lately (any line: a listener's INFO_ASK too)."""
        if now is None:
            now = ticks_ms()
        return self.pi_t is not None and ticks_diff(now, self.pi_t) < PI_MS

    def live(self, now=None):
        """[(address, when heard)] heard within GONE_MS, the latest first."""
        if now is None:
            now = ticks_ms()
        got = [(m, t) for m, t in self.heard.items() if ticks_diff(now, t) < GONE_MS]
        got.sort(key=lambda mt: mt[1], reverse=True)
        return got

    def channel(self):
        """The radio's channel, 0 without a radio, None if unknown."""
        r = self.radio
        if r is None:
            return 0
        return r.current_channel()

    def set_hunt(self, hunt):
        """Hunt these channels (None: stay on the radio's channel)."""
        self.hunt = hunt
        self.hunt_i = 0
        self.on_ch = ticks_ms()

    def set_channel(self, ch):
        """Move the radio to ch now (hunting, if on, starts from there)."""
        if self.radio is not None and self.radio.set_channel(ch):
            self.on_ch = ticks_ms()
            self.last_badge = None

    # ---- the work
    def _line(self, raw):
        self.out.write(P.IN + hexlify(raw) + b"\n")

    def _note(self, kind, now):
        if self.notify is not None:
            self.notify(kind, now)

    def step(self, now=None):
        """One pass both ways, then channel hunting. True if the computer sent STOP."""
        if now is None:
            now = ticks_ms()
        radio = self.radio
        stop = False
        # the radio to USB: each packet heard, with who sent it, as a "<" line
        if radio is not None:
            for _ in range(RADIO_MAX):
                mac, msg = radio.recv()
                if msg is None:
                    break
                if not msg:
                    continue
                mac = bytes(mac)            # (the radio reuses its buffers)
                self._line(mac + bytes(msg))
                self.to_pi += 1
                self.last_badge = now
                self.heard[mac] = now
                self._note("in", now)
        # USB to the radio: ">" lines, whole
        n = USB_LINES
        while n and self.poll.poll(0):
            n -= 1
            line = self.inp.readline()
            if not line:
                break                       # (the stream closed)
            self.usb_in += len(line)
            got = P.parse(line, (P.OUT,))
            if got is None:
                continue
            addr, msg = got
            self.pi_t = now                 # any line: the computer is there
            if addr == P.MAC_ASK:
                mac = self.mac if self.mac is not None else (
                    bytes(radio.id) if radio is not None else bytes(P.ADDR))
                self._line(P.MAC_IS + mac)
            elif addr == P.INFO_ASK:
                ch = self.channel() or 0
                self._line(P.INFO_IS + bytes((ch, 1 if self.found(now) else 0, P.PROTOCOL)))
            elif addr == P.STOP:
                stop = True
            elif msg:
                self.from_pi += 1
                if radio is not None and radio.send(msg):
                    self._note("out", now)
                else:
                    self.fails += 1
                    self._note("fail", now)
        # nobody heard here lately: the next channel
        if (radio is not None and self.hunt and not self.found(now)
                and ticks_diff(now, self.on_ch) >= HOP_MS and not radio.on_wifi()):
            self.hunt_i = (self.hunt_i + 1) % len(self.hunt)
            radio.set_channel(self.hunt[self.hunt_i])
            self.on_ch = now
            self.last_badge = None
        if ticks_diff(now, self.swept) >= 1000:
            self.swept = now
            for m in [m for m, t in self.heard.items() if ticks_diff(now, t) > FORGET_MS]:
                del self.heard[m]
        return stop
