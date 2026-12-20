"""Offline tests. Each run uses a private hub and a simulated clock."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import agent_hub as h


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        self.clock = 1900000000
        for change in (patch.object(h, "HUB_DIR", directory),
                       patch.object(h, "DB_FILE", directory/"test.db"),
                       patch.object(h, "_now", lambda: self.clock),
                       patch.object(h, "_game_running", lambda target: False),
                       patch.object(h, "_project", lambda project: {"repo": str(directory)}),
                       patch.object(h, "load_projects", lambda: {}),
                       patch.dict(os.environ, {"AGENT_HUB_ACCOUNT_TAG": "", "AGENT_HUB_IGNORE": "0"})):
            change.start()
            self.addCleanup(change.stop)
        for name, client, tag in [("a","ChatGPT","one"), ("b","Codex","two"),
                                  ("c","Codex","ONE"), ("d","Cursor","two"), ("e","ChatGPT","")]:
            h.sign_in(name, client=client, account_tag=tag)
        self.path = dict(kind="path", project="demo", target="plugins/foo.dll")
        self.game = dict(kind="resource", target="game")
        self.old = h.claim("a", "path", "plugins/**", project="demo")["claim_id"]

    def test_competing_requests(self):
        from concurrent.futures import ThreadPoolExecutor
        h.sign_in("f", client="Codex", account_tag="three")
        self.clock += 400
        with ThreadPoolExecutor(2) as pool:
            grants = list(pool.map(lambda name: h.claim(name, **self.path)["granted"], ("b", "f")))
        self.assertEqual(sum(grants), 1)

    def test_matching_account_queued(self):
        self.assertIn("Same account", h.claim("c", wait=True, **self.path)["held_by"][0]["handoff"])
        self.clock += 500
        self.assertTrue(h.status()["waiting"])
        self.assertFalse(h.claim("b", **self.path)["granted"])

    def test_switch(self):
        self.clock += 299
        self.assertFalse(h.claim("b", **self.path)["granted"])
        self.clock += 1
        self.assertTrue(h.claim("b", **self.path)["granted"])
        self.assertFalse(h.claim("a", **self.path)["granted"])
        self.assertTrue(any("Reclaim before" in m["message"] for m in h.inbox("a")["messages"]))

    def test_same_account_and_foreign(self):
        h.sign_in("remote", client="Codex", person="guest", account_tag="two")
        self.clock += 400
        for name in ("c", "d", "remote"):
            self.assertFalse(h.claim(name, switch_claim_id=self.old, **self.path)["granted"])
        with self.assertRaises(h.HubError):
            h.sign_in("a", client="Codex", account_tag="two")

    def test_unknown(self):
        self.clock += 400
        self.assertFalse(h.claim("e", **self.path)["granted"])
        self.assertFalse(h.claim("e", switch_claim_id=self.old+1, **self.path)["granted"])
        self.assertTrue(h.claim("e", switch_claim_id=self.old, **self.path)["granted"])

    def test_shared(self):
        h.share("a", self.old, "c")
        self.clock += 400
        self.assertFalse(h.claim("b", **self.path)["granted"])

    def test_queue_heartbeat(self):
        h.claim("b", wait=True, **self.path)
        self.clock += 270
        h.claim("a", **self.path)
        self.clock += 90
        self.assertTrue(h.status()["waiting"])
        self.clock += 211
        self.assertFalse(h.status()["waiting"])
        self.assertTrue(h.claim("b", **self.path)["granted"])

    def test_runner(self):
        self.assertEqual(h.gate("game", "a", pid=os.getpid())[0], 0)
        self.clock += 400
        with patch.object(h, "_pid_alive", return_value=True):
            self.assertFalse(h.claim("b", **self.game)["granted"])
            self.assertFalse(h.claim("b", **self.path)["granted"])
        with patch.object(h, "_pid_alive", return_value=False):
            self.assertEqual(h.gate("game", "b")[0], 0)

    def test_game(self):
        h.claim("a", **self.game)
        self.clock += 400
        with patch.object(h, "_game_running", return_value=True):
            self.assertFalse(h.claim("b", **self.game)["granted"])
        self.assertTrue(h.claim("b", **self.game)["granted"])

    def test_other_resources(self):
        h.claim("a", "resource", "editor")
        h.claim("a", "formid", "a.esm", formid_from="800")
        self.clock += 400
        self.assertFalse(h.claim("b", "resource", "editor")["granted"])
        self.assertFalse(h.claim("b", "formid", "a.esm", formid_from="800")["granted"])


if __name__ == "__main__":
    unittest.main()
