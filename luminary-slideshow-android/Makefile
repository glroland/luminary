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

.DEFAULT_GOAL := help
.PHONY: help build test lint install run uninstall devices emulator logs clean stop release

help: ## Show this list
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-10s %s\n", $$1, $$2}'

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

emulator: ## Start the first virtual device (Ctrl-C to quit; use a 2nd terminal for `make run`)
	@avd=$$($(EMULATOR) -list-avds | head -1); \
	if [ -z "$$avd" ]; then echo "No virtual device found. Create one in Android Studio (Device Manager)."; exit 1; fi; \
	echo "Starting $$avd"; $(EMULATOR) -avd $$avd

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
