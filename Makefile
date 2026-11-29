.DEFAULT_GOAL := release

PYTHON ?= python3
REF ?= HEAD
PROFILE ?= scheduled-rev13
OUTPUT ?= release
ARDUINO_CLI ?= arduino-cli

.PHONY: release verify check

check:
	$(PYTHON) -m unittest discover -s Firmware/tests
	$(PYTHON) -m unittest discover -s tools/tests
	$(PYTHON) -m unittest discover -s flash_wittypi4_from_standaloneraspberrypi/tests
	$(PYTHON) tools/build_firmware.py --arduino-cli "$(ARDUINO_CLI)"

# Current firmware is rebuilt; the historical profile preserves its original HEX.
release:
	$(PYTHON) tools/release.py create --ref "$(REF)" --profile "$(PROFILE)" \
		--output "$(OUTPUT)" $(if $(filter atomic-rev9 scheduled-rev10 scheduled-rev11 scheduled-rev12 scheduled-rev13,$(PROFILE)),--rebuild) \
		--arduino-cli "$(ARDUINO_CLI)"

verify:
	$(if $(strip $(RELEASE)),,$(error Usage: make verify RELEASE=release/<bundle>))
	$(PYTHON) tools/release.py verify "$(RELEASE)"
