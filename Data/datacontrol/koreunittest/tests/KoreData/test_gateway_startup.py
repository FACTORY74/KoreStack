"""Regression coverage for KoreData gateway stale-port recovery diagnostics."""
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
GATEWAY_DIR = ROOT / "KoreData" / "KoreDataGateway"
sys.path.insert(0, str(GATEWAY_DIR))

_SPEC = importlib.util.spec_from_file_location(
    "koredata_gateway_startup",
    GATEWAY_DIR / "main.py",
)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("Could not load KoreData gateway startup module")
gateway_startup = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gateway_startup)


class GatewayStartup(unittest.TestCase):
    def test_listener_inspection_failure_is_logged(self):
        with patch.object(
            gateway_startup.subprocess,
            "check_output",
            side_effect=FileNotFoundError("netstat unavailable"),
        ):
            with self.assertLogs("koredatagateway.service", level="WARNING") as logs:
                self.assertEqual(gateway_startup._listening_pids_on_port(29603), [])

        self.assertIn("Could not inspect listeners on port 29603", logs.output[0])

    def test_listener_termination_failure_is_logged(self):
        if os.name == "nt":
            patch_target, target_name = gateway_startup.subprocess, "run"
        else:
            patch_target, target_name = gateway_startup.os, "kill"

        with patch.object(patch_target, target_name, side_effect=OSError("termination unavailable")):
            with self.assertLogs("koredatagateway.service", level="WARNING") as logs:
                gateway_startup._terminate_pid(987654321, "KoreDataGateway")

        self.assertIn("Could not clear KoreDataGateway listener PID 987654321", logs.output[0])


if __name__ == "__main__":
    unittest.main()
