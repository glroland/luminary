package com.glroland.luminary.slideshow.data

const val MIN_DISPLAY_SECONDS = 5

/** One day: the server's own maximum (1440 minutes). Guards against a garbled header. */
const val MAX_DISPLAY_SECONDS = 86_400

/** The server's interval if it sent a usable one, else the Settings default; always 5 s to 1 day. */
fun resolveDisplaySeconds(headerSeconds: Int?, defaultSeconds: Int): Int =
    (headerSeconds ?: defaultSeconds).coerceIn(MIN_DISPLAY_SECONDS, MAX_DISPLAY_SECONDS)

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

/** The underlying reason behind a failed test, shown under the result; null when there's nothing more to say. */
fun testFailureDetail(result: FetchResult): String? = when (result) {
    is FetchResult.Failure -> result.detail
    is FetchResult.Unauthorized -> "The server doesn't recognise this token (wrong, regenerated or deleted)"
    else -> null
}

fun isTestSuccess(result: FetchResult): Boolean = result is FetchResult.Image || result is FetchResult.Empty
