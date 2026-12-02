package com.glroland.luminary.slideshow.data

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

sealed interface UrlCheck {
    /** [url] is trimmed with trailing slashes removed; [insecure] is true for plain http. */
    data class Ok(val url: String, val insecure: Boolean) : UrlCheck
    data class Bad(val reason: String) : UrlCheck
}

fun checkServerUrl(raw: String): UrlCheck {
    val url = raw.trim().trimEnd('/')
    if (url.isEmpty()) return UrlCheck.Bad("Enter the server address")
    val parsed = url.toHttpUrlOrNull()
        ?: return UrlCheck.Bad("Must be a valid http:// or https:// address")
    if (parsed.query != null || parsed.fragment != null) {
        return UrlCheck.Bad("Remove everything after the host and path")
    }
    return UrlCheck.Ok(url, insecure = parsed.scheme == "http")
}

private val TOKEN_REGEX = Regex("^[A-Za-z0-9_-]{16,128}$")

fun checkToken(raw: String): String? = when {
    raw.isBlank() -> "Enter the display token"
    !TOKEN_REGEX.matches(raw.trim()) -> "16-128 characters: letters, digits, _ and -"
    else -> null
}

const val MIN_MAX_DIMENSION = 256
/** The server refuses anything larger (`max_dimension` <= 8192). */
const val MAX_MAX_DIMENSION = 8_192

/** The "auto" value: the screen's longer side, kept within what the server accepts. */
fun autoMaxDimension(screenMaxPx: Int): Int = screenMaxPx.coerceIn(MIN_MAX_DIMENSION, MAX_MAX_DIMENSION)
const val MAX_DEFAULT_INTERVAL = 86_400

fun checkMaxDimension(raw: String): String? {
    val v = raw.trim().toIntOrNull()
    return if (v == null || v !in MIN_MAX_DIMENSION..MAX_MAX_DIMENSION) {
        "Whole number, $MIN_MAX_DIMENSION-$MAX_MAX_DIMENSION"
    } else null
}

const val MIN_RETRY_SECONDS = 5
const val MAX_RETRY_SECONDS = 86_400

fun checkRetry(raw: String): String? {
    val v = raw.trim().toIntOrNull()
    return if (v == null || v !in MIN_RETRY_SECONDS..MAX_RETRY_SECONDS) {
        "Whole seconds, $MIN_RETRY_SECONDS-$MAX_RETRY_SECONDS"
    } else null
}

fun checkInterval(raw: String): String? {
    val v = raw.trim().toIntOrNull()
    return if (v == null || v !in MIN_DISPLAY_SECONDS..MAX_DEFAULT_INTERVAL) {
        "Whole seconds, $MIN_DISPLAY_SECONDS-$MAX_DEFAULT_INTERVAL"
    } else null
}
