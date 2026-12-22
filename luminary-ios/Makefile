# Local build/test for the iOS app. Needs Xcode; builds for the simulator, so
# no signing or device is involved.
#
#   make build
#   make test DEVICE="iPad Pro 11-inch (M5)"
#   make run                 # build, install and launch in the simulator

WORKSPACE ?= Luminary.xcworkspace
SCHEME    ?= Luminary
DEVICE    ?= iPhone 18 Pro
BUNDLE_ID ?= com.glroland.luminary
# Under target/ like the rest of the repo's build output (gitignored).
DERIVED   ?= $(abspath ../target/ios)

XCODEBUILD = xcodebuild -workspace $(WORKSPACE) -scheme $(SCHEME) \
	-destination 'platform=iOS Simulator,name=$(DEVICE)' -derivedDataPath $(DERIVED)

# Real devices. The device is found by model, so no UDID is needed; override
# the text if yours differs (`make my-phone PHONE_MODEL="iPhone 17 Pro"`).
# Signing uses the team Xcode is signed in with (a paid team over a free
# personal one); override with `make my-ipad TEAM=ABCDE12345`.
PAD_MODEL   ?= iPad mini
PHONE_MODEL ?= iPhone 17 Pro Max
TEAM        ?= $(shell bin/find-team 2>/dev/null)

DEVICE_BUILD = xcodebuild -workspace $(WORKSPACE) -scheme $(SCHEME) -configuration Debug \
	-derivedDataPath $(DERIVED)-device \
	-allowProvisioningUpdates -allowProvisioningDeviceRegistration DEVELOPMENT_TEAM=$(TEAM) build

.PHONY: help build test run clean devices my-ipad my-phone

help:
	@echo "make build | test | run | clean | devices    (DEVICE='$(DEVICE)')"
	@echo "make my-ipad | my-phone                       build, install and launch on a connected device"

build:
	$(XCODEBUILD) build

test:
	$(XCODEBUILD) test

run: build
	xcrun simctl boot '$(DEVICE)' 2>/dev/null || true
	@open -a Simulator 2>/dev/null || open "$$(xcode-select -p)/../Applications/DeviceHub.app"  # Xcode 27 replaced Simulator.app with Device Hub
	xcrun simctl install '$(DEVICE)' $(DERIVED)/Build/Products/Debug-iphonesimulator/Luminary.app
	xcrun simctl launch '$(DEVICE)' $(BUNDLE_ID)

# $(1): the model text to look for
define install-on-device
	@test -n "$(TEAM)" || { bin/find-team; exit 1; }
	@udid=$$(bin/find-device "$(1)") || exit 1; \
	echo "Installing on $$udid"; \
	$(DEVICE_BUILD) -destination "id=$$udid" && \
	xcrun devicectl device install app --device $$udid $(DERIVED)-device/Build/Products/Debug-iphoneos/Luminary.app && \
	xcrun devicectl device process launch --device $$udid $(BUNDLE_ID)
endef

my-ipad:
	$(call install-on-device,$(PAD_MODEL))

my-phone:
	$(call install-on-device,$(PHONE_MODEL))

clean:
	$(XCODEBUILD) clean
	rm -rf $(DERIVED) $(DERIVED)-device

devices:
	@xcrun simctl list devices available | grep -E "iPhone|iPad"
