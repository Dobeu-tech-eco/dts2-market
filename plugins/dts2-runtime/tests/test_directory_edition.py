"""The directory listing stays policy-clean relative to the runtime harness."""
from __future__ import annotations

import json
import re
import subprocess
import unittest
from pathlib import Path
from typing import Final

from helpers import PLUGIN_ROOT

REPO: Final[Path] = PLUGIN_ROOT.parent.parent
LISTING: Final[Path] = REPO / "plugins" / "dts2-harness"


class DirectoryEditionTests(unittest.TestCase):
    def test_listing_release_notes_keep_version_order(self) -> None:
        changelog = (LISTING / "CHANGELOG.md").read_text(encoding="utf-8")
        versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]$", changelog, re.MULTILINE)
        runtime = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(versions[0], runtime["version"])
        for kept in ("6.0.1", "6.0.0", "5.2.0"):
            self.assertIn(kept, versions)
        self.assertEqual(len(versions), len(set(versions)))
        self.assertEqual(versions, sorted(versions, key=lambda value: tuple(map(int, value.split("."))), reverse=True))

    def test_listing_has_no_hooks_or_scripts(self) -> None:
        self.assertFalse((LISTING / "hooks").exists())
        self.assertFalse((LISTING / "scripts").exists())
        self.assertTrue((PLUGIN_ROOT / "hooks" / "hooks.json").is_file())
        self.assertTrue((PLUGIN_ROOT / "scripts" / "directory_edition.py").is_file())

    def test_listing_version_equals_the_runtime(self) -> None:
        listing = json.loads((LISTING / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        runtime = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(listing["version"], runtime["version"])
        self.assertEqual(listing["name"], "dts2")
        self.assertNotIn("hooks", listing)

    def test_knowledge_credential_is_only_bound_to_the_remote_mcp_header(self) -> None:
        manifest = json.loads((LISTING / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        option = manifest["userConfig"]["knowledge_token"]
        self.assertIs(option["sensitive"], True)
        self.assertNotIn("default", option)
        server = manifest["mcpServers"]["knowledge"]
        self.assertEqual(server["type"], "http")
        self.assertEqual(server["url"], "${user_config.knowledge_endpoint}")
        self.assertEqual(server["headers"], {"Authorization": "Bearer ${user_config.knowledge_token}"})
        for profile in (LISTING / "profiles" / "agents").glob("*.json"):
            self.assertNotIn("apiKeyEnv", json.loads(profile.read_text(encoding="utf-8")))

    def test_agents_drop_experimental_frontmatter(self) -> None:
        builder = (LISTING / "agents" / "builder.md").read_text(encoding="utf-8")
        for key in ("experimental", "maxTurns", "effort", "color", "omitClaudeMd"):
            self.assertNotRegex(builder.split("---", 2)[1], rf"(?m)^{key}:")
        self.assertIn("name: builder", builder)
        self.assertIn("tools: Read, Write, Edit, Grep, Glob, Bash", builder)
        runtime = (PLUGIN_ROOT / "agents" / "builder.md").read_text(encoding="utf-8")
        self.assertIn("\nexperimental:\n  cacheTtl: 1h\n", runtime)

    def test_rendered_edition_claims_only_what_it_can_do(self) -> None:
        """Built in memory from the source, so it does not depend on the generator having been rerun."""
        code = ("import json, directory_edition as d; t = d.render(); "
                "print(json.dumps({k: v.decode() for k, v in t.items() if k.endswith('.md')}))")
        result = subprocess.run(["python3", "-c", code], cwd=PLUGIN_ROOT / "scripts",
                                capture_output=True, text=True, check=True)
        tree = json.loads(result.stdout)
        self.assertIn("prepared for the Claude plugin directory", tree["README.md"])
        self.assertNotIn("published to the Claude plugin directory", tree["README.md"])
        self.assertNotIn("upgrades the plugin in place", tree["README.md"])
        for rel in ("skills/run/SKILL.md", "skills/setup/SKILL.md"):
            self.assertIn("already installed, use it", tree[rel])
            self.assertNotIn("install and run `the publisher's installer", tree[rel])
        self.assertIn("Do not install outside skills", tree["skills/run/phase-4-ship.md"])


if __name__ == "__main__":
    unittest.main()
