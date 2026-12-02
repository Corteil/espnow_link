"""Put ESP-NOW Link on a 2024 badge: the app's files into /apps/espnow_link/ (the library's
device files into its espnow_bridge/), one file per mpremote call, each checked by
SHA-256 afterwards. A net_espnow.py left by 0.1.x is removed (espnow_bridge/radio.py now).

    python3 tools/install.py PORT        (e.g. /dev/ttyACM2; Windows COM5)
"""
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ("__init__.py", "app.py", "tildagon.toml", "metadata.json",
         "espnow_bridge/__init__.py", "espnow_bridge/protocol.py", "espnow_bridge/radio.py",
         "espnow_bridge/pump.py")      # (not host.py: the computer's side)
DEST = "/apps/espnow_link/"


def mp(port, *args):
    return subprocess.run(["mpremote", "connect", port] + list(args),
                          capture_output=True, text=True, timeout=60)


def install(port):
    mp(port, "fs", "mkdir", DEST)           # (fails harmlessly if it is there)
    mp(port, "fs", "mkdir", DEST + "espnow_bridge")
    mp(port, "fs", "rm", ":" + DEST + "net_espnow.py")     # (0.1.x's; harmless if not there)
    for n in FILES:
        r = mp(port, "fs", "cp", os.path.join(ROOT, n), ":" + DEST + n)
        if r.returncode:
            sys.exit("copy %s failed: %s" % (n, (r.stderr or r.stdout)[-200:]))
    code = ("import hashlib,binascii\n"
            "for n in %r:\n"
            " print(n, binascii.hexlify(hashlib.sha256(open(%r+n,'rb').read()).digest()).decode())"
            % (list(FILES), DEST))
    r = mp(port, "exec", code)
    on = dict(line.split() for line in r.stdout.splitlines() if len(line.split()) == 2)
    bad = [n for n in FILES
           if on.get(n) != hashlib.sha256(open(os.path.join(ROOT, n), "rb").read()).hexdigest()]
    if bad:
        sys.exit("checksums differ on the badge: %s" % bad)
    print("%d files on the badge in %s, checksums match" % (len(FILES), DEST))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    install(sys.argv[1])
