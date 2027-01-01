"""Feeds `hc events` lines to the watcher and reads what it would send.

Run: nix shell nixpkgs#python3 -c python3 -m unittest discover modules/home-manager/herdr-notify
"""

import importlib.util
import json
import os
import pathlib
import unittest
from unittest import mock

os.environ.update(HC="hc", NTFY_URL="http://ntfy", NTFY_TOPIC="herdr", XDG_RUNTIME_DIR="/run/user/0")
spec = importlib.util.spec_from_file_location("herdr_notify", pathlib.Path(__file__).with_name("herdr-notify.py"))
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)


class Alerts(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.sent = []
        self.watcher = notify.Watcher()
        for target, fake in (
            ("time.monotonic", lambda: self.now),
            ("urllib.request.urlopen", self.urlopen),
            ("builtins.print", lambda *a, **k: None),
        ):
            patch = mock.patch(target, fake)
            patch.start()
            self.addCleanup(patch.stop)
        self.labels = {"where": "farm / Lead", "herdr.seen": "0"}
        self.line({"terminals": [{"address": "t1", "state": "live", "turn": 0, "title": "a title",
                                  "labels": self.labels, "status": {"state": "working"}}]})

    def urlopen(self, request, timeout):
        body = json.loads(request.data)
        self.sent.append((body["title"], body["message"]))
        return mock.Mock()

    def line(self, params):
        self.watcher.line(json.dumps({"params": params}))

    def event(self, kind, value):
        self.watcher.line(json.dumps({"method": "event", "params": {"type": kind, "terminal": "t1", "data": {kind: value}}}))

    def label(self, **changes):
        self.labels = {**self.labels, **{k.replace("_", "."): v for k, v in changes.items()}}
        self.event("labels", self.labels)

    def stop(self, turn, state="done"):
        self.event("status", {"state": state})
        self.event("turn", turn)

    def wait(self, seconds=61):
        self.now += seconds
        self.watcher.alert_due()

    def test_a_session_outside_a_route_still_says_done(self):
        self.stop(1)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead is done", "a title")])

    def test_a_turn_marked_quiet_sends_nothing(self):
        self.label(route_quiet="1")
        self.stop(1)
        self.wait()
        self.assertEqual(self.sent, [])

    def test_the_turn_after_a_quiet_one_is_news_again(self):
        self.label(route_quiet="1", route_step="m1:3")
        self.stop(1)
        self.wait()
        self.event("status", {"state": "working"})
        self.stop(2)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead needs you", "a title")])

    def test_a_step_that_stops_unfinished_needs_you(self):
        self.label(route_step="m1:3")
        self.stop(1)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead needs you", "a title")])

    def test_a_lead_says_what_it_needs(self):
        self.label(route_needs="merge 2 PRs", route_asked="1")
        self.stop(1)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead needs you", "merge 2 PRs · a title")])

    def test_a_need_in_the_tab_name_is_said_once(self):
        self.label(route_needs="merge 2 PRs", route_asked="1", where="farm / Lead: merge 2 PRs")
        self.stop(1)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead needs you", "merge 2 PRs · a title")])

    def ask(self, turn, **changes):
        self.event("status", {"state": "working"})
        self.label(route_needs="merge 2 PRs", route_asked=str(turn), route_quiet="", **changes)
        self.stop(turn)
        self.wait()

    def test_a_need_still_waiting_unseen_is_sent_once(self):
        self.ask(1)
        self.ask(2)
        self.assertEqual(len(self.sent), 1)

    def test_the_same_words_after_you_looked_are_a_new_need(self):
        self.ask(1)
        self.ask(2, herdr_seen="1")
        self.assertEqual(len(self.sent), 2)

    def test_the_same_words_after_the_need_cleared_are_a_new_need(self):
        self.ask(1)
        self.label(route_needs="", route_asked="", route_quiet="2")
        self.stop(2)
        self.ask(3)
        self.assertEqual(len(self.sent), 2)

    def test_a_lead_that_forgets_its_flag_alerts_as_if_it_had_none(self):
        self.ask(1)
        self.event("status", {"state": "working"})
        self.stop(2)
        self.wait()
        self.assertEqual(self.sent[1:], [("farm / Lead is done", "a title")])

    def test_an_ended_route_says_so_and_mutes_nothing(self):
        self.label(route_ended="Route m1 ended: shipped", route_asked="1")
        self.stop(1)
        self.wait()
        self.stop(2)
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead is done", "Route m1 ended: shipped · a title"), ("farm / Lead is done", "a title")])

    def test_a_quiet_session_that_is_blocked_still_alerts(self):
        self.label(route_quiet="1")
        self.event("status", {"state": "blocked", "kind": "permission"})
        self.wait()
        self.assertEqual(self.sent, [("farm / Lead needs you", "Needs permission · a title")])

    def test_a_seen_turn_sends_nothing(self):
        self.label(route_needs="merge 2 PRs", route_asked="1")
        self.stop(1)
        self.label(herdr_seen="1")
        self.wait()
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
