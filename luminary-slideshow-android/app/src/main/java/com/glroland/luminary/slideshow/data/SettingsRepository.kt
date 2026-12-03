package com.glroland.luminary.slideshow.data

import androidx.datastore.core.DataStore
import androidx.datastore.core.handlers.ReplaceFileCorruptionHandler
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.mutablePreferencesOf
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.retryWhen
import kotlinx.coroutines.flow.transformLatest
import kotlinx.coroutines.withContext

data class Settings(
    val serverUrl: String = "",
    val token: String = "",
    /** Null = "Auto (screen size)". */
    val maxDimension: Int? = null,
    val defaultIntervalSeconds: Int = DEFAULT_INTERVAL_SECONDS,
    val keepScreenOn: Boolean = true,
    /** Wait between attempts while the server can't be reached. */
    val retrySeconds: Int = DEFAULT_RETRY_SECONDS,
    val transitionMillis: Int = DEFAULT_TRANSITION_MS,
    val kenBurns: Boolean = false,
    val orientation: ScreenOrientation = ScreenOrientation.DEFAULT,
) {
    companion object {
        const val DEFAULT_INTERVAL_SECONDS = 900
        const val DEFAULT_RETRY_SECONDS = 300
    }
}

/** The saved settings, as the app may use them. Every state carries the best [settings] that could be read. */
sealed interface SettingsState {
    val settings: Settings

    /** Complete and valid: the slideshow can run. */
    data class Ready(override val settings: Settings) : SettingsState

    /**
     * Settings must be entered (or re-confirmed) and saved before the slideshow can run: a first launch,
     * a damaged settings file, a token that can no longer be decrypted, or an unusable address/token.
     * [settings] holds whatever could be salvaged; [reason] is null on a plain first launch.
     */
    data class NeedsSetup(override val settings: Settings, val reason: String?) : SettingsState

    /** Couldn't be read just now (storage or Keystore error), probably temporarily; the flow keeps retrying. */
    data class Unavailable(override val settings: Settings, val reason: String) : SettingsState
}

/**
 * The value under [key] if it has the expected type; a value stored with another type (e.g. by an older
 * version) reads as absent. `Preferences.get` can't check this itself: its cast is erased, so the
 * ClassCastException would only surface later, wherever the value is used.
 */
private inline fun <reified T : Any> Preferences.read(key: Preferences.Key<T>): T? = asMap()[key] as? T

/** Settings in DataStore; the token is stored only as Keystore-encrypted ciphertext. */
class SettingsRepository(
    private val store: DataStore<Preferences>,
    private val cipher: TokenCipher,
    private val io: CoroutineDispatcher = Dispatchers.IO,
    private val retryMs: Long = RETRY_MS,
) {
    /**
     * Never fails and never completes: a read error becomes [SettingsState.Unavailable] and is retried
     * every [retryMs], as is a token the Keystore can't decrypt right now. Collect afresh (e.g. `first()`)
     * to get the latest saved values.
     */
    @OptIn(ExperimentalCoroutinesApi::class)
    val state: Flow<SettingsState> = store.data
        .transformLatest { p ->
            var s = interpret(p)
            emit(s)
            while (s is SettingsState.Unavailable) {
                delay(retryMs)
                s = interpret(p)
                emit(s)
            }
        }
        .retryWhen { cause, _ ->
            emit(SettingsState.Unavailable(Settings(), "Can't read saved settings: ${cause.javaClass.simpleName}: ${cause.message}"))
            delay(retryMs)
            true
        }
        .flowOn(io)

    /** Throws if the settings can't be written (the caller reports it); a corrupt file was already replaced on read. */
    suspend fun save(s: Settings) = withContext(io) {
        val encrypted = if (s.token.isEmpty()) null else cipher.encrypt(s.token)
        store.edit { p ->
            p[URL] = s.serverUrl
            if (encrypted != null) p[TOKEN] = encrypted else p.remove(TOKEN)
            p[MAX_DIMENSION] = s.maxDimension ?: 0
            p[INTERVAL] = s.defaultIntervalSeconds
            p[KEEP_ON] = s.keepScreenOn
            p[RETRY] = s.retrySeconds
            p[TRANSITION_MS] = clampTransitionMs(s.transitionMillis)
            p[KEN_BURNS] = s.kenBurns
            p[ORIENTATION] = s.orientation.name
            // Drop keys left behind by removed/renamed settings (and the "was corrupt" marker).
            p.asMap().keys.filter { it !in KNOWN_KEYS }.forEach { p.remove(it) }
        }
    }

    private fun interpret(p: Preferences): SettingsState {
        val rawDimension = p.read(MAX_DIMENSION)
        val salvaged = Settings(
            serverUrl = p.read(URL)?.trim() ?: "",
            maxDimension = rawDimension?.takeIf { it > 0 }?.coerceIn(MIN_MAX_DIMENSION, MAX_MAX_DIMENSION),
            defaultIntervalSeconds = (p.read(INTERVAL) ?: Settings.DEFAULT_INTERVAL_SECONDS)
                .coerceIn(MIN_DISPLAY_SECONDS, MAX_DEFAULT_INTERVAL),
            keepScreenOn = p.read(KEEP_ON) ?: true,
            retrySeconds = (p.read(RETRY) ?: Settings.DEFAULT_RETRY_SECONDS).coerceIn(MIN_RETRY_SECONDS, MAX_RETRY_SECONDS),
            transitionMillis = clampTransitionMs(p.read(TRANSITION_MS) ?: DEFAULT_TRANSITION_MS),
            kenBurns = p.read(KEN_BURNS) ?: false,
            orientation = ScreenOrientation.fromName(p.read(ORIENTATION)),
        )

        if (p.read(CORRUPTED) == true) {
            return SettingsState.NeedsSetup(salvaged, "The saved settings were damaged and have been reset. Enter them again and save.")
        }
        val encrypted = p.read(TOKEN)
        if (salvaged.serverUrl.isEmpty() && encrypted == null) return SettingsState.NeedsSetup(salvaged, null)

        val token = when (val d = encrypted?.let(cipher::decrypt)) {
            null -> return SettingsState.NeedsSetup(salvaged, "Enter the display token and save.")
            is Decrypted.Failed -> return SettingsState.Unavailable(salvaged, d.reason)
            Decrypted.Unrecoverable -> return SettingsState.NeedsSetup(
                salvaged,
                "The saved display token can't be read any more (the device's key store was reset). Enter it again and save.",
            )
            is Decrypted.Ok -> d.token.trim()
        }
        val withToken = salvaged.copy(token = token)
        val url = checkServerUrl(salvaged.serverUrl)
        if (url !is UrlCheck.Ok) {
            return SettingsState.NeedsSetup(withToken, "The saved server URL isn't usable (${(url as UrlCheck.Bad).reason}). Correct it and save.")
        }
        checkToken(token)?.let { return SettingsState.NeedsSetup(withToken, "The saved display token isn't usable ($it). Correct it and save.") }
        return SettingsState.Ready(withToken.copy(serverUrl = url.url))
    }

    companion object {
        const val RETRY_MS = 5_000L

        private val URL = stringPreferencesKey("server_url")
        private val TOKEN = stringPreferencesKey("token_encrypted")
        private val MAX_DIMENSION = intPreferencesKey("max_dimension")
        private val INTERVAL = intPreferencesKey("default_interval_seconds")
        private val KEEP_ON = booleanPreferencesKey("keep_screen_on")
        private val RETRY = intPreferencesKey("retry_seconds")
        private val TRANSITION_MS = intPreferencesKey("transition_ms")
        private val KEN_BURNS = booleanPreferencesKey("ken_burns")
        private val ORIENTATION = stringPreferencesKey("orientation")

        /** Set only in the replacement for a damaged file; not in [KNOWN_KEYS], so the next save removes it. */
        private val CORRUPTED = booleanPreferencesKey("settings_were_corrupt")

        /** Every key this class reads or writes. Add new keys here, or save() will delete them. */
        private val KNOWN_KEYS: Set<Preferences.Key<*>> =
            setOf(URL, TOKEN, MAX_DIMENSION, INTERVAL, KEEP_ON, RETRY, TRANSITION_MS, KEN_BURNS, ORIENTATION)

        /**
         * A settings file that can't be parsed is replaced with an empty one marked as damaged, so the app
         * treats it as a first launch (and says why) instead of failing every read and write. The format
         * can't be read field by field, so nothing from a damaged file can be salvaged.
         */
        fun corruptionHandler(): ReplaceFileCorruptionHandler<Preferences> =
            ReplaceFileCorruptionHandler { mutablePreferencesOf(CORRUPTED to true) }
    }
}
