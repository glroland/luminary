package com.glroland.luminary.slideshow.data

/** How one slide gives way to the next. [Random] picks one of the others per slide. */
enum class TransitionStyle(val label: String) {
    Fade("Fade"),
    FadeThroughBlack("Fade through black"),
    Slide("Slide"),
    Zoom("Zoom"),
    Random("Random");

    /** The style actually used for a slide; [Random] is resolved from [seed] so it is stable per slide. */
    fun resolve(seed: Int): TransitionStyle =
        if (this != Random) this else concrete[Math.floorMod(seed, concrete.size)]

    companion object {
        private val concrete = listOf(Fade, FadeThroughBlack, Slide, Zoom)

        fun fromName(name: String?): TransitionStyle = entries.firstOrNull { it.name == name } ?: Fade

        /** The server's wire name (`fade_through_black`); null when absent or unknown, so the caller can fall back. */
        fun fromHeader(value: String?): TransitionStyle? = when (value?.trim()?.lowercase()) {
            "fade" -> Fade
            "fade_through_black" -> FadeThroughBlack
            "slide" -> Slide
            "zoom" -> Zoom
            "random" -> Random
            else -> null
        }
    }
}

const val DEFAULT_TRANSITION_MS = 1_000
const val MIN_TRANSITION_MS = 200
const val MAX_TRANSITION_MS = 3_000

fun clampTransitionMs(ms: Int): Int = ms.coerceIn(MIN_TRANSITION_MS, MAX_TRANSITION_MS)
