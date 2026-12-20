#!/usr/bin/env bash
# Installs a released Luminary Slideshow APK from GitHub on the Android device attached to this
# computer, and sets its server URL and display token. Needs only this file, adb and curl:
#   sudo apt install adb curl
#
# Usage: install-release.sh [version]
#   version   e.g. 20261220_093806 or android-20261220_093806 (default: the newest release)
# With several devices attached, pick one with ANDROID_SERIAL=<serial> (see `adb devices`).
set -euo pipefail

repo=glroland/luminary
app_id=com.glroland.luminary.slideshow

die() {
    echo "$*" >&2
    exit 1
}

case ${1:-} in
    -h | --help)
        echo "Usage: $0 [version]"
        exit 0
        ;;
esac
[ $# -le 1 ] || die "Usage: $0 [version]"

version=${1:-}
version=${version#android-}
[[ -z $version || $version =~ ^[0-9]{8}_[0-9]{6}$ ]] ||
    die "Bad version '$1': expected something like 20261220_093806."

for tool in adb curl; do
    command -v "$tool" >/dev/null || die "$tool isn't installed: sudo apt install adb curl"
done

# --- The device, before anything is asked or downloaded ---

adb start-server >/dev/null 2>&1 </dev/null || die "Couldn't start adb."
devices=$(adb devices </dev/null | tail -n +2 | sed '/^[[:space:]]*$/d')
if [ -n "${ANDROID_SERIAL:-}" ]; then
    devices=$(awk -v s="$ANDROID_SERIAL" '$1 == s' <<<"$devices")
fi

case $devices in
    '') die "No Android device found. Connect it by USB with USB debugging on (Developer options)." ;;
    *$'\n'*) die "Several devices attached; choose one with ANDROID_SERIAL=<serial>:"$'\n'"$devices" ;;
    *unauthorized*) die "The device hasn't authorized this computer: accept the prompt on its screen, then run again." ;;
    *'no permissions'*) die "No USB permission: sudo apt install android-sdk-platform-tools-common, add yourself to the plugdev group (sudo usermod -aG plugdev \$USER), log in again and replug." ;;
    *[[:space:]]device) ;;
    *) die "The device isn't ready: $devices" ;;
esac
export ANDROID_SERIAL=${devices%%[[:space:]]*}
echo "Device: $ANDROID_SERIAL ($(adb shell getprop ro.product.model </dev/null | tr -d '\r'))"

# --- Which release ---

if [ -z "$version" ]; then
    releases=$(curl -fsSL "https://api.github.com/repos/$repo/releases?per_page=100") ||
        die "Couldn't list the releases on GitHub."
    # The tags are timestamps, so the last one in sort order is the newest.
    version=$(grep -oE '"tag_name": *"android-[0-9]{8}_[0-9]{6}"' <<<"$releases" |
        grep -oE '[0-9]{8}_[0-9]{6}' | sort | tail -n 1) || die "No Android release found on GitHub."
fi
apk_name=luminary-slideshow-$version.apk
apk_url=https://github.com/$repo/releases/download/android-$version/$apk_name
curl -fsSLI -o /dev/null "$apk_url" || die "Release android-$version wasn't found (or GitHub is unreachable)."
echo "Release: android-$version"

# --- Server URL and token ---

trim() { sed 's/^[[:space:]]*//; s/[[:space:]]*$//' <<<"$1"; }

# The web UI's "Copy link" (<server>/display#token=<token>) sets both.
split_display_link() {
    case $url in
        */display'#token='* | */display/'#token='*)
            token=${url##*'#token='}
            url=${url%'#token='*}
            url=${url%/}
            url=${url%/display}
            ;;
    esac
}

echo "Press Enter at a prompt to keep what the device already has."
while :; do
    token=
    read -rp "Server URL (or display link): " url || die "No input."
    url=$(trim "$url")
    split_display_link
    if [ -z "$token" ]; then
        read -rsp "Display token (hidden): " token || die "No input."
        echo
    fi
    token=$(tr -d '[:space:]' <<<"$token")

    if [[ -n $url && ! $url =~ ^https?://[^[:space:]\']+$ ]]; then
        echo "The URL must start with http:// or https:// and contain no spaces or quotes." >&2
    elif [[ -n $token && ! $token =~ ^[A-Za-z0-9_-]{16,128}$ ]]; then
        echo "The token must be 16-128 letters, digits, _ or -." >&2
    else
        break
    fi
done

# --- Download and install ---

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
echo "Downloading $apk_name"
curl -fL --progress-bar -o "$tmp/$apk_name" "$apk_url" || die "Download failed."

echo "Installing"
if ! result=$(adb install -r "$tmp/$apk_name" 2>&1 </dev/null); then
    echo "$result" >&2
    case $result in
        *INSTALL_FAILED_UPDATE_INCOMPATIBLE*)
            die "The installed app was signed with another key (a debug build?). Remove it, which erases its settings: adb uninstall $app_id" ;;
        *INSTALL_FAILED_VERSION_DOWNGRADE*)
            die "A newer version is installed. To go back, remove it first, which erases its settings: adb uninstall $app_id" ;;
    esac
    die "Install failed."
fi

# --- Settings, then start the app ---

status=0
if [ -n "$url$token" ]; then
    extras="-a $app_id.action.SET_CONNECTION"
    [ -z "$url" ] || extras+=" --es url '$url'"
    [ -z "$token" ] || extras+=" --es token '$token'"
    # Through stdin, so the token isn't in this computer's process list.
    reply=$(printf '%s\n' "am broadcast --include-stopped-packages -n '$app_id/.ProvisioningReceiver' $extras" |
        adb shell 2>&1) || true
    if [[ $reply != *"result=1,"* ]]; then
        reason=$(sed -n 's/.*data="\(.*\)".*/\1/p' <<<"$reply")
        echo "The app didn't accept the settings: ${reason:-no answer}. Set them in the app instead." >&2
        status=1
    fi
fi

adb shell am force-stop "$app_id" </dev/null
adb shell monkey -p "$app_id" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 </dev/null ||
    echo "Installed, but couldn't start the app: open it on the device." >&2
echo "Installed android-$version."
exit "$status"
