"""Notification targets: webhook formats (Discord, Slack, Gotify) and email over SMTP."""
import contextlib
import io
import json
import os
from pathlib import Path
import smtplib
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import support  # noqa: F401  (import paths)

import alerts
from alerts import AlertConfigError, Notifier, describe_targets, parse_alerts

EVENT = {"status": "firing", "severity": "problem", "text": "Disk on my_nas is 97% full @everyone", "key": "k", "at": "now", "hub": "hub"}
SECRET = "s3cret-pass-word"


def posted_for(target, event=EVENT):
    posted = []
    with patch("alerts._post", side_effect=lambda url, body, headers: posted.append((url, json.loads(body), headers))):
        alerts.send(target, event)
    return posted[0]


class FakeSMTP:
    """Records what smtplib would have done."""
    made = []
    fail_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context, self.calls = host, port, timeout, context, []
        FakeSMTP.made.append(self)

    def starttls(self, context=None):
        self.calls.append(("starttls", context is not None))

    def login(self, user, password):
        if FakeSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted for " + user.encode())
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.calls.append(("send", message))

    def quit(self):
        self.calls.append(("quit",))

    def close(self):
        pass


class WebhookFormatTests(unittest.TestCase):
    def test_the_default_body_is_unchanged(self):
        config = parse_alerts({"notify": [{"type": "webhook", "url": "https://hooks.example/x"}]})
        self.assertEqual(config.targets[0], {"type": "webhook", "url": "https://hooks.example/x"})
        _, body, headers = posted_for(config.targets[0])
        self.assertEqual(body, {"title": "LabMon alert on hub", **EVENT})
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_discord_gets_content_without_markdown_or_pings(self):
        target = parse_alerts({"notify": [{"type": "webhook", "format": "discord", "url": "https://discord.com/api/webhooks/1/abc"}]}).targets[0]
        _, body, _ = posted_for(target)
        self.assertEqual(set(body), {"content", "allowed_mentions"})
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertEqual(body["content"], "**LabMon alert on hub**\nDisk on my\\_nas is 97% full @everyone")
        long = posted_for(target, {**EVENT, "text": "x" * 5000})[1]["content"]
        self.assertEqual(len(long), 2000)

    def test_slack_gets_text_with_its_characters_escaped(self):
        target = parse_alerts({"notify": [{"type": "webhook", "format": "slack", "url": "https://hooks.slack.com/services/T/B/C"}]}).targets[0]
        _, body, _ = posted_for(target, {**EVENT, "status": "resolved", "text": "<web> & co is down"})
        self.assertEqual(body, {"text": "*LabMon resolved on hub*\nResolved: &lt;web&gt; &amp; co is down"})

    def test_gotify_gets_title_message_and_priority(self):
        target = parse_alerts({"notify": [{"type": "webhook", "format": "gotify", "url": "https://gotify.lan/message?token=AbC123"}]}).targets[0]
        url, body, _ = posted_for(target)
        self.assertEqual(url, "https://gotify.lan/message?token=AbC123")
        self.assertEqual(body, {"title": "LabMon alert on hub", "message": EVENT["text"], "priority": 8})
        self.assertEqual(posted_for(target, {**EVENT, "severity": "warn"})[1]["priority"], 5)

    def test_apprise_gets_title_body_and_type(self):
        target = parse_alerts({"notify": [{"type": "webhook", "format": "apprise", "url": "http://apprise.lan:8000/notify/labmon"}]}).targets[0]
        self.assertEqual(posted_for(target)[1], {"title": "LabMon alert on hub", "body": EVENT["text"], "type": "failure"})
        self.assertEqual(posted_for(target, {**EVENT, "status": "resolved"})[1]["type"], "success")

    def test_a_digest_goes_out_in_the_format_too(self):
        target = {"type": "webhook", "url": "https://discord.com/api/webhooks/1/abc", "format": "discord"}
        events = [{**EVENT, "key": f"k{n}", "text": f"node{n} is not reporting"} for n in range(5)]
        body = posted_for(target, alerts.digest(events))[1]
        self.assertTrue(body["content"].startswith("**LabMon: 5 alerts on hub**\n5 alerts (5 firing)\nnode0 is not reporting"))

    def test_formats_are_validated_and_shown_without_secrets(self):
        for bad, message in (({"format": "teams"}, "format must be json, discord, slack, gotify or apprise"),
                             ({"format": "gotify"}, "gotify must be https://<your Gotify>/message?token=<app token>"),
                             ({"extra": 1}, "webhook takes url and optional format")):
            with self.subTest(bad=bad), self.assertRaisesRegex(AlertConfigError, message.replace("?", r"\?")):
                parse_alerts({"notify": [{"type": "webhook", "url": "https://hooks.example/x", **bad}]})
        config = parse_alerts({"notify": [{"type": "webhook", "format": "gotify", "url": "https://gotify.lan/message?token=SECRETTOKEN"},
                                          {"type": "webhook", "url": "https://hooks.example/x"}]})
        self.assertEqual(describe_targets(config), [{"type": "webhook", "to": "gotify.lan", "format": "gotify"},
                                                    {"type": "webhook", "to": "hooks.example"}])


class EmailTargetTests(unittest.TestCase):
    def setUp(self):
        FakeSMTP.made, FakeSMTP.fail_login = [], False
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.password_file = Path(self.temp.name) / "smtp-password"
        self.password_file.write_text(SECRET + "\n")

    def target(self, **extra):
        value = {"type": "email", "host": "smtp.example.com", "username": "me@example.com",
                 "password_file": str(self.password_file), "to": "me@example.com", **extra}
        return parse_alerts({"notify": [value]}).targets[0]

    def test_defaults_starttls_on_587_and_the_username_as_sender(self):
        target = self.target()
        self.assertEqual((target["security"], target["port"], target["from"], target["to"]),
                         ("starttls", 587, "me@example.com", ("me@example.com",)))
        self.assertEqual(self.target(security="ssl")["port"], 465)
        self.assertEqual(parse_alerts({"notify": [{"type": "email", "host": "127.0.0.1", "security": "none", "from": "labmon@hub.lan",
                                                   "to": ["a@example.com", "b@example.com"]}]}).targets[0]["port"], 25)

    def test_starttls_login_and_message(self):
        with patch("alerts.smtplib.SMTP", FakeSMTP):
            alerts.send(self.target(), EVENT)
        client = FakeSMTP.made[0]
        self.assertEqual((client.host, client.port, client.timeout), ("smtp.example.com", 587, alerts.SEND_TIMEOUT_SECONDS))
        self.assertEqual([c[0] for c in client.calls], ["starttls", "login", "send", "quit"])
        self.assertEqual(client.calls[0], ("starttls", True))
        self.assertEqual(client.calls[1], ("login", "me@example.com", SECRET))  # the file's newline is dropped
        message = client.calls[2][1]
        self.assertEqual(message["Subject"], "LabMon alert on hub: Disk on my_nas is 97% full @everyone")
        self.assertEqual((message["From"], message["To"]), ("me@example.com", "me@example.com"))
        self.assertIn("Disk on my_nas is 97% full", message.get_content())

    def test_ssl_uses_tls_from_the_start_and_the_environment_password(self):
        with patch("alerts.smtplib.SMTP_SSL", FakeSMTP), patch.dict(os.environ, {"LABMON_SMTP_PASSWORD": SECRET}):
            alerts.send(parse_alerts({"notify": [{"type": "email", "host": "smtp.example.com", "security": "ssl", "username": "me",
                                                  "password_env": "LABMON_SMTP_PASSWORD", "from": "me@example.com",
                                                  "to": "you@example.com"}]}).targets[0], EVENT)
        client = FakeSMTP.made[0]
        self.assertTrue(client.context is not None)
        self.assertEqual([c[0] for c in client.calls], ["login", "send", "quit"])
        self.assertEqual(client.calls[0], ("login", "me", SECRET))

    def test_a_digest_subject_is_its_title(self):
        events = [{**EVENT, "key": f"k{n}", "text": f"node{n} is not reporting"} for n in range(4)]
        with patch("alerts.smtplib.SMTP", FakeSMTP):
            alerts.send(self.target(), alerts.digest(events))
        self.assertEqual(FakeSMTP.made[0].calls[2][1]["Subject"], "LabMon: 4 alerts on hub")

    def test_test_results_say_what_is_wrong_without_the_secret(self):
        env_target = parse_alerts({"notify": [{"type": "email", "host": "smtp.example.com", "username": "me@example.com",
                                               "password_env": "LABMON_TEST_UNSET_VARIABLE", "to": "me@example.com"}]}).targets[0]
        FakeSMTP.fail_login = True
        with patch("alerts.smtplib.SMTP", FakeSMTP), patch.dict(os.environ):
            os.environ.pop("LABMON_TEST_UNSET_VARIABLE", None)
            results = Notifier([self.target(), env_target]).test("hub")
        self.assertEqual(results[0], {"type": "email", "to": "smtp.example.com", "ok": False, "error": "SmtpRejected: SMTP 535"})
        self.assertEqual(results[1]["error"], "PasswordNotFound: environment variable LABMON_TEST_UNSET_VARIABLE is not set")
        self.assertNotIn(SECRET, json.dumps(results))
        self.assertNotIn("Username and Password", json.dumps(results))

    def test_a_wrong_password_is_not_tried_again(self):
        FakeSMTP.fail_login = True
        notifier = Notifier([self.target()])
        with patch("alerts.smtplib.SMTP", FakeSMTP), contextlib.redirect_stderr(io.StringIO()) as log:
            notifier.deliver([EVENT], now=0)
        self.assertEqual(notifier.last_delivery["error"], "email: SMTP 535")
        self.assertEqual(notifier.retrying[0], {})
        self.assertNotIn(SECRET, log.getvalue())
        self.assertNotIn("me@example.com", log.getvalue())

    def test_a_missing_password_file_is_reported(self):
        self.password_file.unlink()
        with patch("alerts.smtplib.SMTP", FakeSMTP), self.assertRaisesRegex(alerts.PasswordNotFound, "password_file cannot be read"):
            alerts.send(self.target(), EVENT)
        self.assertEqual(FakeSMTP.made, [])  # nothing was opened without the password

    def test_config_errors_are_clear(self):
        base = {"type": "email", "host": "smtp.example.com", "to": "me@example.com", "from": "me@example.com"}
        cases = [
            ({"host": "smtp example"}, "host must be the SMTP server's host name"),
            ({"security": "tls"}, "security must be starttls, ssl or none"),
            ({"port": 0}, "port must be an integer from 1 to 65535"),
            ({"password": "x"}, "a password needs a username"),
            ({"username": "me"}, "give one of password, password_file or password_env"),
            ({"username": "me", "password": "x", "password_env": "X"}, "give one of password, password_file or password_env"),
            ({"username": "me", "password": "x", "security": "none"}, "a login needs security starttls or ssl"),
            ({"username": "me", "password_file": "smtp-password"}, "password_file must be an absolute path"),
            ({"username": "me", "password_env": "NOT-A-NAME"}, "password_env must be the name of an environment variable"),
            ({"username": "me", "password": ""}, "password must be a non-empty string"),
            ({"from": None}, "from must be an email address"),
            ({"to": []}, "to must be an email address or a list"),
            ({"to": "not an address"}, "to must be an email address or a list"),
            ({"to": ["a@example.com"] * 11}, "to must be an email address or a list"),
            ({"cc": "x@example.com"}, "email takes host, port, security"),
        ]
        for extra, message in cases:
            value = {key: item for key, item in {**base, **extra}.items() if item is not None}
            with self.subTest(extra=extra), self.assertRaisesRegex(AlertConfigError, message):
                parse_alerts({"notify": [value]})
        with self.assertRaisesRegex(AlertConfigError, "type must be ntfy, webhook, telegram or email"):
            parse_alerts({"notify": [{"type": "pushover"}]})

    def test_description_shows_the_server_only(self):
        config = parse_alerts({"notify": [{"type": "email", "host": "smtp.example.com", "username": "me@example.com",
                                           "password": SECRET, "to": "boss@example.com"}]})
        shown = json.dumps(describe_targets(config))
        self.assertEqual(json.loads(shown), [{"type": "email", "to": "smtp.example.com"}])
        self.assertNotIn(SECRET, shown)


class TinySMTPServer(threading.Thread):
    """Just enough SMTP for one message without TLS (a relay on the hub). It does not offer STARTTLS or AUTH.

    It answers 550 to RCPT TO for the addresses in ``refuse``.
    """

    def __init__(self, refuse=()):
        super().__init__(daemon=True)
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port, self.lines, self.refuse = self.listener.getsockname()[1], [], {address.lower() for address in refuse}
        self.start()

    def run(self):
        connection, _ = self.listener.accept()
        with connection, connection.makefile("rb") as reader:
            connection.sendall(b"220 tiny ESMTP\r\n")
            data = False
            for raw in reader:
                line = raw.decode().rstrip("\r\n")
                self.lines.append(line)
                if data:
                    if line == ".":
                        data = False
                        connection.sendall(b"250 queued\r\n")
                    continue
                verb = line[:4].upper()
                if verb == "DATA":
                    data = True
                    connection.sendall(b"354 go on\r\n")
                elif verb == "QUIT":
                    connection.sendall(b"221 bye\r\n")
                    break
                elif verb == "RCPT" and line.lower().split("<", 1)[-1].rstrip(">") in self.refuse:
                    connection.sendall(f"550 5.1.1 <{line.split('<', 1)[-1]} unknown user\r\n".encode())
                else:
                    connection.sendall(b"250 ok\r\n")
        self.listener.close()


class EmailRoundTripTests(unittest.TestCase):
    def relay(self, server, **extra):
        return parse_alerts({"notify": [{"type": "email", "host": "127.0.0.1", "port": server.port, "security": "none",
                                         "from": "labmon@hub", "to": ["a@example.com", "root@localhost"], **extra}]}).targets[0]

    def test_a_real_smtp_conversation(self):
        server = TinySMTPServer()
        target = parse_alerts({"notify": [{"type": "email", "host": "127.0.0.1", "port": server.port, "security": "none",
                                           "from": "labmon@hub.lan", "to": ["a@example.com", "b@example.com"]}]}).targets[0]
        results = Notifier([target]).test("hub")
        server.join(5)
        self.assertEqual(results, [{"type": "email", "to": "127.0.0.1", "ok": True}])
        lines = [line.lower() for line in server.lines]
        self.assertIn("mail from:<labmon@hub.lan>", lines)
        self.assertIn("rcpt to:<a@example.com>", lines)
        self.assertIn("rcpt to:<b@example.com>", lines)
        self.assertIn("Subject: LabMon alert on hub: Test alert from LabMon. Notifications work.", server.lines)
        self.assertNotIn("starttls", lines)

    def test_single_label_domains_are_addresses(self):
        server = TinySMTPServer()
        self.assertEqual(Notifier([self.relay(server)]).test("hub"), [{"type": "email", "to": "127.0.0.1", "ok": True}])
        server.join(5)
        self.assertIn("mail from:<labmon@hub>", [line.lower() for line in server.lines])
        self.assertIn("rcpt to:<root@localhost>", [line.lower() for line in server.lines])

    def test_every_address_refused_is_not_tried_again_and_not_named(self):
        server = TinySMTPServer(refuse=["a@example.com", "root@localhost"])
        notifier = Notifier([self.relay(server)])
        with contextlib.redirect_stderr(io.StringIO()) as log:
            notifier.deliver([EVENT], now=0)
        server.join(5)
        self.assertEqual(notifier.last_delivery["error"], "email: SMTP 550")
        self.assertEqual(notifier.retrying[0], {})
        self.assertNotIn("data", [line.lower() for line in server.lines])
        server = TinySMTPServer(refuse=["a@example.com", "root@localhost"])
        results = Notifier([self.relay(server)]).test("hub")
        server.join(5)
        self.assertEqual(results, [{"type": "email", "to": "127.0.0.1", "ok": False, "error": "SmtpRejected: SMTP 550"}])
        for text in (log.getvalue(), json.dumps(results)):
            self.assertNotIn("example.com", text)
            self.assertNotIn("localhost", text)

    def test_some_addresses_refused_is_reported_by_count(self):
        server = TinySMTPServer(refuse=["root@localhost"])
        notifier = Notifier([self.relay(server)])
        with contextlib.redirect_stderr(io.StringIO()) as log:
            notifier.deliver([EVENT], now=0)
        server.join(5)
        self.assertIn("data", [line.lower() for line in server.lines])  # a@example.com got it
        self.assertEqual(notifier.last_delivery["error"], "email: SMTP 550 for 1 of 2 recipients")
        self.assertEqual(notifier.retrying[0], {})  # not again: a@example.com would get it twice
        self.assertNotIn("localhost", log.getvalue())
        server = TinySMTPServer(refuse=["root@localhost"])
        results = Notifier([self.relay(server)]).test("hub")
        server.join(5)
        self.assertEqual(results[0]["error"], "SmtpPartlyRefused: SMTP 550 for 1 of 2 recipients")

    def test_a_temporary_refusal_among_others_is_tried_again(self):
        self.assertEqual(alerts._smtp_code({"a@x": (550, b"no"), "b@x": (451, b"later")}), 451)
        self.assertEqual(alerts._smtp_code({}), 550)

    def test_a_server_without_starttls_gets_no_login_and_no_mail(self):
        server = TinySMTPServer()
        target = parse_alerts({"notify": [{"type": "email", "host": "127.0.0.1", "port": server.port, "security": "starttls",
                                           "username": "me@example.com", "password": SECRET, "to": "me@example.com"}]}).targets[0]
        results = Notifier([target]).test("hub")
        server.join(5)
        self.assertFalse(results[0]["ok"])
        self.assertNotIn(SECRET, json.dumps(results))
        verbs = [line[:4].upper() for line in server.lines]
        self.assertIn("EHLO", verbs)
        for verb in ("AUTH", "MAIL", "RCPT", "DATA"):
            self.assertNotIn(verb, verbs)
        self.assertFalse(any(SECRET in line for line in server.lines))


if __name__ == "__main__":
    unittest.main()
