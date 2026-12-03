# Basic maintenance tasks for the Luminary Slideshow Android app.
# Run `make` (or `make help`) to list them.

# Android SDK location: taken from local.properties (written by Android Studio),
# unless ANDROID_HOME is already set.
SDK      ?= $(or $(ANDROID_HOME),$(shell sed -n 's/^sdk.dir=//p' local.properties 2>/dev/null))
ADB      := $(SDK)/platform-tools/adb
EMULATOR := $(SDK)/emulator/emulator
APK      := app/build/outputs/apk/debug/app-debug.apk
APP_ID   := com.glroland.luminary.slideshow
GRADLE   := ./gradlew
# The emulator is a 10.1" tablet held horizontally: 1280x800 (16:10), mdpi. Created on first use.
AVD      ?= Luminary_Tablet_10in

.DEFAULT_GOAL := help
.PHONY: help build test lint install run uninstall devices emulator emulator-delete logs clean stop release

help: ## Show this list
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-16s %s\n", $$1, $$2}'

build: ## Build the debug APK (app/build/outputs/apk/debug/app-debug.apk)
	$(GRADLE) assembleDebug

test: ## Run the unit tests
	$(GRADLE) test

lint: ## Run Android lint checks
	$(GRADLE) lint

install: ## Build and install on the connected tablet/emulator
	$(GRADLE) installDebug

run: install ## Install, then launch the app
	$(ADB) shell monkey -p $(APP_ID) -c android.intent.category.LAUNCHER 1 >/dev/null
	@echo "Launched $(APP_ID)"

stop: ## Force-stop the app on the device
	$(ADB) shell am force-stop $(APP_ID)

uninstall: ## Remove the app (and its saved settings) from the device
	$(ADB) uninstall $(APP_ID)

devices: ## List connected devices/emulators
	$(ADB) devices

emulator: ## Start a 10.1in landscape tablet emulator, creating it first if needed (Ctrl-C to quit; `make run` in a 2nd terminal)
	@scripts/create-tablet-avd.sh "$(SDK)" "$(AVD)"
	@echo "Starting $(AVD)"
	$(EMULATOR) -avd $(AVD)

emulator-delete: ## Delete the tablet emulator and its data (the next `make emulator` creates it fresh)
	@if pgrep -f -- "-avd $(AVD)( |$$)" >/dev/null; then echo "$(AVD) is running: close it first."; exit 1; fi
	@avd_home="$${ANDROID_AVD_HOME:-$$HOME/.android/avd}"; \
	if [ ! -e "$$avd_home/$(AVD).ini" ] && [ ! -d "$$avd_home/$(AVD).avd" ]; then echo "No emulator named $(AVD)."; exit 0; fi; \
	rm -rf "$$avd_home/$(AVD).avd" "$$avd_home/$(AVD).ini"; \
	echo "Deleted $(AVD)"

logs: ## Follow the app's log output (Ctrl-C to quit)
	$(ADB) logcat --pid=$$($(ADB) shell pidof $(APP_ID))

# Release tag is android-<yyyymmdd_hhmmss> (not semantic versions yet).
# Evaluated once per make run, so every line below uses the same value.
STAMP := $(shell date +%Y%m%d_%H%M%S)

release: test build ## Publish a GitHub release android-<timestamp> with the APK (needs gh)
	@command -v gh >/dev/null || { echo "Install the GitHub CLI first: brew install gh && gh auth login"; exit 1; }
	@[ -z "$$(git status --porcelain)" ] || { echo "Uncommitted changes: commit them first."; exit 1; }
	git push origin HEAD
	cp $(APK) build/luminary-slideshow-$(STAMP).apk
	gh release create android-$(STAMP) build/luminary-slideshow-$(STAMP).apk \
		--target $$(git rev-parse HEAD) --title "Luminary Slideshow $(STAMP)" --generate-notes
	@echo "Released android-$(STAMP)"

clean: ## Delete build outputs
	$(GRADLE) clean
