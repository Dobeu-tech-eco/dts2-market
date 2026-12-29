# Contributing

How to report a bug, suggest a change or send a pull request.

## For people

**Wanted:** bug reports with steps to repeat them, fixes with a test, clearer docs and small improvements. Open an issue before a large change, so we can agree on it before you write it.

Report a security problem as described in [SECURITY.md](SECURITY.md), not in an issue.

Set up and test:

```
git clone https://github.com/Dobeu-tech-eco/dts2-market.git && cd dts2-market
pip install -r plugins/dts2-runtime/requirements-dev.txt
(cd plugins/dts2-runtime && python3 -m pytest -q tests/test_text_contracts.py)
ruff check plugins/dts2-runtime
python3 plugins/dts2-runtime/scripts/directory_edition.py --check
```

The third line runs one test file. [AGENTS.md](AGENTS.md) lists every check to run before a commit.

**Version:** a pull request that changes `plugins/dts2-runtime` also needs a higher version and a changelog entry, or CI fails.

**Where to edit:** change `plugins/dts2-runtime`. `plugins/dts2-harness`, `.cursor/`, `.cursor-plugin/` and most of `plugins/dt-cursor` are generated from it, so do not edit them by hand. [AGENTS.md](AGENTS.md) says which script rebuilds what.

**This repository is public.** Leave private repository names, client names, contact details and credentials out of files, commit messages and pull request text.

**No AI attribution:** you may use an AI assistant, but do not add a co-author trailer for it, a "generated with" line or a session link to commits or pull requests.

## For agents

- Read [AGENTS.md](AGENTS.md) before you change anything. Its rules apply to every contribution.
- A bug fix starts with a test that fails without the fix.
- Many tests read the Markdown. Run the tests for a page before you reword it.
