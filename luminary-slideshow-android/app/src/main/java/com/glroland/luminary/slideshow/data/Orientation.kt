package com.glroland.luminary.slideshow.data

/** Which way up the app is shown. Mapped to Android's requested orientation by MainActivity. */
enum class ScreenOrientation(val label: String) {
    /** Either landscape direction, by the sensor (so a stand can be used either way up). */
    Landscape("Landscape"),

    /** Either portrait direction, by the sensor. */
    Portrait("Portrait"),

    /** Follows how the device is held, subject to Android's auto-rotate setting. */
    Auto("Auto");

    companion object {
        val DEFAULT = Landscape

        /** A stored name; absent or unknown (e.g. written by a newer version) is the default. */
        fun fromName(name: String?): ScreenOrientation = entries.firstOrNull { it.name == name } ?: DEFAULT
    }
}
