#!/bin/sh
# Creates the 10.1" landscape tablet virtual device used by `make emulator`, if it doesn't exist yet:
# 1280 x 800 (16:10), mdpi (~150 dpi actual), held horizontally. Written directly as the AVD's config
# files, since the SDK may not have the command-line tools (avdmanager); the emulator builds the disk
# images itself on first boot.
#
# Usage: create-tablet-avd.sh <sdk-dir> <avd-name>
# Uses the first system image installed under <sdk-dir>/system-images (install one with Android
# Studio's SDK Manager) unless SYSTEM_IMAGE is set, e.g. system-images/android-37.0/google_apis/arm64-v8a.
set -eu

sdk=$1
name=$2
avd_home=${ANDROID_AVD_HOME:-$HOME/.android/avd}
avd_dir=$avd_home/$name.avd

if [ -f "$avd_dir/config.ini" ]; then
    exit 0
fi

if [ -z "${SYSTEM_IMAGE:-}" ]; then
    image_dir=$(ls -d "$sdk"/system-images/*/*/* 2>/dev/null | sort | tail -1)
    [ -n "$image_dir" ] || { echo "No system image installed. Add one in Android Studio (SDK Manager > SDK Platforms)." >&2; exit 1; }
    SYSTEM_IMAGE=${image_dir#"$sdk"/}
fi
SYSTEM_IMAGE=${SYSTEM_IMAGE%/}
[ -d "$sdk/$SYSTEM_IMAGE" ] || { echo "System image not found: $sdk/$SYSTEM_IMAGE" >&2; exit 1; }

# system-images/<target>/<tag>/<abi>
target=$(echo "$SYSTEM_IMAGE" | cut -d/ -f2)
tag=$(echo "$SYSTEM_IMAGE" | cut -d/ -f3)
abi=$(echo "$SYSTEM_IMAGE" | cut -d/ -f4)
case $abi in
    arm64-v8a) arch=arm64 ;;
    x86_64) arch=x86_64 ;;
    *) arch=$abi ;;
esac
case $tag in
    google_apis_playstore) play=true; tag_display="Google Play" ;;
    google_apis) play=false; tag_display="Google APIs" ;;
    *) play=false; tag_display=$tag ;;
esac

mkdir -p "$avd_dir"

cat > "$avd_home/$name.ini" <<EOF
avd.ini.encoding=UTF-8
path=$avd_dir
path.rel=avd/$name.avd
target=$target
EOF

cat > "$avd_dir/config.ini" <<EOF
AvdId=$name
avd.ini.displayname=Luminary Tablet 10.1in landscape
avd.ini.encoding=UTF-8
PlayStore.enabled=$play
abi.type=$abi
disk.dataPartition.size=6G
hw.accelerometer=yes
hw.audioInput=yes
hw.battery=yes
hw.camera.back=none
hw.camera.front=none
hw.cpu.arch=$arch
hw.cpu.ncore=2
hw.dPad=no
hw.device.manufacturer=Generic
hw.device.name=luminary_tablet_10in
hw.gps=yes
hw.gpu.enabled=yes
hw.gpu.mode=auto
hw.gyroscope=yes
hw.initialOrientation=landscape
hw.keyboard=yes
hw.lcd.density=160
hw.lcd.width=1280
hw.lcd.height=800
hw.mainKeys=no
hw.ramSize=2048
hw.sdCard=no
hw.sensors.orientation=yes
hw.trackBall=no
image.sysdir.1=$SYSTEM_IMAGE/
showDeviceFrame=no
skin.dynamic=yes
skin.name=1280x800
skin.path=_no_skin
tag.display=$tag_display
tag.id=$tag
target=$target
vm.heapSize=256
EOF

echo "Created virtual device $name (1280x800, 10.1in, landscape) from $SYSTEM_IMAGE"
