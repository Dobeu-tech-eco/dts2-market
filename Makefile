PLUGIN_DIR := plugins/dts2-runtime
VERSION := $(shell python3 -c "import json; print(json.load(open('$(PLUGIN_DIR)/.claude-plugin/plugin.json'))['version'])")
DIST := dist

.PHONY: package test check-version doctor

package:
	mkdir -p $(DIST)
	rm -f $(DIST)/dts2-harness-$(VERSION).zip $(DIST)/dts2-marketplace-$(VERSION).zip
	git archive --format=zip -o $(DIST)/dts2-harness-$(VERSION).zip HEAD:$(PLUGIN_DIR)
	git archive --format=zip -o $(DIST)/dts2-marketplace-$(VERSION).zip HEAD

# pytest runs every test, on all cores. The unittest fallback needs no install but leaves out the plain pytest classes.
test:
	cd $(PLUGIN_DIR) && if python3 -c "import pytest, xdist" 2>/dev/null; then python3 -m pytest -n auto -q tests; else python3 -m unittest discover -s tests; fi

check-version:
	python3 $(PLUGIN_DIR)/scripts/bump-version.py $(VERSION) --check

doctor:
	python3 $(PLUGIN_DIR)/scripts/doctor.py
