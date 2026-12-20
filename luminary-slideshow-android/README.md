# Luminary Slideshow (Android)

A full-screen picture frame for a tablet. It shows a random photo from one
[Luminary](../) album, then asks the server for the next one when the display
interval elapses. It only reads: it uses `GET /api/remote/album/image` and nothing else.

## Getting a token

In the Luminary web UI open **Albums**, expand the album, and look at its token
list. Every album has a default token. Either copy the token itself, or use
**Copy link** and paste the whole link into the app (see below). Anyone holding the token
can see the album, so treat it like a password; regenerating or deleting it in the
web UI cuts the tablet off (the app then shows "Token rejected. Open Settings", and keeps re-checking
about once a minute in case the rejection was temporary).

## Settings

Pasting the whole copied display link (`https://.../display#token=...`) into **Server URL** or
**Display token** fills in both; the same works at the URL prompt of `make configure`, `install`, `run` and `kiosk`, or as `LUMINARY_URL`.

Open them with a **2 second long-press** anywhere on the slideshow, or tap once to
show the overlay for a few seconds and press the gear (top right). The overlay also has an
**exit** button (top left) and a **next image** button (centre, while a photo is up); while it's
open, a tap anywhere other than the gear and exit asks for another photo and keeps the overlay up.
If the slideshow is the tablet's home screen, Android starts it again right after exit. On first launch (nothing configured) Settings opens by itself, and it
also does when the saved settings are damaged or can no longer be used (e.g. the device's key store
was reset, so the token can't be decrypted): whatever could be read is filled in, a note says what
happened, and there is no Cancel and Back does nothing until a valid Save. Save is only enabled
once every field is valid.

| Setting | Meaning |
|---|---|
| Server URL | Base address, e.g. `https://luminary.example.com`. Trimmed, trailing `/` removed. Plain `http` is allowed but warned about. |
| Display token | 16-128 characters of `A-Za-z0-9_-`. Stored encrypted with an Android Keystore key; sent only in the `Authorization` header; never logged; excluded from backups. |
| Max image size | *Auto* sends the screen's resolution as `max_width` and `max_height` (turned to match a fixed *Orientation*); or set a fixed pixel value, 256-8192 (the server's limit), used for both. The longer of the two also goes as `max_dimension`, for older servers. The server resizes to fit before sending, so a large original costs only a screen-sized download. It also rotates and transcodes HEIC. |
| Default interval | Seconds to show a photo **only if** the server sends no usable `X-Luminary-Display-Seconds`. Always at least 5. |
| Retry when offline | Seconds to wait before trying the server again after a failure while a photo is up (the most it waits when there's none yet). Default 300 (5 min), 5-86400. |
| Keep screen on | On by default; applies to the slideshow screen. |
| Orientation | *Landscape* (the default) or *Portrait*: fixed, but either way up, by the sensor, so a stand works in both directions. *Auto* follows how the device is held, as long as Android's auto-rotate is on. Applies to the whole app, Settings included, as soon as it's saved. |
| Test connection | One real request (at the same size the slideshow asks for), reported in plain words, with the underlying reason for a failure (DNS, refused, timeout, certificate, the server's own message) just below it. Sits under the display token. Doesn't touch the running slideshow. |
| Android settings | **Open** goes to the tablet's own Settings (Wi-Fi, display, updates), so you needn't leave the slideshow for the launcher first. Back returns. Unsaved edits aren't applied by opening it. |
| Save / Cancel | Save applies the settings and restarts the loop with a fresh fetch. Cancel and Back discard edits. |

### Setting the URL and token from a computer

`make install` (and so `make run` and `make kiosk`) asks for the server URL and display token after
installing, and `make configure` asks without building. Press Enter to keep what's shown: the device's
current URL (or, on a device that has none, the URL you last entered, kept in the gitignored
`.device.properties`) and its current token (shown as its last 4 characters; the token is never stored on
the computer). Typing is hidden for the token. A new value is checked by the app itself and asked again if
it's refused; once saved, the app is restarted so the slideshow uses it straight away. Without a terminal
(or with `LUMINARY_URL=...` / `LUMINARY_TOKEN=...` given to make) there's no prompt. This goes through a
broadcast receiver that only the adb shell can reach (it requires the `DUMP` permission, which no
installed app can hold) and changes nothing but those two settings.

## Running unattended (home screen)

To have the tablet come back by itself after a reboot, a power cut or a crash, make the slideshow
its home screen: in the app's Settings, **Home screen > Change**, then pick *Luminary Slideshow*
(it's Android's own "Default home app" setting). Android then starts the slideshow at boot and
relaunches it if it ever dies, and the Home button returns to it. To use the tablet normally again,
choose the original launcher (e.g. *Pixel Launcher*) the same way. Installing the app changes nothing
until you choose it. From a computer (Android 10+, tablet connected over adb): `make kiosk` installs
the app, makes it the home screen and shows it; `make unkiosk` hands the home screen back to the
stock launcher (or to a specific one with `make unkiosk LAUNCHER=<package>`), leaving the app installed.

## Behaviour

- Display time comes from the server's header on every response, so changes made in
  the album take effect on the next fetch.
- The slide transition (fade, fade through black, slide, zoom or random) also comes from the
  album, in `X-Luminary-Transition`; there is no transition-style setting in the app. Without the
  header it fades. Transition length and Ken Burns stay local settings.
- The next photo is fetched and decoded ~20 s before the current one's time is up
  (immediately if the interval is shorter) and swapped in with a 1 s crossfade.
- Settings are read afresh before every fetch, so a change applies to the next load.
- `204`: "Album is empty", polled again after the interval. `401`: "Token rejected", re-checked at the
  retry interval (at least once a minute).
  `429`: honours `Retry-After`, else waits the retry interval.
  Network errors, `5xx` and undecodable images: wait the retry interval (Settings), forever, with no
  user action needed, at startup or mid-run. A good image is never replaced by an error; while the
  server can't be reached a red circle with an X shows in the bottom-right corner; a tap shows why.
  Until a first photo is up (e.g. the network isn't ready just after boot) they're retried sooner:
  after 5, 10, 20, 40 s and so on, up to the retry interval.
  Every failed request is logged with its reason and duration (`make logs`; tags `LuminaryApi` and
  `Slideshow`), never the token.
  After a network or server failure, a network coming back (Wi-Fi reconnecting) triggers a retry
  within about 10 s instead of waiting out the whole retry interval.
- Nothing stops the loop for good: an unexpected error is logged, shown, and the loop starts over
  after 30 s. Responses over 64 MB are refused rather than read into memory. A settings file that
  can't be read is retried every 5 s; a damaged one is replaced and treated as a first launch.
- The loop pauses when the app is backgrounded (or Settings is open) and starts with a fresh fetch on return.

## Build

```
./gradlew assembleDebug
./gradlew test
```

`make clean` purges everything a build leaves in this directory: outputs, the project's Gradle and
Kotlin caches, and any APK not yet published with `make release`. The next build starts from scratch.

### Release builds

`make install` (and so `run` and `kiosk`) installs the optimized release build. `make release` runs the
tests, builds the release APK and publishes it as a GitHub release. Only `make build` makes a debug APK.

The release APK is signed with a key kept outside this repository, in
`~/Projects/github.com/home-utils/luminary` (or `LUMINARY_SIGNING_DIR`): `keystore.properties`
(`storeFile`, relative to that directory, `storePassword`, `keyAlias`, `keyPassword`) and the keystore.
Back it up: Android only installs an update signed with the same key. For the same reason a release APK
can't be installed over a debug one (or the reverse): `make uninstall` first, which erases the saved
settings.

Note: the network security config permits cleartext traffic, because the server
address is user-entered (typically a LAN host) and can't be listed in advance.
