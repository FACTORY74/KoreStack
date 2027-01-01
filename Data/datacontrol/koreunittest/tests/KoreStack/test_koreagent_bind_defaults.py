import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
AGENT_APP = ROOT / "KoreAgent2" / "app"
if str(AGENT_APP) not in sys.path:
    sys.path.insert(0, str(AGENT_APP))

from main import parse_main_args
from KoreStack.main import SERVICE_META, build_child_env


class KoreAgentBindDefaultsTests(unittest.TestCase):
    def test_agent_defaults_to_loopback(self):
        with patch.dict(os.environ, {"KOREAGENT2_HOST": ""}), patch("sys.argv", ["main.py"]):
            self.assertEqual(parse_main_args().agenthost, "127.0.0.1")

    def test_agent_bind_host_can_be_explicitly_overridden(self):
        with patch.dict(os.environ, {"KOREAGENT2_HOST": ""}), patch(
            "sys.argv", ["main.py", "--agenthost", "192.0.2.4"]
        ):
            self.assertEqual(parse_main_args().agenthost, "192.0.2.4")

    def test_stack_passes_configured_network_host_to_agent(self):
        services = {
            slug: {"port": 29600 + index, "enabled": slug == "koreagent2"}
            for index, slug in enumerate(SERVICE_META)
        }
        services.update({
            slug: {"port": 29630 + index, "enabled": False}
            for index, slug in enumerate(
                ("korefeed", "korelibrary", "korereference", "korerag", "korescrape", "koregraph", "koretex")
            )
        })
        services["korestack"] = {"port": 29600, "enabled": True}
        services["korechat"] = {"port": 29602, "enabled": False}
        config = {
            "network": {"host": "192.0.2.4"},
            "services": services,
            "connections": {"korechat": "http://127.0.0.1:29602"},
        }

        child_env = build_child_env(config)

        self.assertEqual(child_env["KOREAGENT2_HOST"], "192.0.2.4")


if __name__ == "__main__":
    unittest.main()
