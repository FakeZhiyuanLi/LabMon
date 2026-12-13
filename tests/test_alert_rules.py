"""Alert rules and silencing: sleeping nodes, clearing margins, mutes, storm activity and per-target routing."""
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from support import TAILNET, node, registry

import alerts
from alerts import (AlertConfigError, AlertEngine, AlertStore, Notifier, conditions, describe_targets, mark_asleep,
                    parse_alerts)
from node_registry import RegistryError, validate_registry
import labmon_ops as ops
import serve
import test_remote_access as remote
from tracker_backend import APIError, ClusterCollector, TrackerApp, TrackerStore, build_node_config

NOW = 1793245063.0
RULES = dict(alerts.DEFAULT_RULES)


def local(hour, minute=0):
    """A timestamp at this hour of the hub's local day."""
    return time.mktime((2026, 12, 12, hour, minute, 0, 0, 0, -1))


def online(ident="alpha", **metrics):
    return {"id": ident, "name": ident, "status": "online", "metrics": metrics, "services": []}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = [NOW]
        self.store = TrackerStore(self.temp.name, lambda: self.clock[0], node_ids={"alpha", "beta", "laptop"})
        self.alerts = AlertStore(self.store)

    def activity(self):
        return [a["text"] for a in self.store.activity() if a["kind"] == "alert"]


class SleepingNodeTests(StoreCase):
    def test_registry_accepts_true_false_or_minutes(self):
        for good in (True, False, 1, 720, alerts.OFFLINE_ALERT_MAX_MINUTES):
            validate_registry(registry(node("laptop", 1, offline_alert=good)))
        for bad in ("no", 0, 10081, 1.5, None):
            with self.subTest(bad=bad), self.assertRaises(RegistryError):
                validate_registry(registry(node("laptop", 1, offline_alert=bad)))

    def test_the_snapshot_carries_the_setting_only_when_it_differs(self):
        config = build_node_config(registry(node("laptop", 1, offline_alert=False), node("alpha", 2)), TAILNET, 61208)
        collector = ClusterCollector(self.store, lambda url: {}, lambda: NOW, 15, node_config=config)
        snapshot = {n["id"]: n for n in collector.snapshot()}
        self.assertIs(snapshot["laptop"]["offlineAlert"], False)
        self.assertNotIn("offlineAlert", snapshot["alpha"])

    def test_offline_alert_false_or_minutes_changes_only_that_node(self):
        down = lambda ident, **extra: {"id": ident, "name": ident, "status": "offline", "metrics": {}, **extra}
        found = conditions(RULES, [down("alpha"), down("laptop", offlineAlert=False), down("beta", offlineAlert=720)], {}, [], NOW)
        self.assertEqual(set(found), {"node:alpha:down", "node:beta:down"})
        self.assertEqual((found["node:alpha:down"]["hold"], found["node:beta:down"]["hold"]), (300, 720 * 60))
        self.assertEqual(found["node:alpha:down"]["resolved"], "alpha is reporting again")
        # A changed host key is never a nap.
        changed = conditions(RULES, [down("laptop", offlineAlert=False, error="host_key_changed")], {}, [], NOW)
        self.assertEqual(set(changed), {"node:laptop:hostkey"})
        # reader_missing (fix/w2-install) keeps its hint and uses the node's own wait.
        missing = conditions(RULES, [down("nas", offlineAlert=720, error="reader_missing")], {}, [], NOW)["node:nas:down"]
        self.assertEqual((missing["hold"], missing["text"]), (720 * 60, "nas is not reporting: its reader is missing (rebooted?) - run ssh-add again"))
        # The global rule off is off for every node.
        self.assertEqual(conditions({**RULES, "node_offline_minutes": None}, [down("beta", offlineAlert=720)], {}, [], NOW), {})

    def test_asleep_until_its_alert_fires(self):
        nodes = [{"id": "laptop", "status": "offline", "error": "timeout", "offlineAlert": 60},
                 {"id": "alpha", "status": "offline", "error": "timeout"},
                 {"id": "beta", "status": "offline", "error": "password_refused", "offlineAlert": False},
                 # The hub reached it, but its reader is gone (fix/w2-install): awake, and shown as a problem.
                 {"id": "nas", "status": "offline", "error": "reader_missing", "offlineAlert": False}]
        mark_asleep(nodes, [])
        self.assertEqual([n.get("asleep") for n in nodes], [True, None, None, None])
        again = [{"id": "laptop", "status": "offline", "error": "timeout", "offlineAlert": 60}]
        mark_asleep(again, [{"key": "node:laptop:down"}])
        self.assertNotIn("asleep", again[0])


class RoutingOnEveryTargetTypeTests(unittest.TestCase):
    """Integration seam: the alerts group's routing keys work on the notify group's new target types."""

    def test_email_and_formatted_webhooks_take_the_routing_keys(self):
        import alerts
        self.assertEqual(alerts.ROUTING, tuple(k for k in alerts.COMMON_TARGET_KEYS if k != "type"))
        config = alerts.parse_alerts({"notify": [
            {"type": "email", "host": "smtp.example.com", "from": "hub@example.com", "to": "me@example.com",
             "min_severity": "problem", "kinds": ["node"], "quiet_hours": {"from": "22:00", "to": "07:00"}, "agent_detail": False},
            {"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/1/x", "min_severity": "warn"}]})
        email, discord = config.targets
        self.assertEqual((email["min_severity"], email["kinds"], email["quiet_hours"], email["agent_detail"]), ("problem", ("node",), (1320, 420), False))
        self.assertEqual((discord["format"], discord["min_severity"]), ("discord", "warn"))
        shown = alerts.describe_targets(config)
        self.assertEqual(shown[0], {"type": "email", "to": "smtp.example.com", "min_severity": "problem", "kinds": ["node"],
                                    "agent_detail": False, "quiet_hours": "22:00-07:00"})
        self.assertEqual(shown[1], {"type": "webhook", "to": "discord.com", "format": "discord", "min_severity": "warn"})
        with self.assertRaises(AlertConfigError):
            alerts.parse_alerts({"notify": [{"type": "email", "host": "smtp.example.com", "from": "hub@example.com",
                                             "to": "me@example.com", "min_severity": "loud"}]})


class HysteresisTests(StoreCase):
    def test_a_threshold_alert_clears_only_below_its_margin(self):
        key = "node:alpha:disk"
        self.assertIn(key, conditions(RULES, [online(diskPercent=90)], {}, [], NOW))
        self.assertNotIn(key, conditions(RULES, [online(diskPercent=89)], {}, [], NOW))  # new: the plain limit
        self.assertIn(key, conditions(RULES, [online(diskPercent=89)], {}, [], NOW, active={key}))
        self.assertNotIn(key, conditions(RULES, [online(diskPercent=87.9)], {}, [], NOW, active={key}))
        hot = conditions(RULES, [online(temperatureC=88)], {}, [], NOW, active={"node:alpha:hot"})
        self.assertEqual(hot["node:alpha:hot"]["resolved"], "CPU of alpha is back below 90 °C")
        memory = conditions({**RULES, "memory_percent": 90}, [online(memoryPercent=88)], {}, [], NOW, active={"node:alpha:memory"})
        self.assertIn("node:alpha:memory", memory)

    def test_one_reading_over_the_limit_never_fires_below_it(self):
        # Only a fired alert gets the margin: while it waits, every reading must be at or over the limit.
        engine = AlertEngine(parse_alerts({"rules": {"memory_percent": 90}}), self.store, notifier=Notifier([]))
        events = []
        for step, memory in enumerate([90.5] + [88] * 10):
            events += engine.step([online(memoryPercent=memory)], {}, [], now=NOW + step * 30)
        self.assertEqual(events, [])
        self.assertEqual(self.alerts.listing()["pending"], [])
        disk = []
        for step, used in enumerate([90, 89, 89, 89, 89, 89, 89]):
            disk += engine.step([online(diskPercent=used)], {}, [], now=NOW + 1000 + step * 70)
        self.assertEqual(disk, [])
        self.assertEqual(self.alerts.active_keys(), frozenset())

    def test_resolve_texts_leave_the_alerts_table_as_earlier_releases_wrote_it(self):
        engine = AlertEngine(parse_alerts(None), self.store, notifier=Notifier([]))
        engine.step([online(diskPercent=95)], {}, [], now=NOW)
        engine.step([online(diskPercent=95)], {}, [], now=NOW + 200)
        with self.store.connection(True) as db:
            self.assertEqual(len(db.execute("PRAGMA table_info(alerts)").fetchall()), 7)
            db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?,?,NULL,NULL,NULL)", ("node:beta:memory", "warn", "x", NOW))
        events = engine.step([online(diskPercent=50)], {}, [], now=NOW + 300)
        self.assertEqual([e["text"] for e in events], ["Disk on alpha is back below 90%"])
        with self.store.connection() as db:
            # Kept beside the resolved row (which keeps what was wrong) until the row itself is deleted.
            self.assertEqual(db.execute("SELECT key FROM alert_resolve_texts").fetchall(), [("node:alpha:disk",)])

    def test_other_alerts_say_what_changed_when_they_clear(self):
        failed = {**online(), "services": [{"name": "web", "state": "failed"}]}
        found = conditions(RULES, [failed], {}, [], NOW)
        self.assertEqual(found["node:alpha:service:web"]["resolved"], "web on alpha is no longer failing")
        throttled = conditions(RULES, [online(throttleEvents=3)], {}, [], NOW)
        self.assertEqual(throttled["node:alpha:throttle"]["resolved"], "alpha is no longer throttled")

    def test_hovering_at_the_limit_fires_once_and_resolves_in_words(self):
        engine = AlertEngine(parse_alerts(None), self.store, notifier=Notifier([]))
        events = []
        for step, disk in enumerate([91, 91, 91, 89.5, 90.2, 89, 91, 89.8, 85]):
            events += engine.step([online(diskPercent=disk)], {}, [], now=NOW + step * 70)
        self.assertEqual([(e["status"], e["text"]) for e in events],
                         [("firing", "Disk on alpha is 91% full"), ("resolved", "Disk on alpha is back below 90%")])
        # The alert list keeps what was wrong, with the resolve text beside it.
        resolved = self.alerts.listing()["resolved"][0]
        self.assertEqual((resolved["text"], resolved["resolvedText"]), ("Disk on alpha is 90% full", "Disk on alpha is back below 90%"))
        self.assertIn("Resolved: Disk on alpha is back below 90%", self.activity())


class MuteTests(StoreCase):
    def fire(self, key="node:alpha:service:web", at=NOW):
        return {key: {"severity": "problem", "text": "web on alpha failed", "hold": 0}}

    def test_mutes_are_checked(self):
        for bad in ({}, {"node": "ghost", "hours": 1}, {"node": "alpha", "hours": 0}, {"node": "alpha", "hours": 721},
                    {"node": "alpha", "hours": True}, {"match": "has space", "hours": 1}, {"node": "alpha", "hours": 1, "note": "a\nb"}):
            with self.subTest(bad=bad), self.assertRaises(AlertConfigError):
                self.alerts.add_mute(bad.get("node"), bad.get("match"), bad.get("hours"), bad.get("note"), known_nodes={"alpha"})

    def test_a_muted_alert_fires_quietly_and_is_sent_when_the_mute_ends(self):
        mute = self.alerts.add_mute(node="alpha", hours=1, note="patching", author="alice")
        self.assertEqual(self.alerts.listing()["mutes"][0]["id"], mute["id"])
        events = self.alerts.evaluate(self.fire(), NOW, muted=self.alerts.muted(NOW))
        self.assertEqual([e.get("muted") for e in events], [True])
        self.assertTrue(self.alerts.listing()["firing"][0]["muted"])
        self.assertEqual(self.alerts.evaluate(self.fire(), NOW + 60, muted=self.alerts.muted(NOW + 60)), [])
        later = NOW + 3601
        events = self.alerts.evaluate(self.fire(), later, muted=self.alerts.muted(later))
        self.assertEqual([(e["status"], e.get("muted")) for e in events], [("firing", None)])  # still failing: told now
        self.assertEqual(self.alerts.mutes(later), [])
        self.assertIn("Muted alerts on alpha for 1 hour: patching (by alice)", self.activity())
        self.assertIn("Alert: web on alpha failed (muted)", self.activity())

    def test_an_alert_that_cleared_during_its_mute_is_never_sent(self):
        self.alerts.add_mute(match="node:*:service:*", hours=2)
        self.alerts.evaluate(self.fire(), NOW, muted=self.alerts.muted(NOW))
        events = self.alerts.evaluate({}, NOW + 7300, muted=self.alerts.muted(NOW + 7300))
        self.assertEqual([(e["status"], e.get("muted")) for e in events], [("resolved", True)])

    def test_a_mute_covers_only_its_node_and_pattern(self):
        mute = {"node": "alpha", "match": "node:alpha:disk*"}
        self.assertTrue(alerts.mute_matches(mute, "node:alpha:disk:/mnt/tank"))
        self.assertFalse(alerts.mute_matches(mute, "node:alpha:service:web"))
        self.assertFalse(alerts.mute_matches({"node": "alpha"}, "node:alphabet:down"))
        self.assertTrue(alerts.mute_matches({"match": "check:*"}, "check:https://alpha/"))

    def test_the_engine_sends_nothing_for_muted_alerts_and_unmute_works(self):
        sent = []
        notifier = Notifier([{"type": "webhook", "url": "https://hooks.example/x"}], sender=lambda t, e: sent.append(e))
        notifier.notify = sent.append
        engine = AlertEngine(parse_alerts(None), self.store, notifier=notifier)
        mute = self.alerts.add_mute(node="alpha", hours=1)
        down = [{"id": "alpha", "name": "alpha", "status": "offline", "metrics": {}}]
        engine.step(down, {}, [], now=NOW)
        engine.step(down, {}, [], now=NOW + 301)
        self.assertEqual(sent, [])
        self.assertTrue(self.alerts.remove_mute(mute["id"], author="alice"))
        self.assertFalse(self.alerts.remove_mute(mute["id"]))
        engine.step(down, {}, [], now=NOW + 320)
        self.assertEqual([e["text"] for e in sent], ["alpha is not reporting"])
        self.assertIn("Unmuted alerts on alpha (by alice)", self.activity())

    def test_cli_mute_list_and_unmute(self):
        ctx = type("Ctx", (), {"store": self.store, "author": "cli", "node_ids": ["alpha"]})()
        mute = ops.alerts_mute(ctx, "alpha", None, 4, "")["mute"]
        self.assertEqual([m["id"] for m in ops.alerts_mutes(ctx)["mutes"]], [mute["id"]])
        self.assertEqual(ops.run(ops.alerts_mute, ctx, "ghost", None, 4, "")[1]["error"], "invalid_request")
        self.assertEqual(ops.alerts_unmute(ctx, mute["id"]), {"removed": mute["id"]})
        self.assertFalse(ops.run(ops.alerts_unmute, ctx, mute["id"])[0])

    def test_silence_is_another_name_for_mute(self):
        import labmon
        for words, key in ((["silence", "--node", "alpha", "--hours", "2"], "alerts mute"),
                           (["silences"], "alerts mutes"), (["unsilence", "abc"], "alerts unmute")):
            args = labmon.build_parser().parse_args(["alerts", *words])
            self.assertEqual(labmon.ALIASES.get(f"alerts {args.action}"), key)
            self.assertIn(key, labmon.COMMANDS)


class StormActivityTests(StoreCase):
    def test_many_alerts_at_once_are_one_activity_line(self):
        storm = {f"node:n{i}:down": {"severity": "problem", "text": f"n{i} is not reporting", "hold": 0} for i in range(8)}
        self.assertEqual(len(self.alerts.evaluate(storm, NOW)), 8)
        lines = self.activity()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("8 alerts at once (8 fired): Alert: n0 is not reporting;"), lines[0])
        self.assertTrue(lines[0].endswith("and 3 more (see the alert list)"))
        self.alerts.evaluate({"node:n0:down": storm["node:n0:down"]}, NOW + 10)  # 7 resolve together
        self.assertTrue(self.activity()[0].startswith("7 alerts at once (7 resolved)"))
        self.alerts.evaluate({}, NOW + 20)  # one alone keeps its own line
        self.assertEqual(self.activity()[0], "Resolved: n0 is not reporting")


class RoutingTests(unittest.TestCase):
    URL = "https://hooks.example/x"

    def test_routing_fields_are_checked_and_shown_without_secrets(self):
        config = parse_alerts({"quiet_hours": {"from": "22:00", "to": "07:00"}, "notify": [
            {"type": "ntfy", "url": "https://ntfy.sh/secret", "min_severity": "problem", "kinds": ["node", "check"]},
            {"type": "webhook", "url": self.URL, "quiet_hours": None, "agent_detail": False},
            {"type": "webhook", "url": self.URL + "2", "min_severity": "info", "agent_detail": True}]})
        first, second, third = config.targets
        self.assertEqual((first["min_severity"], first["kinds"], first["quiet_hours"]), ("problem", ("node", "check"), (1320, 420)))
        self.assertNotIn("quiet_hours", second)
        self.assertEqual(set(third), {"type", "url", "quiet_hours"})  # defaults are not stored
        shown = describe_targets(config)
        self.assertEqual(shown[0], {"type": "ntfy", "to": "ntfy.sh", "min_severity": "problem", "kinds": ["node", "check"], "quiet_hours": "22:00-07:00"})
        self.assertNotIn("secret", json.dumps(shown))
        for bad in ({"quiet_hours": {"from": "22:00"}}, {"quiet_hours": {"from": "25:00", "to": "07:00"}},
                    {"quiet_hours": {"from": "07:00", "to": "07:00"}},
                    {"notify": [{"type": "webhook", "url": self.URL, "min_severity": "loud"}]},
                    {"notify": [{"type": "webhook", "url": self.URL, "kinds": ["email"]}]},
                    {"notify": [{"type": "webhook", "url": self.URL, "kinds": []}]},
                    {"notify": [{"type": "webhook", "url": self.URL, "agent_detail": "no"}]},
                    {"notify": [{"type": "webhook", "url": self.URL, "extra": 1}]}):
            with self.subTest(bad=bad), self.assertRaises(AlertConfigError):
                parse_alerts(bad)
        self.assertEqual(parse_alerts({"notify": [{"type": "webhook", "url": self.URL}]}).targets, ({"type": "webhook", "url": self.URL},))

    def event(self, key, severity="problem", status="firing", **extra):
        return {"status": status, "severity": severity, "text": f"{key} text", "key": key, "at": "now", **extra}

    def test_each_target_gets_the_alerts_it_asked_for(self):
        sent = []
        notifier = Notifier([{"type": "webhook", "url": self.URL, "min_severity": "problem"},
                             {"type": "webhook", "url": self.URL + "2", "kinds": ("agent",), "agent_detail": False}],
                            sender=lambda t, e: sent.append((t["url"][-1], e)), batch_seconds=0)
        notifier.deliver([self.event("node:a:down"), self.event("tls:x", "warn"),
                          self.event("agent:s:waiting", "warn", text="Codex is waiting for you: rm -rf?", brief="Codex is waiting for you")], now=NOW)
        self.assertEqual([(to, e["key"]) for to, e in sent], [("x", "node:a:down"), ("2", "agent:s:waiting")])
        self.assertEqual(sent[1][1]["text"], "Codex is waiting for you")
        self.assertNotIn("brief", sent[1][1])

    def test_quiet_hours_hold_messages_until_they_end(self):
        sent = []
        notifier = Notifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 420)}],
                            sender=lambda t, e: sent.append(e), batch_seconds=0)
        night = local(23, 30)
        notifier.deliver([self.event("node:a:down"), self.event("node:b:down")], now=night)
        notifier.deliver([self.event("node:b:down", status="resolved")], now=night + 600)  # fired and cleared at night
        self.assertEqual(sent, [])
        self.assertAlmostEqual(notifier.next_retry(night + 600), local(7, 0) + 86400, delta=1)
        self.assertTrue(alerts.in_quiet_hours((1320, 420), local(6, 59)))
        self.assertFalse(alerts.in_quiet_hours((1320, 420), local(7, 0)))
        notifier.deliver([], now=local(7, 0) + 86400)
        self.assertEqual([e["key"] for e in sent], ["node:a:down"])
        self.assertFalse(alerts.in_quiet_hours((60, 120), local(3, 0)))

    def test_held_messages_go_out_when_the_hub_wakes_after_the_quiet_hours(self):
        # The hub slept through 07:00, or a slow send made the thread late: the held messages go now, not tomorrow.
        sent = []
        notifier = Notifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 420)},
                             {"type": "webhook", "url": self.URL + "2"}],
                            sender=lambda t, e: sent.append(e), batch_seconds=0)
        notifier.deliver([self.event("node:a:down")], now=local(23, 30))
        self.assertEqual(len(sent), 1)  # the target without quiet hours
        late = local(7, 3) + 86400
        self.assertEqual(notifier.next_retry(late), late)
        notifier.deliver([], now=late)
        self.assertEqual([e["key"] for e in sent], ["node:a:down", "node:a:down"])
        self.assertIsNone(notifier.next_retry(late))

    def test_a_repeat_during_quiet_hours_still_cancels_with_its_resolve(self):
        # repeat_hours: the "(still)" repeat replaces the held first message, but the target was never told it fired,
        # so a resolve during the quiet hours drops both, as documented.
        sent = []
        notifier = Notifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 420)}],
                            sender=lambda t, e: sent.append(e), batch_seconds=0)
        notifier.deliver([self.event("node:a:down")], now=local(23, 0))
        notifier.deliver([self.event("node:a:down", text="node:a:down text (still)")], now=local(23, 59))
        notifier.deliver([self.event("node:a:down", status="resolved")], now=local(23, 59) + 3 * 3600)
        notifier.deliver([], now=local(7, 0) + 86400)
        self.assertEqual(sent, [])
        # Without a resolve, the morning message is the first news: no "(still)".
        notifier.deliver([self.event("node:b:down")], now=local(23, 0) + 86400)
        notifier.deliver([self.event("node:b:down", text="node:b:down text (still)")], now=local(23, 59) + 86400)
        notifier.deliver([], now=local(7, 0) + 2 * 86400)
        self.assertEqual([e["text"] for e in sent], ["node:b:down text"])

    def test_a_repeat_of_a_failed_first_message_is_sent_as_the_first(self):
        # The same in the retry queue: the target never got the firing message, so a later resolve says so.
        sent, fail = [], [True]

        def sender(target, event):
            if fail[0]:
                raise OSError("down")
            sent.append(event)
        notifier = Notifier([{"type": "webhook", "url": self.URL}], sender=sender, batch_seconds=0)
        notifier.deliver([self.event("node:a:down")], now=NOW)
        notifier.deliver([self.event("node:a:down", text="node:a:down text (still)")], now=NOW + 5)
        fail[0] = False
        notifier.deliver([self.event("node:a:down", status="resolved")], now=NOW + 10)
        self.assertEqual([e["text"] for e in sent], ["node:a:down text" + alerts.NOT_SENT])


class QueuedNotifier(Notifier):
    """A Notifier without its thread: events wait in pending until the test delivers them."""

    def notify(self, event):
        with self.ready:
            self._queue(event)

    def flush(self, now):
        self.deliver(self.take(wait=False), now=now)


class WithdrawTests(StoreCase):
    URL = "https://hooks.example/x"

    def engine(self, sender, quiet=None):
        target = {"type": "webhook", "url": self.URL, **({"quiet_hours": quiet} if quiet else {})}
        notifier = QueuedNotifier([target], sender=sender, batch_seconds=0)
        return AlertEngine(parse_alerts(None), self.store, notifier=notifier), notifier

    def fire_held_message(self, sent, start):
        """Disk on alpha fires at 23:xx during quiet hours 22:00-07:00, so its message is held."""
        engine, notifier = self.engine(lambda t, e: sent.append(e["text"]), quiet=(1320, 420))
        for offset in (0, 200):
            self.clock[0] = start + offset
            engine.step([online(diskPercent=95)], {}, [], now=start + offset)
            notifier.flush(start + offset)
        self.assertEqual(sent, [])
        return engine, notifier

    def test_an_alert_that_resolves_while_muted_drops_its_held_message(self):
        sent, start = [], local(23, 0)
        engine, notifier = self.fire_held_message(sent, start)
        self.clock[0] = start + 1800
        self.alerts.add_mute(node="alpha", hours=1)  # until 00:30
        self.clock[0] = start + 3600  # 00:00, still muted: the resolve is not sent
        resolved = engine.step([online(diskPercent=50)], {}, [], now=start + 3600)
        self.assertEqual([(e["status"], e.get("muted")) for e in resolved], [("resolved", True)])
        notifier.flush(start + 3600)
        self.clock[0] = local(7, 1) + 86400  # the mute is over by now: the held firing must not go out on its own
        notifier.flush(self.clock[0])
        self.assertEqual(sent, [])

    def test_a_held_firing_is_not_sent_while_its_alert_is_muted(self):
        sent, start = [], local(23, 0)
        engine, notifier = self.fire_held_message(sent, start)
        self.clock[0] = start + 1800
        self.alerts.add_mute(node="alpha", hours=9)  # until 08:30
        self.clock[0] = local(7, 1) + 86400
        notifier.flush(self.clock[0])
        self.assertEqual(sent, [])
        # The target was never told: it still holds when the mute ends, so it is sent then, and its resolve after.
        self.clock[0] = local(8, 31) + 86400
        engine.step([online(diskPercent=95)], {}, [], now=self.clock[0])
        notifier.flush(self.clock[0])
        self.assertEqual(len(sent), 1)
        self.assertNotIn(alerts.NOT_SENT, sent[0])
        self.clock[0] += 600
        engine.step([online(diskPercent=50)], {}, [], now=self.clock[0])
        notifier.flush(self.clock[0])
        self.assertEqual(len(sent), 2)
        self.assertNotIn(alerts.NOT_SENT, sent[1])

    def test_a_held_firing_dropped_while_muted_sends_nothing_if_it_cleared_when_the_mute_ends(self):
        sent, start = [], local(23, 0)
        engine, notifier = self.fire_held_message(sent, start)
        self.clock[0] = start + 1800
        self.alerts.add_mute(node="alpha", hours=9)  # until 08:30
        self.clock[0] = local(7, 1) + 86400
        notifier.flush(self.clock[0])
        self.clock[0] = local(8, 31) + 86400
        engine.step([online(diskPercent=50)], {}, [], now=self.clock[0])
        notifier.flush(self.clock[0])
        self.assertEqual(sent, [])

    def test_a_retried_firing_dropped_while_muted_is_sent_when_the_mute_ends(self):
        sent, fail = [], [True]

        def sender(target, event):
            if fail[0]:
                raise OSError("down")
            sent.append(event["text"])
        engine, notifier = self.engine(sender)
        for offset in (0, 200):
            self.clock[0] = NOW + offset
            engine.step([online(diskPercent=95)], {}, [], now=NOW + offset)
            notifier.flush(NOW + offset)
        self.alerts.add_mute(node="alpha", hours=1)
        fail[0] = False
        self.clock[0] = NOW + 400
        notifier.flush(NOW + 400)  # the retry falls due while muted: dropped
        self.assertEqual((sent, notifier.retrying[0]), ([], {}))
        self.clock[0] = NOW + 200 + 3601
        engine.step([online(diskPercent=95)], {}, [], now=self.clock[0])
        notifier.flush(self.clock[0])
        self.assertEqual(len(sent), 1)
        self.assertNotIn(alerts.NOT_SENT, sent[0])

    def test_an_alert_that_resolves_while_muted_drops_its_retry(self):
        sent, fail = [], [True]

        def sender(target, event):
            if fail[0]:
                raise OSError("down")
            sent.append(event["text"])
        engine, notifier = self.engine(sender)
        for offset in (0, 200):
            self.clock[0] = NOW + offset
            engine.step([online(diskPercent=95)], {}, [], now=NOW + offset)
            notifier.flush(NOW + offset)
        self.assertEqual(len(notifier.retrying[0]), 1)
        self.alerts.add_mute(node="alpha", hours=1)
        self.clock[0] = NOW + 220
        engine.step([online(diskPercent=50)], {}, [], now=NOW + 220)
        fail[0] = False
        self.clock[0] = NOW + 400
        notifier.flush(NOW + 400)
        self.assertEqual(sent, [])
        self.assertEqual(notifier.retrying[0], {})

    def test_an_answered_agent_drops_its_held_waiting_message(self):
        sent = []
        notifier = QueuedNotifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 420)}],
                                  sender=lambda t, e: sent.append(e["text"]), batch_seconds=0)
        waiting = {"agent:s1:waiting": {"severity": "warn", "text": "Claude Code is waiting for you: Allow rm -rf build?", "hold": 0}}
        for event in self.alerts.evaluate(waiting, local(23, 4), withdraw=notifier.withdraw):
            notifier.notify(event)
        notifier.flush(local(23, 4))
        self.assertEqual(self.alerts.evaluate({}, local(23, 6), withdraw=notifier.withdraw), [])  # answered
        notifier.flush(local(23, 6))
        notifier.flush(local(7, 1) + 86400)
        self.assertEqual(sent, [])
        # A new wait after that is sent as usual.
        for event in self.alerts.evaluate(waiting, local(7, 2) + 86400, withdraw=notifier.withdraw):
            notifier.notify(event)
        notifier.flush(local(7, 2) + 86400)
        self.assertEqual(sent, ["Claude Code is waiting for you: Allow rm -rf build?"])

    def test_a_retry_that_falls_due_in_quiet_hours_is_held(self):
        sent, fail = [], [True]

        def sender(target, event):
            if fail[0]:
                raise OSError("down")
            sent.append(event["text"])
        notifier = Notifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 0)}], sender=sender, batch_seconds=0)
        notifier.deliver([{"status": "firing", "severity": "problem", "text": "disk full", "key": "k", "at": "now"}], now=local(21, 59))
        fail[0] = False
        notifier.deliver([], now=local(22, 2))
        self.assertEqual(sent, [])
        self.assertAlmostEqual(notifier.next_retry(local(22, 2)), local(0, 0) + 86400, delta=1)
        notifier.deliver([], now=local(0, 0) + 86400)
        self.assertEqual(sent, ["disk full"])

    def test_a_retry_held_in_quiet_hours_does_not_replace_a_newer_held_resolve(self):
        # The firing message fails a minute before 22:00; the resolve arrives at 22:00 and is held; the retry falls
        # due at 22:00:10. The retry is older than the held resolve, so it goes under it: the target was never told,
        # and nothing is sent in the morning.
        sent, fail = [], [True]

        def sender(target, event):
            if fail[0]:
                raise OSError("down")
            sent.append(event["text"])
        notifier = Notifier([{"type": "webhook", "url": self.URL, "quiet_hours": (1320, 420)}], sender=sender, batch_seconds=0)
        down = {"status": "firing", "severity": "problem", "text": "alpha is not reporting", "key": "node:alpha:down", "at": "t"}
        notifier.deliver([down], now=local(21, 59) + 40)
        self.assertEqual(len(notifier.retrying[0]), 1)
        fail[0] = False
        notifier.deliver([{**down, "status": "resolved", "text": "alpha is reporting again"}], now=local(22, 0))
        notifier.deliver([], now=local(22, 0) + 15)
        self.assertEqual(notifier.retrying[0], {})
        notifier.deliver([], now=local(7, 1) + 86400)
        self.assertEqual(sent, [])
        self.assertIsNone(notifier.next_retry(local(7, 1) + 86400))
        # A held firing message for the alert is still replaced by its newer resolve; one never sent says so.
        fail[0] = True
        notifier.deliver([{**down, "key": "node:beta:down", "text": "beta is not reporting"}], now=local(21, 59) + 40 + 2 * 86400)
        fail[0] = False
        notifier.deliver([{**down, "key": "node:beta:down", "text": "beta is not reporting (still)"}], now=local(22, 0) + 2 * 86400)
        notifier.deliver([], now=local(22, 0) + 15 + 2 * 86400)
        notifier.deliver([], now=local(7, 1) + 3 * 86400)
        self.assertEqual(sent, ["beta is not reporting"])

    def test_the_notifier_rechecks_the_clock_while_it_waits(self):
        # A wait does not count time the hub was suspended: long waits are cut into slices.
        notifier = Notifier([{"type": "webhook", "url": self.URL}], sender=lambda t, e: None, batch_seconds=0)
        notifier.retrying[0]["k"] = ({"status": "firing", "severity": "problem", "text": "x", "key": "k", "at": "now"}, 1, time.time() + 8 * 3600)
        waits = []

        def wait(timeout=None):
            waits.append(timeout)
            notifier.pending["n"] = {"status": "firing", "severity": "problem", "text": "n", "key": "n", "at": "now"}
        notifier.ready.wait = wait
        notifier.take()
        self.assertEqual(len(waits), 1)
        self.assertLessEqual(waits[0], alerts.MAX_WAIT_SECONDS)


class MuteApiTests(unittest.TestCase):
    start = remote.RemoteAccessTests.start
    request = remote.RemoteAccessTests.request

    def test_writers_mute_readers_cannot_and_an_open_hub_takes_mutes_only_from_itself(self):
        self.start({remote.ALICE: "write", remote.BOB: "read"})
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        status, made, _ = self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 2, "note": "upgrade"}, origin)
        self.assertEqual((status, made["mute"]["node"], made["mute"]["author"]), (201, "alpha", remote.ALICE))
        self.assertEqual(self.request("POST", "/api/alerts/mutes", {"node": "ghost", "hours": 2}, origin)[0], 400)
        self.assertEqual(self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 2, "x": 1}, origin)[0], 400)
        self.assertEqual(self.request("GET", "/api/overview")[1]["alerts"]["mutes"][0]["note"], "upgrade")
        self.caller = remote.Identity(remote.BOB)
        self.assertEqual(self.request("DELETE", f"/api/alerts/mutes/{made['mute']['id']}", None, origin)[0], 403)
        self.caller = remote.Identity(remote.ALICE)
        self.assertEqual(self.request("DELETE", f"/api/alerts/mutes/{made['mute']['id']}", None, origin)[0], 200)
        self.assertEqual(self.request("DELETE", f"/api/alerts/mutes/{made['mute']['id']}", None, origin)[0], 404)

    def test_an_open_hub_mutes_only_from_the_hub_machine(self):
        self.start({})
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        with patch.object(serve.OverviewHandler, "_from_hub_machine", return_value=False):
            status, refused, _ = self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, origin)
            self.assertEqual(status, 403)
            self.assertIn("alert mutes", refused["error"]["message"])
        self.assertEqual(self.request("POST", "/api/alerts/mutes", {"node": "alpha", "hours": 1}, origin)[0], 201)


if __name__ == "__main__":
    unittest.main()
