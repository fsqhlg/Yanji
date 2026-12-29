import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import offline


class OfflineChecks(unittest.TestCase):
    def test_only_loopback_and_no_external_routes(self):
        lo = [(1, "lo")]
        table = "Iface Destination Gateway\n"
        offline.check_routes(lo, table, "local lo\n")
        for interfaces, v4, v6 in [
            (lo + [(2, "eth0")], table, ""),
            (lo, "", ""),
            (lo, table + "eth0 00000000 0200000A\n", ""),
            (lo, table, "external eth0\n"),
        ]:
            with self.subTest(routes=(interfaces, v4, v6)), self.assertRaises(RuntimeError):
                offline.check_routes(interfaces, v4, v6)

    def test_changed_model_file_fails_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "llama.tar.gz"
            path.write_bytes(b"incorrect")
            with self.assertRaises(ValueError):
                offline.verify_file(path, offline.SERVER)

    @unittest.skipUnless(sys.platform == "linux", "Linux namespace launcher")
    def test_resume_uses_isolation_and_has_no_fallback_to_host(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "artifacts").mkdir()
            argv = ["offline", "--out", "original", "pairs", "--split", "holdout"]
            with (
                patch.object(offline, "ROOT", root),
                patch.object(sys, "prefix", "/test-venv"),
                patch.object(sys, "argv", argv),
                patch.object(offline.subprocess, "call", return_value=17) as call,
                self.assertRaises(SystemExit) as err,
            ):
                offline.main()
            self.assertEqual(err.exception.code, 17)
            call.assert_called_once()
            args = call.call_args.args[0]
            self.assertEqual(args[0], "bwrap")
            self.assertIn("--unshare-net", args)
            self.assertIn("--clearenv", args)
            self.assertEqual(args.count("--bind"), 1)
            self.assertEqual(args[args.index("--bind") + 1], str(root / "artifacts/original"))
            self.assertEqual(
                args[-7:],
                [
                    "pairs",
                    "xquad.zh.json",
                    "--split",
                    "holdout",
                    "--output",
                    "artifacts",
                    "--resume",
                ],
            )
