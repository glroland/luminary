package com.glroland.luminary.slideshow.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import java.io.IOException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.map

data class Settings(
    val serverUrl: String = "",
    val token: String = "",
    /** Null = "Auto (screen size)". */
    val maxDimension: Int? = null,
    val defaultIntervalSeconds: Int = DEFAULT_INTERVAL_SECONDS,
    val keepScreenOn: Boolean = true,
    /** Wait between attempts while the server can't be reached. */
    val retrySeconds: Int = DEFAULT_RETRY_SECONDS,
    val transitionStyle: TransitionStyle = TransitionStyle.Fade,
    val transitionMillis: Int = DEFAULT_TRANSITION_MS,
    val kenBurns: Boolean = false,
) {
    val isConfigured: Boolean get() = serverUrl.isNotBlank() && token.isNotBlank()

    companion object {
        const val DEFAULT_INTERVAL_SECONDS = 900
        const val DEFAULT_RETRY_SECONDS = 300
    }
}

/** Settings in DataStore; the token is stored only as Keystore-encrypted ciphertext. */
class SettingsRepository(
    private val store: DataStore<Preferences>,
    private val cipher: TokenCipher,
) {
    val settings: Flow<Settings> = store.data
        .catch { if (it is IOException) emit(emptyPreferences()) else throw it }
        .map { p ->
            Settings(
                serverUrl = p[URL] ?: "",
                token = p[TOKEN]?.let(cipher::decrypt) ?: "",
                maxDimension = p[MAX_DIMENSION]?.takeIf { it > 0 },
                defaultIntervalSeconds = p[INTERVAL] ?: Settings.DEFAULT_INTERVAL_SECONDS,
                keepScreenOn = p[KEEP_ON] ?: true,
                retrySeconds = (p[RETRY] ?: Settings.DEFAULT_RETRY_SECONDS).coerceIn(MIN_RETRY_SECONDS, MAX_RETRY_SECONDS),
                transitionStyle = TransitionStyle.fromName(p[TRANSITION]),
                transitionMillis = clampTransitionMs(p[TRANSITION_MS] ?: DEFAULT_TRANSITION_MS),
                kenBurns = p[KEN_BURNS] ?: false,
            )
        }

    suspend fun save(s: Settings) {
        val encrypted = if (s.token.isEmpty()) null else cipher.encrypt(s.token)
        store.edit { p ->
            p[URL] = s.serverUrl
            if (encrypted != null) p[TOKEN] = encrypted else p.remove(TOKEN)
            p[MAX_DIMENSION] = s.maxDimension ?: 0
            p[INTERVAL] = s.defaultIntervalSeconds
            p[KEEP_ON] = s.keepScreenOn
            p[RETRY] = s.retrySeconds
            p[TRANSITION] = s.transitionStyle.name
            p[TRANSITION_MS] = clampTransitionMs(s.transitionMillis)
            p[KEN_BURNS] = s.kenBurns
            // Drop keys left behind by removed/renamed settings.
            p.asMap().keys.filter { it !in KNOWN_KEYS }.forEach { p.remove(it) }
        }
    }

    private companion object {
        val URL = stringPreferencesKey("server_url")
        val TOKEN = stringPreferencesKey("token_encrypted")
        val MAX_DIMENSION = intPreferencesKey("max_dimension")
        val INTERVAL = intPreferencesKey("default_interval_seconds")
        val KEEP_ON = booleanPreferencesKey("keep_screen_on")
        val RETRY = intPreferencesKey("retry_seconds")
        val TRANSITION = stringPreferencesKey("transition_style")
        val TRANSITION_MS = intPreferencesKey("transition_ms")
        val KEN_BURNS = booleanPreferencesKey("ken_burns")

        /** Every key this class reads or writes. Add new keys here, or save() will delete them. */
        val KNOWN_KEYS: Set<Preferences.Key<*>> =
            setOf(URL, TOKEN, MAX_DIMENSION, INTERVAL, KEEP_ON, RETRY, TRANSITION, TRANSITION_MS, KEN_BURNS)
    }
}
