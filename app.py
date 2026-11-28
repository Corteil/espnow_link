"""ESP-NOW Link: a 2024 badge as the ESP-NOW radio for a computer on USB (Brian,
2026-11-28). Plugged in and started, it passes packets both ways between ESP-NOW
broadcast and the USB serial port, so any program on a Pi, a PC or the CardputerZero
can talk to badges; Ace Commander's multiplayer uses it (run.py --bridge). The
computer's side is link_host.py (or Ace Commander's hosts/pi/net_bridge.py).

On USB each packet is a line: ">" from the computer, "<" to it, then the 6-byte
radio address (the sender's; going out, ignored: everything is broadcast) and the
packet, in hex. Special addresses from the computer: MAC_ASK (answered with MAC_IS
and this badge's address) and INFO_ASK (answered with INFO_IS: the channel, and
whether badges are heard). The firmware's own prints share the port; the computer
skips them. Hex has no Ctrl-C, so mpremote still works while it runs.

It runs in background_task while the app is open; F on INFO (or STOP LINK in
Options) ends it and gives the radio back to the firmware (Brian: it shouldn't run
in the background). The radio is
net_espnow.py (from Ace Commander: it pauses the firmware's ESP-NOW service).

INFO: whether the computer is ONLINE (or UNAVAILABLE), the channel, Wi-Fi, packets RX (heard) and TX (sent), the
nodes found (the badges heard) and how long ago (by address, or by name for packets it knows: NAMES).
OPTIONS (saved in espnow_link.json): CHANNEL AUTO (hunts the badges' channel: one on a
Wi-Fi network is on its channel, the others on 1) or 1-13; LEAVE WI-FI (so the
channel can change); NAMES (ACE COMMANDER: commanders' names from its lobby packets,
or OFF: addresses); LEDS (the ring flashes green for packets heard, blue for packets
sent); RESET COUNTS; STOP LINK.
"""
import json
import select
import sys
import time
from binascii import hexlify, unhexlify

import app
from events.input import Buttons, BUTTON_TYPES

from . import net_espnow

MAC_ASK = b"MAC?!!"
MAC_IS = b"MAC=!!"
INFO_ASK = b"INFO?!"
INFO_IS = b"INFO=!"
STOP = b"STOP!!"            # (for the 2022 dongle; the app ignores it)
HUNT = (1, 6, 11, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13)    # AUTO tries these, in order
HOP_MS = 1500               # this long on a channel with nobody heard, then the next
STAY_MS = 8000              # stays this long after the last badge heard
GONE_MS = 10000             # a badge not heard for this long is off the list
RETRY_MS = 2000             # the radio tried again this often while it won't start
PI_MS = 3000                # the computer counts as talking this long after a line
LINE_MAX = 600              # a longer line is junk


def ace_name(msg):
    """A name from an Ace Commander lobby packet (netplay.MAGIC "AM"; duel.HELLO,
    START_PKT or END_PKT, the name 16 bytes at 12, duel.FMT), or None. Since Ace
    Commander build 175 its packets come in an envelope (0xA1, the 6-byte player id,
    then the packet), which is skipped; older builds' have none."""
    if len(msg) >= 9 and msg[0] == 0xA1 and msg[7:9] == b"AM":
        msg = msg[7:]
    if len(msg) >= 28 and msg[:2] == b"AM" and msg[2] in (2, 3, 4):
        try:
            return msg[12:28].decode().strip() or None
        except Exception:
            return None
    return None


NAMERS = {"ace": ace_name}  # NAMES options: a function from a packet to a name, or None

WHITE = (1.0, 1.0, 1.0)
GREY = (0.55, 0.55, 0.55)
GREEN = (0.2, 1.0, 0.3)
YELLOW = (1.0, 0.85, 0.1)
RED = (1.0, 0.25, 0.2)
CYAN = (0.2, 0.85, 1.0)

OPTIONS = ("channel", "wifi", "names", "leds", "reset", "stop")


def _hexmac(b):
    return ":".join("%02x" % x for x in b)


def _ms():
    return time.ticks_ms()


class EspNowLink(app.App):
    def __init__(self):
        super().__init__()
        self.buttons = Buttons(self)
        self.page = "info"
        self.sel = 0
        self.settings = {"channel": 0, "leds": True, "names": "ace"}     # channel 0: AUTO
        self._load()
        self.link = None
        self.mac = bytes(6)
        self.err = None
        self.tried = None       # when the radio was last tried (it retries every RETRY_MS)
        self.running = True
        self.out = sys.stdout.buffer
        self.inp = sys.stdin.buffer
        self.poll = select.poll()
        self.poll.register(self.inp, select.POLLIN)
        self.buf = bytearray()
        self._reset_counts()
        self.hunt_i = 0
        self.on_ch = _ms()
        self.last_badge = None
        self.glow_in = self.glow_out = 0
        self.leds_on = False

    # ---- settings
    def _path(self):
        d = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
        return d + "/espnow_link.json"

    def _load(self):
        try:
            with open(self._path()) as f:
                self.settings.update(json.load(f))
        except Exception:
            pass

    def _save(self):
        try:
            with open(self._path(), "w") as f:
                json.dump(self.settings, f)
        except Exception:
            pass

    def _reset_counts(self):
        self.to_pi = 0
        self.from_pi = 0
        self.usb_in = 0         # bytes read from the computer
        self.fails = 0
        self.pi_t = None
        self.heard = {}         # address -> [last heard ms, name]

    # ---- the radio
    def _sta(self):
        import network
        return network.WLAN(network.STA_IF)

    def _open(self):
        ch = self.settings["channel"] or HUNT[0]
        self.link = net_espnow.Link(ch)
        self.mac = bytes(self.link.id)

    def channel(self):
        try:
            return self._sta().config("channel")
        except Exception:
            return None

    def on_wifi(self):
        try:
            return self._sta().isconnected()
        except Exception:
            return False

    def _set_channel(self, ch):
        if self.on_wifi():
            return              # on a network: its channel, not ours
        try:
            self._sta().config(channel=ch)
        except Exception:
            pass
        self.on_ch = _ms()
        self.last_badge = None

    def found(self, now):
        return self.last_badge is not None and time.ticks_diff(now, self.last_badge) < STAY_MS

    def _line(self, raw):
        self.out.write(b"<" + hexlify(raw) + b"\n")

    def _try_radio(self, now):
        """Open the radio if it isn't, at most every RETRY_MS; any error is kept in
        self.err and shown (NO ESP-NOW and a red radio)."""
        if self.link is not None:
            return
        if self.tried is not None and time.ticks_diff(now, self.tried) < RETRY_MS:
            return
        self.tried = now
        try:
            self._open()
            self.err = None
        except Exception as e:
            self.link = None
            self.err = (str(e) or e.__class__.__name__)[:40]
            print("ESP-NOW Link: no radio:", self.err)

    def _pump(self):
        now = _ms()
        self._try_radio(now)
        link = self.link
        # the radio to USB
        for _ in range(16 if link is not None else 0):
            mac, msg = link.recv()
            if msg is None:
                break
            mac = bytes(mac)
            msg = bytes(msg)
            self._line(mac + msg)
            self.to_pi += 1
            self.glow_in = 4
            self.last_badge = now
            h = self.heard.get(mac)
            if h is None:
                h = self.heard[mac] = [now, None]
            h[0] = now
            namer = NAMERS.get(self.settings["names"])
            if namer is not None:
                nm = namer(msg)
                if nm:
                    h[1] = nm
        # USB to the radio: ">" lines of hex
        while self.poll.poll(0):
            c = self.inp.read(1)
            self.usb_in += 1
            if c != b"\n":
                if len(self.buf) < LINE_MAX:
                    self.buf += c
                continue
            line = bytes(self.buf).strip()
            self.buf = bytearray()
            if len(line) < 13 or line[:1] != b">":
                continue
            try:
                raw = unhexlify(line[1:])
            except ValueError:
                continue
            addr, msg = raw[:6], raw[6:]
            if addr == MAC_ASK:
                self._line(MAC_IS + self.mac)
            elif addr == INFO_ASK:
                ch = (self.channel() or 0) if link is not None else 0   # 0: no ESP-NOW
                self._line(INFO_IS + bytes((ch, 1 if self.found(now) else 0)))
            elif addr == STOP:
                pass
            elif msg:
                try:
                    link.send(msg)
                except Exception:
                    self.fails += 1     # (no radio: counted, not sent)
                self.from_pi += 1
                self.pi_t = now
                self.glow_out = 4
        # AUTO, off any network, nobody heard lately: the next channel
        if link is not None and self.settings["channel"] == 0 and not self.found(now) and not self.on_wifi():
            if time.ticks_diff(now, self.on_ch) >= HOP_MS:
                self.hunt_i = (self.hunt_i + 1) % len(HUNT)
                self._set_channel(HUNT[self.hunt_i])

    def _leds(self):
        """The ring: green for packets heard, blue for packets sent, fading."""
        try:
            from tildagonos import tildagonos
            from system.eventbus import eventbus
            from system.patterndisplay.events import PatternDisable, PatternEnable
        except Exception:
            return
        if not self.settings["leds"]:
            if self.leds_on:
                self.leds_on = False
                eventbus.emit(PatternEnable())
            return
        if not self.leds_on:
            self.leds_on = True
            eventbus.emit(PatternDisable())
        g = self.glow_in * 40
        b = self.glow_out * 50
        for i in range(1, 13):
            tildagonos.leds[i] = (0, g, b) if i % 2 else (0, g // 2, b)
        tildagonos.leds.write()
        self.glow_in = max(0, self.glow_in - 1)
        self.glow_out = max(0, self.glow_out - 1)

    async def background_task(self):
        """The link: runs whether or not the app is on screen. (asyncio's own
        sleep_ms: the firmware's async_helpers has none on 2026 firmware, and a
        background task that raises dies without a word.)"""
        import asyncio
        sleep_ms = asyncio.sleep_ms
        t = 0
        while self.running:
            try:
                self._pump()
            except Exception as e:
                self.err = str(e)[:40]
            t += 1
            if t % 10 == 0:
                try:
                    self._leds()
                except Exception as e:
                    self.err = ("LEDS: " + str(e))[:40]
            await sleep_ms(5)

    def stop(self):
        self.running = False
        if self.link is not None:
            try:
                self.link.close()       # the firmware's ESP-NOW service has the radio back
            except Exception:
                pass
            self.link = None
        if self.leds_on:
            try:
                from system.eventbus import eventbus
                from system.patterndisplay.events import PatternEnable
                eventbus.emit(PatternEnable())
            except Exception:
                pass
            self.leds_on = False
        self.terminate()

    # ---- the pages
    def _pressed(self, name):
        return self.buttons.pressed(BUTTON_TYPES[name])

    def update(self, delta):
        if self.page == "info":
            if self._pressed("CANCEL"):
                self.buttons.clear()
                self.stop()             # F ends the link (Brian: no running in the background)
            elif self._pressed("CONFIRM"):
                self.page = "options"
                self.sel = 0
            return True
        rows = self._rows()
        if self._pressed("CANCEL"):
            self.page = "info"
        elif self._pressed("UP"):
            self.sel = (self.sel - 1) % len(rows)
        elif self._pressed("DOWN"):
            self.sel = (self.sel + 1) % len(rows)
        else:
            step = 1 if self._pressed("RIGHT") else (-1 if self._pressed("LEFT") else 0)
            ok = self._pressed("CONFIRM")
            if step or ok:
                self._change(rows[self.sel], step or 1, ok)
        return True

    def _rows(self):
        return [r for r in OPTIONS if r != "wifi" or self.on_wifi()]

    def _change(self, row, step, ok):
        s = self.settings
        if row == "channel":
            s["channel"] = (s["channel"] + step) % 14      # 0 AUTO, 1-13
            self._save()
            if s["channel"]:
                self._set_channel(s["channel"])
        elif row == "wifi" and ok:
            if self.link is not None:
                self.link.leave_wifi()
            self.on_ch = _ms()
        elif row == "names":
            s["names"] = None if s["names"] else "ace"
            self._save()
        elif row == "leds":
            s["leds"] = not s["leds"]
            self._save()
        elif row == "reset" and ok:
            self._reset_counts()
        elif row == "stop" and ok:
            self.stop()

    def _text(self, ctx, s, y, size, rgb):
        ctx.font_size = size
        ctx.text_align = ctx.CENTER
        ctx.text_baseline = ctx.MIDDLE
        ctx.rgb(*rgb).move_to(0, y).text(s)

    def draw(self, ctx):
        ctx.rgb(0, 0, 0).rectangle(-120, -120, 240, 240).fill()
        if self.page == "info":
            self._draw_info(ctx)
        else:
            self._draw_options(ctx)
        self.draw_overlays(ctx)

    def _radio_icon(self, ctx, x, y, ok):
        """A mast with waves either side: green while ESP-NOW works, red and struck
        through while it doesn't."""
        rgb = GREEN if ok else RED
        ctx.line_width = 2
        ctx.rgb(*rgb).begin_path()
        ctx.move_to(x, y - 2).line_to(x, y + 8).stroke()
        for r in (4, 8):
            ctx.begin_path()
            ctx.arc(x, y - 2, r, -0.7, 0.7, False).stroke()
            ctx.begin_path()
            ctx.arc(x, y - 2, r, 3.14159 - 0.7, 3.14159 + 0.7, False).stroke()
        if not ok:
            ctx.begin_path()
            ctx.move_to(x - 10, y + 8).line_to(x + 10, y - 10).stroke()
        ctx.line_width = 1

    def _draw_info(self, ctx):
        t = self._text
        now = _ms()
        ok = self.link is not None
        self._radio_icon(ctx, 0, -98, ok)              # alone at the top, the lines below it
        t(ctx, "ESP-NOW LINK", -78, 18, YELLOW)
        pi = self.pi_t is not None and time.ticks_diff(now, self.pi_t) < PI_MS
        t(ctx, "COMPUTER: ONLINE" if pi else "COMPUTER: UNAVAILABLE", -60, 13, GREEN if pi else RED)
        ch = self.channel()
        if not ok:
            cs, col = "NO ESP-NOW", RED
        elif self.on_wifi():
            cs, col = "CH %s (WI-FI)" % ch, YELLOW
        elif self.settings["channel"]:
            cs, col = "CH %s FIXED" % ch, WHITE
        elif self.found(now):
            cs, col = "CH %s AUTO: FOUND" % ch, GREEN
        else:
            cs, col = "CH %s AUTO: HUNTING" % ch, GREY
        t(ctx, cs, -45, 13, col)
        t(ctx, "RX %d   TX %d   USB %d" % (self.to_pi, self.from_pi, self.usb_in),
          -30, 12, CYAN)     # heard, sent; bytes from the computer
        named = self.settings["names"] is not None
        live = [(h[0], (named and h[1]) or _hexmac(m[3:])) for m, h in self.heard.items()
                if time.ticks_diff(now, h[0]) < GONE_MS]
        live.sort(reverse=True)
        t(ctx, "NODES FOUND: %d" % len(live), -14, 13, WHITE)
        y = 1
        for when, name in live[:4]:
            ago = time.ticks_diff(now, when) // 1000
            t(ctx, "%s  %ds" % (name[:14], ago), y, 12, GREEN if ago < 2 else GREY)
            y += 13
        if self.err:
            t(ctx, self.err[:28], 62, 10, RED)
        elif self.link is not None:
            t(ctx, "YOU: " + _hexmac(self.mac[3:]), 62, 11, GREY)
        t(ctx, "C: options   F: exit", 82, 12, GREY)

    def _draw_options(self, ctx):
        t = self._text
        t(ctx, "OPTIONS", -86, 18, YELLOW)
        s = self.settings
        y = -62
        rows = self._rows()
        if self.sel >= len(rows):
            self.sel = len(rows) - 1
        for i, row in enumerate(rows):
            if row == "channel":
                v = "CHANNEL: " + ("AUTO" if s["channel"] == 0 else str(s["channel"]))
            elif row == "wifi":
                v = "LEAVE WI-FI"
            elif row == "names":
                v = "NAMES: " + ("ACE COMMANDER" if s["names"] else "OFF")
            elif row == "leds":
                v = "LEDS: " + ("ON" if s["leds"] else "OFF")
            elif row == "reset":
                v = "RESET COUNTS"
            else:
                v = "STOP LINK"
            on = i == self.sel
            t(ctx, ("< %s >" if on else "%s") % v, y, 14 if on else 12, GREEN if on else GREY)
            y += 19
        notes = {"channel": "AUTO finds the badges' channel",
                 "wifi": "a badge on Wi-Fi is on its channel",
                 "names": "names from packets it knows",
                 "leds": "green heard, blue sent",
                 "reset": "the counts and badges heard",
                 "stop": "ends the link, frees the radio"}
        t(ctx, notes[rows[self.sel]], 72, 11, CYAN)
        t(ctx, "C / left right: change   F: back", 90, 11, GREY)


__app_export__ = EspNowLink
