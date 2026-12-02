"""ESP-NOW broadcast on MicroPython: Link(channel) with send(packet) and recv(), on a
Tildagon badge's firmware or stock MicroPython (an ESP32 with the espnow module, 1.21
or later). From Ace Commander's net_espnow.py (multiplayer), where it was measured:
~5 ms each way, no loss side by side, ~1% at 10 m through a door. Every radio must be
on one Wi-Fi channel: one on a network uses that network's; one that isn't is set to
the channel asked for (and disconnected first, so it stops hunting for its network).

recv() may be read often, so the bigger receive buffer (RXBUF) holds a few frames'
packets; the default ~500 bytes dropped packets. An empty read makes no garbage (any()
first: stats() makes a tuple); irecv() reuses its buffers, so a packet makes none either.

On the Tildagon (Ace Commander build 161: a host crashed with "ESPNow.recv(): buffer
error", four badges), read from the firmware and MicroPython 1.28's source:
- The firmware has an ESP-NOW service (system.espnow.espnow_service, started at
  boot) whose background task reads every packet too, into the same buffer (all
  ESPNow objects share one radio, and espnow.ESPNow._data is one class buffer):
  it took some of our packets, and the two readers broke together. While we have
  the radio, its reader is paused (its task cancelled) and started again on close().
- The radio writes a packet into the receive buffer in three pieces (header, sender,
  message: modespnow.c recv_cb, on the Wi-Fi task); a read between them finds the
  header but not the rest and raises "buffer error", and the buffer is then out of
  step for good. rx_packets (stats()[3]) counts a packet only once it is all
  written, so recv() reads no more than it has counted: never half a packet. If a
  read fails anyway, the radio is restarted (an empty buffer).
- rxbuf takes effect only when ESP-NOW starts (espnow_init), and the service had
  already started it: RXBUF never applied. We restart it (active False, True).
- The service sets Wi-Fi power saving (which drops ESP-NOW packets) every 10 s
  unless someone listens for its EspNowReceiveEvent: we listen (never called, its
  reader being paused) and switch power saving off.
Without the service (stock MicroPython), only the counting and the restart apply.
"""
CHANNEL = 1
RXBUF = 4096
BROADCAST = b"\xff" * 6
_NONE = (None, None)


async def _never(event):
    pass                        # (the service's reader is paused: nothing comes)


def _service():
    """The firmware's ESP-NOW service, the scheduler and the event bus, or None."""
    try:
        from system.espnow import espnow_service, EspNowReceiveEvent
        from system.scheduler import scheduler
        from system.eventbus import eventbus
    except Exception:
        return None
    return espnow_service, EspNowReceiveEvent, scheduler, eventbus


class Link:
    def __init__(self, channel=CHANNEL):
        self.channel_wanted = channel
        self.e = None
        self.paused = None      # the service's reader task we cancelled (to restart)
        self.listening = None
        self.restarts = 0       # radio restarts after a bad read (for the log)
        self.fails = 0          # sends the radio refused
        self._open()

    def _open(self):
        import network
        import espnow
        sta = network.WLAN(network.STA_IF)
        sta.active(True)
        if not sta.isconnected():
            try:
                sta.disconnect()
            except Exception:
                pass
            sta.config(channel=self.channel_wanted)
        self._pause_service()
        try:
            sta.config(pm=sta.PM_NONE)  # power saving drops ESP-NOW packets
        except Exception:
            pass
        self.e = espnow.ESPNow()
        self._restart()
        self.id = bytes(sta.config("mac"))
        self.channel = sta.config("channel")

    def _restart(self):
        """ESP-NOW off and on: an empty receive buffer of RXBUF, the broadcast peer."""
        e = self.e
        try:
            e.active(False)
        except Exception:
            pass
        try:
            e.config(rxbuf=RXBUF)
        except Exception:
            pass
        e.active(True)
        try:
            e.add_peer(BROADCAST)
        except OSError:
            pass                # already a peer
        self.seen = e.stats()[3]    # packets written so far (the count never resets)
        self.ready = 0          # counted but not yet read

    def _pause_service(self):
        s = _service()
        if s is None or self.paused is not None:
            return
        svc, event, scheduler, eventbus = s
        task = scheduler.background_tasks.get(svc)
        if task is not None:
            task.cancel()
            del scheduler.background_tasks[svc]
            self.paused = svc
        if self.listening is None:  # so the service keeps the radio awake
            eventbus.on_async(event, _never, self)
            self.listening = (eventbus, event)

    def current_channel(self):
        """The radio's channel now (a network's, if on one), or None."""
        import network
        try:
            return network.WLAN(network.STA_IF).config("channel")
        except Exception:
            return None

    def on_wifi(self):
        """On a Wi-Fi network: then on its channel, which can't be changed."""
        import network
        try:
            return network.WLAN(network.STA_IF).isconnected()
        except Exception:
            return False

    def set_channel(self, ch):
        """Move to channel ch (not while on a network: False)."""
        if self.on_wifi():
            return False
        import network
        try:
            network.WLAN(network.STA_IF).config(channel=ch)
        except Exception:
            return False
        self.channel = ch
        return True

    can_leave_wifi = on_wifi    # (Ace Commander's NETWORK INFO asks this name)

    def leave_wifi(self):
        """Off the network and onto CHANNEL, where badges off any network are."""
        import network
        sta = network.WLAN(network.STA_IF)
        try:
            sta.disconnect()
        except Exception:
            pass
        try:
            sta.config(channel=self.channel_wanted)
        except Exception:
            pass
        try:
            self.channel = sta.config("channel")
        except Exception:
            self.channel = self.channel_wanted

    def close(self):
        """Give the radio back: the firmware's ESP-NOW service reads it again."""
        if self.e is None:
            return
        self.e = None
        if self.listening is not None:
            eventbus, event = self.listening
            self.listening = None
            try:
                eventbus.remove(event, _never, self)
            except Exception:
                pass
        svc = self.paused
        self.paused = None
        if svc is not None:
            s = _service()
            if s is not None:
                import asyncio
                s[2].background_tasks[svc] = asyncio.create_task(svc.background_task())

    def send(self, msg):
        """Broadcast one packet (at most 250 bytes). False if the radio refused it
        (a full send queue): nothing is retried, the next packet will do."""
        if self.e is None:
            self._open()        # back after close()
        try:
            return self.e.send(BROADCAST, msg, False) is not False
        except OSError:
            self.fails += 1
            return False

    def recv(self):
        """(sender, packet) or (None, None). Both are buffers the radio reuses:
        copy what you keep. Only packets the radio has finished writing."""
        e = self.e
        if e is None:
            self._open()
            e = self.e
        if self.ready <= 0:
            if not e.any():     # nothing in the buffer: no stats() (a new tuple each call:
                return _NONE    # 32 bytes of garbage on every empty read, measured on a badge)
            n = e.stats()[3]
            self.ready = n - self.seen
            self.seen = n
            if self.ready <= 0:
                self.ready = 0
                return _NONE
        self.ready -= 1
        try:
            r = e.irecv(0)
        except ValueError:      # "buffer error": out of step; start the buffer afresh
            self.restarts += 1
            print("espnow_bridge.radio: receive buffer error, radio restarted (%d)" % self.restarts)
            self._restart()
            return _NONE
        if r[0] is None:
            self.ready = 0      # (dropped as the buffer was full: none left)
        return r
