"""Watch Herdr's event stream and push alerts to ntfy for ignored sessions.

"Needs you" (blocked or error) alerts if it is still waiting after IGNORED
seconds, "done" if by then nobody has looked at that turn (label `herdr.seen`,
see docs/labels.md in herdrdev/herdr-app). Dealing with a session at the
computer in that time keeps the phone quiet.

Sessions on a route (blakespiers-skills, skills/ask/scripts/route) say more through
labels. `route.quiet` is the last turn nobody needs to hear about. `route.needs` is
what a lead wants from you and `route.ended` how its route ended, both only for the
turn in `route.asked`. `route.step` marks a step: one that stops without a quiet
turn needs you.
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

IGNORED = 60  # how long a session waits for someone before the phone hears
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


def label(rec, key):
    return (rec.get("labels") or {}).get(key)


def covers_turn(rec, key):
    """Does the turn number in this label reach the last turn?"""
    try:
        return int(label(rec, key)) >= turn(rec)
    except (TypeError, ValueError):
        return False


def nothing_new(rec):
    return covers_turn(rec, "herdr.seen") or covers_turn(rec, "route.quiet")


def this_turns(rec, key):
    return label(rec, key) if covers_turn(rec, "route.asked") else None


def publish(addr, rec):
    status = rec.get("status") or {}
    where = label(rec, "where") or rec.get("name") or addr
    if needs_you(rec):
        title, priority, tag = f"{where} needs you", 4, "raising_hand"
        reason = "Hit an error" if word(rec) == "error" else KINDS.get(status.get("kind"))
    elif this_turns(rec, "route.needs") or label(rec, "route.step"):
        reason = this_turns(rec, "route.needs")
        where = where.removesuffix(f": {reason}")  # a lead's tab is named after it
        title, priority, tag = f"{where} needs you", 4, "raising_hand"
    else:
        title, priority, tag = f"{where} is done", 3, "white_check_mark"
        reason = this_turns(rec, "route.ended")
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
        self.pending = {}  # address -> when to alert
        self.told = {}  # address -> the `route.needs` last sent, and what you'd seen by then

    def update(self, addr, new):
        old = self.terminals.get(addr)
        self.terminals[addr] = new
        if not label(new, "route.needs"):
            self.told.pop(addr, None)
        due = time.monotonic() + IGNORED
        if word(new) in (None, "working"):
            self.pending.pop(addr, None)
        elif needs_you(new):
            if old is None or not needs_you(old):
                self.pending[addr] = due
        elif old is not None:
            if turn(new) > turn(old):
                self.pending[addr] = due
            elif needs_you(old):
                self.pending.pop(addr, None)  # answered without a new turn

    def forget(self, addr):
        self.terminals.pop(addr, None)
        self.pending.pop(addr, None)
        self.told.pop(addr, None)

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
        for addr, due in list(self.pending.items()):
            if due > now:
                continue
            rec = self.terminals[addr]
            need = this_turns(rec, "route.needs")
            ask = need and (need, label(rec, "herdr.seen"))
            if not needs_you(rec) and (nothing_new(rec) or (ask and ask == self.told.get(addr))):
                del self.pending[addr]
                continue
            try:
                publish(addr, rec)
                del self.pending[addr]
                if ask and not needs_you(rec):
                    self.told[addr] = ask
            except OSError as error:
                print(f"ntfy: {error}, retrying", flush=True)
                self.pending[addr] = now + RETRY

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
