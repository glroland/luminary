# Basic maintenance tasks for the Luminary Slideshow Android app.
# Run `make` (or `make help`) to list them.

# Android SDK location: taken from local.properties (written by Android Studio),
# unless ANDROID_HOME is already set.
SDK      ?= $(or $(ANDROID_HOME),$(shell sed -n 's/^sdk.dir=//p' local.properties 2>/dev/null))
ADB      := $(SDK)/platform-tools/adb
EMULATOR := $(SDK)/emulator/emulator
APK      := app/build/outputs/apk/debug/app-debug.apk
# Signed with the key in LUMINARY_SIGNING_DIR (see app/build.gradle.kts); unsigned builds get another name.
RELEASE_APK := app/build/outputs/apk/release/app-release.apk
APP_ID   := com.glroland.luminary.slideshow
GRADLE   := ./gradlew
# The emulator is a 10.1" tablet held horizontally: 1280x800 (16:10), mdpi. Created on first use.
AVD      ?= Luminary_Tablet_10in

.DEFAULT_GOAL := help
.PHONY: help build test lint install configure run uninstall devices emulator emulator-delete logs clean stop release kiosk unkiosk

help: ## Show this list
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-16s %s\n", $$1, $$2}'

build: ## Build the debug APK (app/build/outputs/apk/debug/app-debug.apk)
	$(GRADLE) assembleDebug

test: ## Run the unit tests
	$(GRADLE) test

lint: ## Run Android lint checks
	$(GRADLE) lint

install: ## Build the release APK and install it on the connected tablet/emulator, then ask for its server URL and token (Enter keeps)
	@$(GRADLE) tasks --all -q | grep -q '^app:installRelease ' || { echo "No signing key, so the release APK can't be installed (see README, Release builds)."; exit 1; }
	$(GRADLE) installRelease
	@scripts/configure-device.sh "$(ADB)" "$(APP_ID)"

configure: ## Ask for the server URL and token and set them on the device (LUMINARY_URL=/LUMINARY_TOKEN= skip the prompts)
	@scripts/configure-device.sh "$(ADB)" "$(APP_ID)"

run: install ## Install, then launch the app
	$(ADB) shell monkey -p $(APP_ID) -c android.intent.category.LAUNCHER 1 >/dev/null
	@echo "Launched $(APP_ID)"

# The HOME role (Android's "Default home app") is set with `cmd role`, which needs Android 10 (API 29)+.
# On older devices, choose the home app on the tablet instead: Settings > Home screen > Change.
define require_role_cmd
	@sdk=$$($(ADB) shell getprop ro.build.version.sdk | tr -d '\r'); \
	if [ -z "$$sdk" ]; then echo "No device connected (see make devices)."; exit 1; fi; \
	if [ "$$sdk" -lt 29 ]; then echo "Android API $$sdk: set the home app on the tablet (Settings > Home screen > Change)."; exit 1; fi
endef

kiosk: install ## Install, make the slideshow the home screen (starts at boot, relaunches after a crash), and show it
	$(require_role_cmd)
	$(ADB) shell cmd role add-role-holder android.app.role.HOME $(APP_ID)
	$(ADB) shell am start -a android.intent.action.MAIN -c android.intent.category.HOME >/dev/null
	@echo "$(APP_ID) is now the home screen. Undo with: make unkiosk"

unkiosk: ## Give the home screen back to the stock launcher (or LAUNCHER=<package>); the app stays installed
	$(require_role_cmd)
	@if [ -n "$(LAUNCHER)" ]; then \
		$(ADB) shell cmd role add-role-holder android.app.role.HOME $(LAUNCHER); \
	else \
		$(ADB) shell cmd role remove-role-holder android.app.role.HOME $(APP_ID); \
	fi
	$(ADB) shell am start -a android.intent.action.MAIN -c android.intent.category.HOME >/dev/null
	@echo "Home screen is now: $$($(ADB) shell cmd role get-role-holders android.app.role.HOME | tr -d '\r')"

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

release: test ## Publish a GitHub release android-<timestamp> with the signed release APK (needs gh)
	@command -v gh >/dev/null || { echo "Install the GitHub CLI first: brew install gh && gh auth login"; exit 1; }
	@[ -z "$$(git status --porcelain)" ] || { echo "Uncommitted changes: commit them first."; exit 1; }
	rm -f $(RELEASE_APK)
	$(GRADLE) assembleRelease
	@[ -f $(RELEASE_APK) ] || { echo "No signed APK: is the signing key in place? (see README, Release builds)"; exit 1; }
	git push origin HEAD
	mkdir -p build
	cp $(RELEASE_APK) build/luminary-slideshow-$(STAMP).apk
	gh release create android-$(STAMP) build/luminary-slideshow-$(STAMP).apk \
		--target $$(git rev-parse HEAD) --title "Luminary Slideshow $(STAMP)" --generate-notes
	@echo "Released android-$(STAMP)"

# Everything a build writes inside this directory; all of it is gitignored or regenerated. APKs not yet
# published by `make release` go too. Settings (local.properties, .device.properties, .idea), the shared
# ~/.gradle cache, the emulator and installed apps are left alone. Plain rm, so it works even when
# Gradle itself can't run.
CLEAN_DIRS := build app/build app/release app/debug .gradle .kotlin .externalNativeBuild app/.externalNativeBuild \
	.cxx app/.cxx captures

clean: ## Purge all build outputs, project build caches and unpublished APKs
	rm -rf $(CLEAN_DIRS)
