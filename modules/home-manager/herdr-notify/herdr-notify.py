"""Watch Herdr's event stream and push alerts to ntfy.

"Needs you" (blocked or error) always alerts; if Herdr says the session is on
screen somewhere, it waits longer first, in case someone is already answering.
"Done" alerts only if nobody has looked at that turn (label `herdr.seen`, see
docs/labels.md in herdrdev/herdr-app).
"""

import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request

HC = os.environ["HC"]
NTFY_URL = os.environ["NTFY_URL"]
NTFY_TOPIC = os.environ["NTFY_TOPIC"]
CORE_SOCKET = os.path.join(os.environ["XDG_RUNTIME_DIR"], "herdr-core", "default.sock")

GRACE = 5  # let a status settle before alerting
SEEN_GRACE = 60  # "needs you" while the session is on screen
RETRY = 15  # after ntfy refuses an alert
SILENCE = 60  # the core sends a heartbeat every 15s

KINDS = {
    "permission": "Needs permission",
    "question": "Has a question",
    "auth": "Needs you to sign in",
}


def word(rec):
    return (rec.get("status") or {}).get("state")


def needs_you(rec):
    return word(rec) in ("blocked", "error")


def turn(rec):
    return rec.get("turn") or 0


def seen(rec):
    try:
        return int(rec["labels"]["herdr.seen"]) >= turn(rec)
    except (KeyError, TypeError, ValueError):
        return False


def publish(addr, rec):
    status = rec.get("status") or {}
    where = (rec.get("labels") or {}).get("where") or rec.get("name") or addr
    if needs_you(rec):
        title, priority, tag = f"{where} needs you", 4, "raising_hand"
        reason = "Hit an error" if word(rec) == "error" else KINDS.get(status.get("kind"))
    else:
        title, priority, tag = f"{where} is done", 3, "white_check_mark"
        reason = None
    message = " · ".join(filter(None, [reason, status.get("msg"), rec.get("title")]))
    body = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": message or rec.get("cwd") or addr,
        "priority": priority,
        "tags": [tag],
    }
    request = urllib.request.Request(NTFY_URL, json.dumps(body).encode())
    urllib.request.urlopen(request, timeout=5).close()
    print(f"sent: {title}", flush=True)


class Watcher:
    def __init__(self):
        self.terminals = {}
        self.pending = {}  # address -> (when to alert, when it was noticed)

    def update(self, addr, new):
        old = self.terminals.get(addr)
        self.terminals[addr] = new
        now = time.monotonic()
        if word(new) in (None, "working"):
            self.pending.pop(addr, None)
        elif needs_you(new):
            if old is None or not needs_you(old):
                self.pending[addr] = (now + GRACE, now)
        elif old is not None:
            if turn(new) > turn(old):
                self.pending[addr] = (now + GRACE, now)
            elif needs_you(old):
                self.pending.pop(addr, None)  # answered without a new turn

    def forget(self, addr):
        self.terminals.pop(addr, None)
        self.pending.pop(addr, None)

    def snapshot(self, records):
        live = {r["address"]: r for r in records if r.get("state") == "live"}
        for addr in self.terminals.keys() - live.keys():
            self.forget(addr)
        for addr, rec in live.items():
            self.update(addr, rec)

    def event(self, kind, addr, data):
        if kind in ("finished", "removed"):
            self.forget(addr)
        elif "address" in data:  # a whole record: created, restarted
            self.update(addr, data)
        elif addr in self.terminals and kind in ("status", "turn", "labels", "title"):
            # Only the field the event is named after: a turn event also carries
            # `state`, which means something else in the record.
            self.update(addr, {**self.terminals[addr], kind: data.get(kind)})

    def line(self, text):
        message = json.loads(text)
        params = message.get("params") or message
        if "terminals" in params:  # first line, or `missed` after falling behind
            self.snapshot(params["terminals"])
        elif message.get("method") == "event" and params.get("terminal"):
            self.event(params["type"], params["terminal"], params.get("data") or {})

    def alert_due(self):
        now = time.monotonic()
        for addr, (due, noticed) in list(self.pending.items()):
            if due > now:
                continue
            rec = self.terminals[addr]
            if seen(rec):
                if not needs_you(rec):
                    del self.pending[addr]
                    continue
                if now < noticed + SEEN_GRACE:
                    self.pending[addr] = (noticed + SEEN_GRACE, noticed)
                    continue
            try:
                publish(addr, rec)
                del self.pending[addr]
            except OSError as error:
                print(f"ntfy: {error}, retrying", flush=True)
                self.pending[addr] = (now + RETRY, noticed)

    def follow(self):
        """Follow one `hc events` until it ends or goes quiet."""
        process = subprocess.Popen([HC, "events", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        lines = queue.Queue()

        def read():
            for text in process.stdout:
                lines.put(text)
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        heard = time.monotonic()
        try:
            while time.monotonic() - heard < SILENCE:
                try:
                    text = lines.get(timeout=1)
                except queue.Empty:
                    pass
                else:
                    if text is None:
                        return
                    heard = time.monotonic()
                    self.line(text)
                self.alert_due()
        finally:
            process.kill()
            process.wait()


def core_running():
    # Any `hc` command starts a stopped core, so look before calling it.
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(CORE_SOCKET)
            return True
        except OSError:
            return False


def main():
    watcher = Watcher()
    while True:
        if core_running():
            watcher.follow()
        time.sleep(3)


if __name__ == "__main__":
    main()
