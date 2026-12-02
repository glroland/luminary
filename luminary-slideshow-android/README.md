# Luminary Slideshow (Android)

A full-screen picture frame for a tablet. It shows a random photo from one
[Luminary](../) album, then asks the server for the next one when the display
interval elapses. It only reads: it uses `GET /api/remote/album/image` and nothing else.

## Getting a token

In the Luminary web UI open **Albums**, expand the album, and look at its token
list. Every album has a default token. Either copy the token itself, or use
**Copy link** and take what follows `#token=` in the link. Anyone holding the token
can see the album, so treat it like a password; regenerating or deleting it in the
web UI cuts the tablet off (the app then shows "Token rejected. Open Settings").

## Settings

Open them with a **2 second long-press** anywhere on the slideshow, or tap once to
show a gear for a few seconds. On first launch (nothing configured) Settings opens by itself.

| Setting | Meaning |
|---|---|
| Server URL | Base address, e.g. `https://luminary.example.com`. Trimmed, trailing `/` removed. Plain `http` is allowed but warned about. |
| Display token | 16-128 characters of `A-Za-z0-9_-`. Stored encrypted with an Android Keystore key; sent only in the `Authorization` header; never logged; excluded from backups. |
| Max image size | *Auto* sends the screen's longer side in pixels as `max_dimension`; or set a fixed pixel value. The server downsizes, rotates and transcodes HEIC. |
| Default interval | Seconds to show a photo **only if** the server sends no usable `X-Luminary-Display-Seconds`. Always at least 5. |
| Keep screen on | On by default; applies to the slideshow screen. |
| Test connection | One real request, reported in plain words. Doesn't touch the running slideshow. |
| Save / Cancel | Save applies the settings and restarts the loop with a fresh fetch. Cancel and Back discard edits. |

## Behaviour

- Display time comes from the server's header on every response, so changes made in
  the album take effect on the next fetch.
- The next photo is fetched and decoded ~20 s before the current one's time is up
  (immediately if the interval is shorter) and swapped in with a 1 s crossfade.
- `204`: "Album is empty", polled again after the interval. `401`: polling stops.
  `429`: honours `Retry-After`, else backs off 30 s doubling to 10 min.
  Network errors and `5xx`: 5 s doubling to 5 min. A good image is never replaced by an error.
- The loop pauses when the app is backgrounded (or Settings is open) and starts with a fresh fetch on return.

## Build

```
./gradlew assembleDebug
./gradlew test
```

Note: the network security config permits cleartext traffic, because the server
address is user-entered (typically a LAN host) and can't be listed in advance.
