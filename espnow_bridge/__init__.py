"""espnow-bridge: ESP-NOW broadcast to and from a computer over USB serial.

Device side (MicroPython: a Tildagon badge's firmware or stock MicroPython on an ESP32):
    protocol  the line format both sides speak
    radio     ESP-NOW broadcast (Link): send, recv, channel
    pump      the loop between the radio and USB (Pump.step)
Computer side (CPython, pyserial):
    host      find the bridge on USB and talk through it (Link)
"""
VERSION = "0.1.3"
