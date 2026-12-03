package com.glroland.luminary.slideshow.data

import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Reads and sets the server URL and display token from a computer over adb (`make configure`, which
 * `make install`/`run`/`kiosk` also run). Only [ProvisioningReceiver] calls this, and only the adb shell
 * can reach that receiver (see the manifest).
 */
class Provisioning(private val repository: SettingsRepository, private val waitMs: Long = 3_000) {

    /** What's on the device now. [tokenHint] is the token's last 4 characters, or null if there's no usable token. */
    data class Current(val serverUrl: String, val tokenHint: String?)

    sealed interface Result {
        data object Saved : Result
        data object Unchanged : Result
        data class Rejected(val reason: String) : Result
    }

    suspend fun current(): Current {
        val s = settled().settings
        return Current(s.serverUrl, s.token.takeIf { it.isNotEmpty() }?.takeLast(4))
    }

    /** A null argument keeps the device's value. The other settings are never touched. */
    suspend fun set(serverUrl: String?, token: String?): Result {
        val existing = settled().settings
        val url = when (val c = checkServerUrl(serverUrl ?: existing.serverUrl)) {
            is UrlCheck.Ok -> c.url
            is UrlCheck.Bad -> return Result.Rejected("Server URL: ${c.reason}")
        }
        val newToken = (token ?: existing.token).trim()
        checkToken(newToken)?.let { return Result.Rejected("Display token: $it") }
        if (url == existing.serverUrl && newToken == existing.token) return Result.Unchanged
        repository.save(existing.copy(serverUrl = url, token = newToken))
        return Result.Saved
    }

    /** The saved state, waiting briefly for a key store that isn't ready yet (e.g. just after boot). */
    private suspend fun settled(): SettingsState {
        val first = repository.state.first()
        if (first !is SettingsState.Unavailable) return first
        return withTimeoutOrNull(waitMs) { repository.state.first { it !is SettingsState.Unavailable } } ?: first
    }
}
