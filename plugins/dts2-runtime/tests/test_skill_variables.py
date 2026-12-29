"""Claude Code fills in `${CLAUDE_PLUGIN_ROOT}` in a skill, and leaves `$CLAUDE_PLUGIN_ROOT` as it is."""
from __future__ import annotations

import unittest
from pathlib import Path

PLUGIN: Path = Path(__file__).resolve().parent.parent


class SkillVariables(unittest.TestCase):
    def test_every_plugin_root_has_braces(self) -> None:
        bad: list[str] = [str(page.relative_to(PLUGIN)) for folder in ("skills", "agents") for page in sorted((PLUGIN / folder).rglob("*.md"))
                          if "$CLAUDE_PLUGIN_ROOT" in page.read_text(encoding="utf-8")]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
