"""Tests for scripts/knowledge_cloudflare.py against a local fake of the Worker REST API."""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Final, Iterator

from helpers import PLUGIN_ROOT

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
import knowledge_cloudflare as kc  # noqa: E402

TOKEN: Final[str] = "test-bearer-value-123"
OLD: Final[str] = "2026-11-01T00:00:00Z"
NEW: Final[str] = "2026-11-05T00:00:00Z"


class FakeWorker(BaseHTTPRequestHandler):
    entries: dict[str, dict[str, Any]] = {}

    def log_message(self, *args: Any) -> None:
        return

    def _send(self, status: int, body: Any) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method: str) -> None:
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401, {"error": "unauthorized"})
        path = self.path.split("?", 1)[0]
        if path == "/api/meta":
            return self._send(200, {"backend": "cloudflare-d1", "owner": "acme"})
        if path == "/api/entries" and method == "GET":
            return self._send(200, {"entries": list(self.entries.values())})
        key = path.removeprefix("/api/entries/")
        if method == "PUT":
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.entries[key] = body
            return self._send(200, body)
        if key not in self.entries:
            return self._send(404, {"error": "no entry"})
        if method == "DELETE":
            del self.entries[key]
            return self._send(200, {"deleted": key})
        return self._send(200, self.entries[key])

    def do_GET(self) -> None:
        self._handle("GET")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


def entry(key: str, value: str, updated: str, kind: str = "preference") -> dict[str, Any]:
    return {"key": key, "kind": kind, "value": value, "aliases": [], "tags": [], "updated": updated, "by": "laptop"}


def entry_file_text(value: str, updated: str, extra: str = "") -> str:
    return f"---\n{extra}updated: {updated}\n---\n{value}\n"


@contextlib.contextmanager
def serve() -> Iterator[str]:
    FakeWorker.entries = {}
    server = HTTPServer(("127.0.0.1", 0), FakeWorker)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class BackendTest(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.url = stack.enter_context(serve())
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.backend = kc.CloudflareBackend(self.url, TOKEN)

    def test_rejects_missing_or_wrong_token(self) -> None:
        for token in ("", "wrong"):
            with self.assertRaises(kc.BackendError) as ctx:
                kc.CloudflareBackend(self.url, token).list()
            self.assertIn("401", str(ctx.exception))

    def test_put_get_list_delete(self) -> None:
        self.backend.put(entry("agents.standard", "6 agents", NEW))
        self.assertEqual(self.backend.get("agents.standard")["value"], "6 agents")
        self.assertEqual([e["key"] for e in self.backend.list()], ["agents.standard"])
        self.assertIsNone(self.backend.get("missing"))
        self.assertTrue(self.backend.delete("agents.standard"))
        self.assertFalse(self.backend.delete("agents.standard"))
        self.assertEqual(self.backend.list(), [])

    def test_meta_and_describe_hide_token(self) -> None:
        self.assertEqual(self.backend.meta()["owner"], "acme")
        described = self.backend.describe()
        self.assertEqual(described["backend"], "cloudflare")
        self.assertTrue(described["token_set"])
        self.assertNotIn(TOKEN, json.dumps(described))

    def test_sync_pulls_new_remote_entries(self) -> None:
        FakeWorker.entries["style"] = entry("style", "terse", NEW, kind="term")
        self.assertEqual(self.backend.sync(self.tmp), 1)
        parsed = kc.parse_entry((self.tmp / "entries" / "term" / "style.md").read_text())
        self.assertEqual(parsed["value"], "terse")
        self.assertEqual(parsed["updated"], NEW)

    def test_sync_newer_wins_in_both_directions(self) -> None:
        FakeWorker.entries["remote.wins"] = entry("remote.wins", "remote new", NEW)
        FakeWorker.entries["local.wins"] = entry("local.wins", "remote old", OLD)
        FakeWorker.entries["tie"] = entry("tie", "remote tie", NEW)
        kc.write_local(self.tmp, entry("remote.wins", "local old", OLD), None)
        kc.write_local(self.tmp, entry("local.wins", "local new", NEW), None)
        kc.write_local(self.tmp, entry("tie", "local tie", NEW), None)
        kc.write_local(self.tmp, entry("only.local", "fresh", NEW), None)
        self.assertEqual(self.backend.sync(self.tmp), 4)
        local = kc.read_local(self.tmp)
        self.assertEqual(local["remote.wins"][0]["value"], "remote new")
        self.assertEqual(FakeWorker.entries["local.wins"]["value"], "local new")
        self.assertEqual(FakeWorker.entries["only.local"]["value"], "fresh")
        # Equal timestamps, different content: both sides converge on the same winner.
        self.assertEqual(local["tie"][0]["value"], FakeWorker.entries["tie"]["value"])

    def test_sync_tie_converges_on_same_winner_from_either_side(self) -> None:
        a, b = entry("tie", "version a", NEW), entry("tie", "version b", NEW)
        winner = "version a" if kc.newer(a, b) else "version b"
        for remote, mine in ((a, b), (b, a)):
            FakeWorker.entries.clear()
            for path in self.tmp.rglob("*.md"):
                path.unlink()
            FakeWorker.entries["tie"] = dict(remote)
            kc.write_local(self.tmp, dict(mine), None)
            self.assertEqual(self.backend.sync(self.tmp), 1)
            self.assertEqual(kc.read_local(self.tmp)["tie"][0]["value"], winner)
            self.assertEqual(FakeWorker.entries["tie"]["value"], winner)
            self.assertEqual(self.backend.sync(self.tmp), 0)

    def test_newer_identical_entries_never_replace(self) -> None:
        same = entry("same", "x", NEW)
        self.assertFalse(kc.newer(same, dict(same)))

    def test_sync_moves_entry_when_remote_kind_changes(self) -> None:
        kc.write_local(self.tmp, entry("shift", "v", OLD, kind="preference"), None)
        FakeWorker.entries["shift"] = entry("shift", "v", NEW, kind="term")
        self.backend.sync(self.tmp)
        self.assertFalse((self.tmp / "entries" / "preference" / "shift.md").exists())
        self.assertTrue((self.tmp / "entries" / "term" / "shift.md").exists())

    def test_sync_ignores_invalid_remote_keys(self) -> None:
        FakeWorker.entries["bad"] = entry("../escape", "x", NEW)
        self.assertEqual(self.backend.sync(self.tmp), 0)
        self.assertFalse((self.tmp.parent / "escape.md").exists())

    def copies(self) -> list[str]:
        return [p.read_text() for p in sorted(self.tmp.rglob("*.conflict-*.md"))]

    def hand_file(self, text: str, key: str = "style", kind: str = "term") -> Path:
        path = self.tmp / "entries" / kind / f"{key}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_a_hand_written_entry_takes_key_and_kind_from_its_path(self) -> None:
        path = self.hand_file(f"---\nupdated: {NEW}\n---\nmine\n")
        FakeWorker.entries["style"] = entry("style", "older remote", OLD, kind="term")
        self.assertEqual(self.backend.sync(self.tmp), 1)
        self.assertIn("mine", path.read_text())
        self.assertEqual(FakeWorker.entries["style"]["value"], "mine")
        self.assertEqual(FakeWorker.entries["style"]["kind"], "term")

    def test_a_replaced_value_keeps_a_conflict_copy(self) -> None:
        cases = {
            "older": entry_file_text("mine", OLD),
            "no front matter": "mine, typed by hand\n",
            "wrong key": entry_file_text("mine", NEW, "key: other\n"),
            "only the aliases differ": entry_file_text("theirs", OLD, "aliases: a, b\n"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                for old in self.tmp.rglob("*.md"):
                    old.unlink()
                path = self.hand_file(text)
                FakeWorker.entries["style"] = entry("style", "theirs", NEW, kind="term")
                self.backend.sync(self.tmp)
                self.assertIn("theirs", path.read_text())
                self.assertEqual(self.copies(), [text])

    def test_no_conflict_copy_when_only_the_timestamp_differs(self) -> None:
        kc.write_local(self.tmp, entry("style", "same", OLD, kind="term"), None)
        FakeWorker.entries["style"] = entry("style", "same", NEW, kind="term")
        self.backend.sync(self.tmp)
        self.assertEqual(self.copies(), [])

    def test_two_replacements_in_one_second_keep_both_copies(self) -> None:
        kc.write_local(self.tmp, entry("style", "one", OLD, kind="term"), None)
        with unittest.mock.patch.object(kc, "file_stamp", return_value="20260101T000000Z", create=True):
            for value in ("two", "three"):
                kc.write_local(self.tmp, entry("style", value, NEW, kind="term"), None)
        self.assertEqual(sorted(kc.parse_entry(t)["value"] for t in self.copies()), ["one", "two"])
        self.assertEqual(kc.read_local(self.tmp)["style"][0]["value"], "three")

    def test_a_kind_change_keeps_the_differing_old_value(self) -> None:
        kc.write_local(self.tmp, entry("shift", "mine", OLD, kind="preference"), None)
        FakeWorker.entries["shift"] = entry("shift", "theirs", NEW, kind="term")
        self.backend.sync(self.tmp)
        self.assertEqual([kc.parse_entry(t)["value"] for t in self.copies()], ["mine"])
        self.assertFalse((self.tmp / "entries" / "preference" / "shift.md").exists())

    @unittest.skipIf(os.name == "nt", "Windows has no file modes")
    def test_a_private_entry_stays_private(self) -> None:
        """Also in its conflict copy, and when the entry moves to another kind."""
        for kind in ("term", "preference"):
            with self.subTest(kind):
                for old in self.tmp.rglob("*.md"):
                    old.unlink()
                path = self.hand_file(entry_file_text("mine", OLD))
                path.chmod(0o600)
                kc.write_local(self.tmp, entry("style", "theirs", NEW, kind=kind), path)
                files = list(self.tmp.rglob("*.md"))
                self.assertEqual([oct(f.stat().st_mode & 0o777) for f in files], ["0o600", "0o600"])

    @unittest.skipIf(os.name == "nt", "Windows has no file modes")
    def test_a_new_entry_follows_the_umask(self) -> None:
        before = os.umask(0o077)
        try:
            kc.write_local(self.tmp, entry("style", "new", NEW, kind="term"), None)
        finally:
            os.umask(before)
        self.assertEqual([oct(f.stat().st_mode & 0o777) for f in self.tmp.rglob("*.md")], ["0o600"])

    def test_a_failed_write_leaves_the_entry_as_it_was(self) -> None:
        path = self.hand_file(entry_file_text("mine", OLD))
        with unittest.mock.patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            kc.write_local(self.tmp, entry("style", "theirs", NEW, kind="term"), path)
        self.assertEqual(path.read_text(), entry_file_text("mine", OLD))
        self.assertEqual(list(self.tmp.rglob("*.tmp")), [])

    def test_token_never_written_to_store(self) -> None:
        FakeWorker.entries["a"] = entry("a", "alpha", NEW)
        kc.write_local(self.tmp, entry("b", "beta", NEW), None)
        self.backend.sync(self.tmp)
        for path in self.tmp.rglob("*"):
            if path.is_file():
                self.assertNotIn(TOKEN, path.read_text())


class TokenDestinationTest(unittest.TestCase):
    """The bearer token goes to the configured Worker over TLS and to nowhere else."""

    def test_plain_http_is_refused_except_on_this_machine(self) -> None:
        with self.assertRaisesRegex(kc.BackendError, "https"):
            kc.CloudflareBackend("http://worker.example.com", TOKEN).meta()
        with self.assertRaisesRegex(kc.BackendError, "https"):
            kc.CloudflareBackend("ftp://worker.example.com", TOKEN).meta()

    def test_a_redirect_is_not_followed(self) -> None:
        seen: list[str | None] = []

        class Other(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args: object) -> None:
                pass

        other = HTTPServer(("127.0.0.1", 0), Other)

        class Redirect(Other):
            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{other.server_address[1]}/x")
                self.end_headers()

        first = HTTPServer(("127.0.0.1", 0), Redirect)
        for server in (first, other):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        with self.assertRaisesRegex(kc.BackendError, "HTTP 302"):
            kc.CloudflareBackend(f"http://127.0.0.1:{first.server_address[1]}", TOKEN).meta()
        self.assertEqual(seen, [])


class CliTest(unittest.TestCase):
    def test_requires_token_env(self) -> None:
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(kc.main(["--url", "http://127.0.0.1:1", "ping"]), kc.EXIT_BAD_INPUT)

    def test_pull_and_unreachable(self) -> None:
        with serve() as url, tempfile.TemporaryDirectory() as tmp:
            FakeWorker.entries["a"] = entry("a", "alpha", NEW)
            with unittest.mock.patch.dict(os.environ, {kc.ENV_TOKEN: TOKEN}):
                self.assertEqual(kc.main(["--url", url, "pull", tmp]), kc.EXIT_OK)
            self.assertTrue((Path(tmp) / "entries" / "preference" / "a.md").exists())
            self.assertEqual(os.listdir(tmp), ["entries"])
        with unittest.mock.patch.dict(os.environ, {kc.ENV_TOKEN: TOKEN}):
            self.assertEqual(kc.main(["--url", "http://127.0.0.1:1", "ping"]), kc.EXIT_UNREACHABLE)


if __name__ == "__main__":
    unittest.main()
