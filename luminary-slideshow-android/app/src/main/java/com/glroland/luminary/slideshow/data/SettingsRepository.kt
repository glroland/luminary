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
) {
    val isConfigured: Boolean get() = serverUrl.isNotBlank() && token.isNotBlank()

    companion object {
        const val DEFAULT_INTERVAL_SECONDS = 900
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
        }
    }

    private companion object {
        val URL = stringPreferencesKey("server_url")
        val TOKEN = stringPreferencesKey("token_encrypted")
        val MAX_DIMENSION = intPreferencesKey("max_dimension")
        val INTERVAL = intPreferencesKey("default_interval_seconds")
        val KEEP_ON = booleanPreferencesKey("keep_screen_on")
    }
}
