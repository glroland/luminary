#!/bin/sh
# Asks for the slideshow's server URL and display token and sets them on the connected device, after
# `make install` (and so `make run`/`make kiosk`), or on its own as `make configure`.
#
# Each prompt offers a default, so Enter keeps it: the device's current value, or for the URL on a
# device that has none, the URL last entered here (kept in .device.properties, gitignored). The token is
# never stored on this computer; the device shows only its last 4 characters.
#
# Usage: configure-device.sh <adb> <application-id>
# Non-interactive: LUMINARY_URL=... and/or LUMINARY_TOKEN=... (as make variables or environment) are applied without
# prompting; without a terminal and without them, the device is left as it is.
set -eu

adb=$1
app_id=$2
receiver=$app_id/.ProvisioningReceiver
action_get=$app_id.action.GET_CONNECTION
action_set=$app_id.action.SET_CONNECTION
remembered=$(dirname "$0")/../.device.properties

# Runs a broadcast on the device (fed through stdin so the token isn't in this computer's process list)
# and prints "<result code> <data>".
broadcast() {
    out=$(printf '%s\n' "am broadcast --include-stopped-packages -n '$receiver' $1" | "$adb" shell 2>&1) || true
    code=$(printf '%s\n' "$out" | sed -n 's/.*Broadcast completed: result=\(-\{0,1\}[0-9]*\).*/\1/p' | tail -1)
    data=$(printf '%s\n' "$out" | sed -n 's/.*Broadcast completed: result=[-0-9]*, data="\(.*\)".*/\1/p' | tail -1)
    printf '%s %s\n' "${code:-0}" "$data"
}

if ! "$adb" get-state >/dev/null 2>&1; then
    echo "No device connected (see make devices)." >&2
    exit 1
fi

reply=$(broadcast "-a $action_get")
if [ "${reply%% *}" != 1 ]; then
    echo "The app on the device didn't answer (is this version installed?): skipping URL/token setup." >&2
    exit 0
fi
set -- ${reply#* } - -
device_hint=$1
device_url=$2
[ "$device_hint" = - ] && device_hint=
[ "$device_url" = - ] && device_url=

last_url=$(sed -n 's/^url=//p' "$remembered" 2>/dev/null || true)
default_url=${device_url:-$last_url}

# A display link (the web UI's "Copy link", <server url>/display#token=<token>) pasted as the URL sets
# both: splits $url, and fills $token unless one was given. The token is never remembered with the URL.
split_display_link() {
    case $url in
        */display'#token='* | */display/'#token='*)
            [ -n "$token" ] || token=${url##*'#token='}
            url=${url%'#token='*}
            url=${url%/}
            url=${url%/display}
            ;;
    esac
}

interactive=false
if [ -t 0 ] && [ -z "${LUMINARY_URL:-}${LUMINARY_TOKEN:-}" ]; then interactive=true; fi

if ! $interactive && [ -z "${LUMINARY_URL:-}${LUMINARY_TOKEN:-}" ]; then
    if [ -n "$device_url" ] && [ -n "$device_hint" ]; then
        echo "Device: $device_url, token ...$device_hint (unchanged)"
    else
        echo "Device has no server URL/token yet: run make configure, or set it in the app." >&2
    fi
    exit 0
fi

while :; do
    url=${LUMINARY_URL:-}
    token=${LUMINARY_TOKEN:-}
    if $interactive; then
        printf 'Server URL or display link [%s]: ' "${default_url:-none}"
        read -r url || true
        url=${url:-$default_url}
        url=$(printf '%s' "$url" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
        split_display_link
        [ -n "$url" ] && default_url=$url # offered again if this attempt is refused
    fi
    if $interactive && [ -z "$token" ]; then
        stty -echo 2>/dev/null || true # before the prompt, so even a quick paste isn't shown
        if [ -n "$device_hint" ]; then
            printf 'Display token [keep ...%s]: ' "$device_hint"
        else
            printf 'Display token (from the album in Luminary'"'"'s web UI): '
        fi
        read -r token || true
        stty echo 2>/dev/null || true
        echo
    fi

    url=$(printf '%s' "$url" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    split_display_link
    token=$(printf '%s' "$token" | tr -d '[:space:]')
    case $url in *"'"*) echo "The URL can't contain a quote." >&2; $interactive && continue; exit 1 ;; esac
    case $token in *[!A-Za-z0-9_-]*) echo "The token can only contain letters, digits, _ and -." >&2; $interactive && continue; exit 1 ;; esac

    if [ -z "$token" ] && { [ -z "$url" ] || [ "$url" = "$device_url" ]; }; then
        if [ -n "$device_url" ] && [ -n "$device_hint" ]; then
            echo "Keeping the device's settings."
            exit 0
        fi
        echo "The device needs a server URL and a display token." >&2
        $interactive && continue
        exit 1
    fi

    if [ -z "$url" ] && [ -z "$device_url" ]; then
        echo "The device has no server URL yet: enter one." >&2
        $interactive && continue
        exit 1
    fi
    if [ -z "$token" ] && [ -z "$device_hint" ]; then
        echo "The device has no display token yet: enter one." >&2
        $interactive && continue
        exit 1
    fi

    extras="-a $action_set"
    [ -n "$url" ] && extras="$extras --es url '$url'"
    [ -n "$token" ] && extras="$extras --es token '$token'"
    reply=$(broadcast "$extras")
    code=${reply%% *}
    message=${reply#* }
    if [ "$code" = 1 ]; then
        [ -n "$url" ] && printf 'url=%s\n' "$url" >"$remembered"
        if [ "$message" = saved ]; then
            # Restart so the slideshow starts afresh with the new settings (a home-screen app comes back by itself).
            "$adb" shell am force-stop "$app_id"
            echo "Saved to the device."
        else
            echo "No change."
        fi
        exit 0
    fi
    echo "The device refused it: ${message:-no answer}" >&2
    $interactive || exit 1
done
