package com.glroland.luminary.slideshow.data

const val MIN_DISPLAY_SECONDS = 5

/** The server's interval if it sent a usable one, else the Settings default; never below 5 s. */
fun resolveDisplaySeconds(headerSeconds: Int?, defaultSeconds: Int): Int =
    (headerSeconds ?: defaultSeconds).coerceAtLeast(MIN_DISPLAY_SECONDS)

/** Doubling delay: [initialMs], then twice that, ... capped at [maxMs]. */
class Backoff(private val initialMs: Long, private val maxMs: Long) {
    private var current = initialMs

    fun next(): Long {
        val value = current
        current = (current * 2).coerceAtMost(maxMs)
        return value
    }

    fun reset() {
        current = initialMs
    }

    companion object {
        /** Network errors and 5xx. */
        fun forErrors() = Backoff(5_000, 5 * 60_000)

        /** 429 without a usable Retry-After. */
        fun forThrottle() = Backoff(30_000, 10 * 60_000)
    }
}

fun formatInterval(seconds: Int): String = when {
    seconds % 3600 == 0 -> "${seconds / 3600} hr"
    seconds % 60 == 0 -> "${seconds / 60} min"
    else -> "$seconds sec"
}

/** Plain-words result for Settings' "Test connection". */
fun describeTestResult(result: FetchResult, defaultSeconds: Int): String = when (result) {
    is FetchResult.Image -> if (result.displaySeconds != null) {
        "OK: image received, ${formatInterval(result.displaySeconds)} interval"
    } else {
        "OK: image received, but no interval was sent (will use ${formatInterval(defaultSeconds)})"
    }
    is FetchResult.Empty -> "Album is empty"
    FetchResult.Unauthorized -> "Token rejected"
    is FetchResult.Throttled -> result.retryAfterSeconds
        ?.let { "Throttled, try again in ${formatInterval(it)}" } ?: "Throttled, try again later"
    is FetchResult.Failure -> when (result.kind) {
        FailureKind.Network -> "Can't reach server"
        else -> result.message
    }
}

fun isTestSuccess(result: FetchResult): Boolean = result is FetchResult.Image || result is FetchResult.Empty
