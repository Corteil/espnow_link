"""ESP-NOW Link (app.py) on the PC, with the firmware's
stand-ins (badge_stubs) and a pretend radio and USB port: packets heard go out as "<"
lines, ">" lines go on the radio, MAC_ASK / INFO_ASK answered, the firmware's prints
and bad lines skipped, the radios heard by address, AUTO channel hunting, the
INFO and OPTIONS pages and their buttons. What the app writes is read back with the
computer's side, link_host.py.

    python3 tests/test_link.py
"""
import importlib.util
import io
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import badge_stubs as bs    # noqa: E402

bs.install()
_now = [100000]
time.ticks_ms = lambda: _now[0]
time.ticks_diff = lambda a, b: a - b


class Buttons:
    """The firmware's events.input.Buttons (pressed() latches until let go)."""

    def __init__(self, app):
        self.buttons = {}
        self._already = set()
        bs.bus.on(bs.ButtonDownEvent, lambda e: self.buttons.__setitem__(e.button, True), app)
        bs.bus.on(bs.ButtonUpEvent, lambda e: self.buttons.__setitem__(e.button, False), app)

    def get(self, button):
        return any(v and (c == button or button in c) for c, v in self.buttons.items())

    def pressed(self, button):
        down = self.get(button)
        if down and button not in self._already:
            self._already.add(button)
            return True
        if not down:
            self._already.discard(button)
        return False

    def clear(self):
        self.buttons.clear()
        self._already.clear()


sys.modules["events.input"].Buttons = Buttons
bs.App.draw_overlays = lambda self, ctx: None   # (the firmware's App has it)

AIR = []            # packets the app sent on the radio
HEARD = []          # packets for the app to hear: (mac, msg)
STA = {"channel": 1, "connected": False}


class FakeLink:
    def __init__(self, channel):
        STA["channel"] = channel
        self.id = bytes.fromhex("64e833721138")

    def recv(self):
        return HEARD.pop(0) if HEARD else (None, None)

    def send(self, msg):
        AIR.append(bytes(msg))
        return True

    def current_channel(self):
        return STA["channel"]

    def on_wifi(self):
        return STA["connected"]

    def set_channel(self, ch):
        if STA["connected"]:
            return False
        STA["channel"] = ch
        return True

    def leave_wifi(self):
        STA["connected"] = False
        STA["channel"] = 1

    def close(self):
        pass




class Sta:
    def config(self, *a, **kw):
        if kw:
            STA.update(kw)
            return None
        return STA[a[0]]

    def isconnected(self):
        return STA["connected"]


net = types.ModuleType("network")
net.STA_IF = 0
net.WLAN = lambda i: Sta()
sys.modules["network"] = net

# load the app as the package "espnow_link", whatever this folder is called
spec = importlib.util.spec_from_file_location(
    "espnow_link", os.path.join(ROOT, "__init__.py"), submodule_search_locations=[ROOT])
sys.modules["espnow_link"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sys.modules["espnow_link"])
from espnow_link import app as la     # noqa: E402
ne = la.radio               # the library's radio module (espnow_bridge/radio.py): pretend
ne.Link = FakeLink
sys.path.insert(0, ROOT)
import link_host as nb            # noqa: E402  (the computer's side)

la.EspNowLink._path = lambda self: os.path.join(HERE, "shots", "espnow_link_test.json")
os.makedirs(os.path.join(HERE, "shots"), exist_ok=True)
try:
    os.remove(la.EspNowLink._path(None))
except OSError:
    pass


class FakeIn:
    def __init__(self):
        self.data = bytearray()

    def read(self, n):
        b = bytes(self.data[:n])
        del self.data[:n]
        return b

    def readline(self):
        i = self.data.find(b"\n")
        i = len(self.data) - 1 if i < 0 else i
        b = bytes(self.data[:i + 1])
        del self.data[:i + 1]
        return b


class FakePoll:
    def __init__(self, inp):
        self.inp = inp

    def poll(self, t):
        return [1] if self.inp.data else []


def check(name, cond, extra=""):
    print(("ok   " if cond else "FAIL ") + name + ("  " + str(extra) if extra and not cond else ""))
    if not cond:
        raise SystemExit(1)


def wire(app):
    """The app's pump on a pretend USB port: app.out (what it writes), app.inp (lines in)."""
    app.out = app.pump.out = io.BytesIO()
    app.inp = app.pump.inp = FakeIn()
    app.pump.poll = FakePoll(app.inp)


a = la.EspNowLink()
wire(a)
BADGE = bytes.fromhex("7c4fad337ac0")


def lines():
    """What the app wrote, through the Pi's own reader."""
    f = nb.Frames()
    f.feed(a.out.getvalue())
    a.out.seek(0)
    a.out.truncate()
    got = []
    while True:
        x = f.next()
        if x is None:
            return got
        got.append(x)


# heard: any packet goes to the computer as it is, and its radio is counted
hello = b"AM\x02" + bytes(9) + b"TEST".ljust(16) + bytes(27)
HEARD.append((BADGE, hello))
a._pump()
got = lines()
check("radio to USB: a '<' line the Pi reads back", got == [(BADGE, hello)], got)
check("its radio counted", BADGE in a.heard and a.to_pi == 1)

# the computer: MAC_ASK and INFO_ASK answered; a packet goes on the radio; the
# firmware's prints and junk on the line skipped
a.inp.data += (b"ESP-NOW: listener(s) present\r\n" + nb.frame(nb.MAC_ASK, b"")
               + b">zz\n" + nb.frame(nb.INFO_ASK, b"") + nb.frame(nb.BROADCAST, b"AM\x01pose"))
a._pump()
got = lines()
check("MAC_ASK answered with the badge's address", (nb.MAC_IS, bytes.fromhex("64e833721138")) in got, got)
check("INFO_ASK: channel 1, badges found, protocol 1", (nb.INFO_IS, b"\x01\x01\x01") in got, got)
check("a packet from the computer goes on the radio", AIR == [b"AM\x01pose"] and a.from_pi == 1, AIR)

# 0.1.2: a flood from the computer can't starve the radio: each pass takes at most USB_LINES
# lines from USB and still hands what the radio heard to the computer
lines()
del AIR[:]
a.inp.data += nb.frame(nb.BROADCAST, b"AM\x01flood") * 200
for i in range(5):
    HEARD.append((BADGE, b"AM\x01badge%d" % i))
to0, from0 = a.to_pi, a.from_pi
a._pump()
check("flood: one pass sends USB_LINES lines to the radio, no more",
      a.from_pi - from0 == la.USB_LINES and len(AIR) == la.USB_LINES, a.from_pi - from0)
check("flood: and the badge's packets still reach the computer", a.to_pi - to0 == 5
      and len([g for g in lines() if g[0] == BADGE]) == 5)
for _ in range(10):
    a._pump()
check("flood: the rest go on later passes", a.from_pi - from0 == 200 and not a.inp.data,
      a.from_pi - from0)
del AIR[:]

# the Pi's Link on the app's lines: its id is the badge's address
check("no Ctrl-C in anything the app writes", b"\x03" not in a.out.getvalue())

# AUTO: nobody heard for STAY_MS, then HOP_MS on a channel: the next one
_now[0] += la.STAY_MS + la.HOP_MS + 1
a._pump()
check("AUTO: nobody heard, on to the next channel", STA["channel"] == la.HUNT[1], STA)
_now[0] += la.HOP_MS + 1
a._pump()
check("... and the next", STA["channel"] == la.HUNT[2], STA)
HEARD.append((BADGE, hello))
a._pump()
ch = STA["channel"]
_now[0] += la.HOP_MS + 1
a._pump()
check("a badge heard: it stays", STA["channel"] == ch and a.found(_now[0]))
lines()

# on Wi-Fi: no hunting (the network's channel), and Options offers LEAVE WI-FI
STA["connected"] = True
_now[0] += la.STAY_MS + la.HOP_MS + 1
a._pump()
check("on Wi-Fi: the channel stays the network's", STA["channel"] == ch)

# the INFO page
c = bs.CountCtx()
a.draw(c)
texts = [t[0] for t in c.texts]
check("INFO: title, the computer talking, the channel on Wi-Fi, counts, hints",
      "ESP-NOW LINK" in texts and "COMPUTER: UNAVAILABLE" in texts
      and any("(WI-FI)" in t for t in texts) and any(t.startswith("RX 7   TX ") for t in texts)
      and "C: options   F: exit" in texts, texts)
a.inp.data += nb.frame(nb.BROADCAST, b"AM\x01more")
HEARD.append((BADGE, hello))
a._pump()
c = bs.CountCtx()
a.draw(c)
check("INFO: COMPUTER: ONLINE after a packet", "COMPUTER: ONLINE" in [t[0] for t in c.texts])
_now[0] += la.PI_MS + 1
c = bs.CountCtx()
a.draw(c)
check("INFO: UNAVAILABLE again PI_MS after", "COMPUTER: UNAVAILABLE" in [t[0] for t in c.texts])
sent = a.from_pi
a.inp.data += nb.frame(nb.INFO_ASK, b"")
a._pump()
c = bs.CountCtx()
a.draw(c)
check("INFO: ONLINE for a computer that only asks (a listener), nothing on the radio",
      "COMPUTER: ONLINE" in [t[0] for t in c.texts] and a.from_pi == sent)
lines()
check("INFO: the radio heard, by address", any(t[0].startswith("33:7a:c0") for t in c.texts),
      [t[0] for t in c.texts])

# OPTIONS: C opens it; LEAVE WI-FI there while on Wi-Fi
bs.tick(a, fresh=["CONFIRM"])
check("C: OPTIONS", a.page == "options")
c = bs.CountCtx()
a.draw(c)
texts = [t[0] for t in c.texts]
check("OPTIONS: CHANNEL AUTO, LEAVE WI-FI, LEDS, RESET COUNTS, STOP LINK; no NAMES",
      "< CHANNEL: AUTO >" in texts and "LEAVE WI-FI" in texts and "LEDS: ON" in texts
      and not any("NAMES" in t for t in texts)
      and "RESET COUNTS" in texts and "STOP LINK" in texts, texts)
bs.tick(a, fresh=["RIGHT"])
check("right: CHANNEL 1, saved", a.settings["channel"] == 1
      and '"channel": 1' in open(la.EspNowLink._path(None)).read())
bs.tick(a, fresh=["LEFT"])
bs.tick(a, fresh=["LEFT"])
check("left from AUTO: 13", a.settings["channel"] == 13)
bs.tick(a, fresh=["RIGHT"])
check("right from 13: AUTO", a.settings["channel"] == 0)
bs.tick(a, fresh=["DOWN"])
bs.tick(a, fresh=["CONFIRM"])
check("C on LEAVE WI-FI: off the network, channel 1", not STA["connected"] and STA["channel"] == 1)
c = bs.CountCtx()
a.draw(c)
check("LEAVE WI-FI gone once off it", "LEAVE WI-FI" not in [t[0] for t in c.texts])
bs.tick(a, fresh=["DOWN"])          # (from row 1, now LEDS: the list is one shorter)
row = a._rows()[a.sel]
if row != "leds":
    a.sel = a._rows().index("leds")
bs.tick(a, fresh=["CONFIRM"])
check("LEDS off", a.settings["leds"] is False)
a.sel = a._rows().index("reset")
bs.tick(a, fresh=["CONFIRM"])
check("RESET COUNTS", a.to_pi == 0 and a.from_pi == 0 and not a.heard)
bs.tick(a, fresh=["CANCEL"])
check("F: back to INFO", a.page == "info")
stopped = []
a.terminate = lambda *x: stopped.append(1)
bs.tick(a, fresh=["CANCEL"])
check("F on INFO: the link ends and the app exits", not a.running and a.link is None and stopped == [1])

# STOP LINK ends it too
a.running = True
a._open()
stopped.clear()
a.page = "options"
a.sel = a._rows().index("stop")
bs.tick(a, fresh=["CONFIRM"])
check("STOP LINK: the link closed and the app ends", not a.running and a.link is None and stopped)
# no radio: NO ESP-NOW and a red radio, the computer still answered, retried every RETRY_MS
class Broken:
    def __init__(self, channel):
        raise OSError("ESP-NOW not available")


ne.Link = Broken
b = la.EspNowLink()
wire(b)
b.inp.data += nb.frame(nb.MAC_ASK, b"") + nb.frame(nb.INFO_ASK, b"") + nb.frame(nb.BROADCAST, b"x")
b._pump()
a.out = b.out
got = lines()
check("no radio: MAC_ASK and INFO_ASK still answered, channel 0",
      (nb.INFO_IS, b"\x00\x00\x01") in got and any(g[0] == nb.MAC_IS for g in got), got)
check("no radio: a packet from the computer counted as failed", b.fails == 1)
c = bs.CountCtx()
b.draw(c)
texts = [t[0] for t in c.texts]
check("no radio: NO ESP-NOW and why, on INFO", "NO ESP-NOW" in texts
      and "ESP-NOW not available" in texts, texts)
t0 = b.tried
b._pump()
check("no radio: not tried again at once", b.tried == t0)
ne.Link = FakeLink
_now[0] += la.RETRY_MS
b._pump()
check("tried again after RETRY_MS: the radio works, the error gone", b.link is not None and b.err is None)
c = bs.CountCtx()
b.draw(c)
check("then NO ESP-NOW gone", "NO ESP-NOW" not in [t[0] for t in c.texts])

# 0.2.0, on the espnow-bridge library: its pump drives the glow; a fixed channel doesn't
# hunt; STOP (for dongles) leaves the app running; the copy is the library's own
b.glow_in = b.glow_out = 0
HEARD.append((BADGE, hello))
b.inp.data += nb.frame(nb.BROADCAST, b"AM\x01glow")
b._pump()
check("LEDs: a packet heard lights green, one sent blue (the pump's notify)",
      b.glow_in == 4 and b.glow_out == 4, (b.glow_in, b.glow_out))
b.settings["channel"] = 4
b.page = "options"
b.sel = b._rows().index("channel")
bs.tick(b, fresh=["RIGHT"])
ch = STA["channel"]
_now[0] += la.STAY_MS + 3 * la.HOP_MS
b._pump()
check("CHANNEL 5 fixed: on it, no hunting", ch == 5 and STA["channel"] == 5 and b.pump.hunt is None,
      (ch, STA["channel"]))
b.page = "info"
b.inp.data += nb.frame(nb.STOP, b"")
b._pump()
check("STOP from the computer: ignored, the link runs on", b.running and b.link is not None)
import subprocess           # noqa: E402
VENDOR = os.path.join(os.path.dirname(ROOT), "espnow-bridge", "tools", "vendor.py")
if os.path.exists(VENDOR):
    r = subprocess.run([sys.executable, VENDOR, ROOT, "--check", "--host"],
                       capture_output=True, text=True)
    check("espnow_bridge/ is the library's own (vendor.py --check)", r.returncode == 0,
          r.stdout + r.stderr)
else:
    print("skip espnow_bridge/ against the library: no ../espnow-bridge checkout")
print("ALL ESP-NOW LINK TESTS PASSED")
