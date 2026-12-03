package com.glroland.luminary.slideshow.data

import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.mutablePreferencesOf
import androidx.datastore.preferences.core.stringPreferencesKey
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SettingsRepositoryTest {
    @get:Rule val tmp = TemporaryFolder()

    private val cipher = FakeCipher()

    private fun repo(store: MemoryStore) = SettingsRepository(store, cipher, Dispatchers.Unconfined, retryMs = 10)

    private fun saved(url: String = "https://x.example.com", token: String = GOOD_TOKEN) = MemoryStore().also {
        runBlocking { repo(it).save(Settings(serverUrl = url, token = token, retrySeconds = 60)) }
    }

    @Test
    fun `nothing saved is a first launch with no reason`() = runBlocking {
        val s = repo(MemoryStore()).state.first()
        assertTrue(s is SettingsState.NeedsSetup)
        assertNull((s as SettingsState.NeedsSetup).reason)
    }

    @Test
    fun `saved settings round trip as Ready`() = runBlocking {
        val s = repo(saved()).state.first() as SettingsState.Ready
        assertEquals("https://x.example.com", s.settings.serverUrl)
        assertEquals(GOOD_TOKEN, s.settings.token)
        assertEquals(60, s.settings.retrySeconds)
    }

    @Test
    fun `a token the keystore can no longer decrypt needs setup but keeps everything else`() = runBlocking {
        val store = saved()
        store.flow.value = store.flow.value.toMutablePreferences().apply {
            set(stringPreferencesKey("token_encrypted"), "garbage")
        }
        val s = repo(store).state.first() as SettingsState.NeedsSetup
        assertEquals("https://x.example.com", s.settings.serverUrl)
        assertEquals("", s.settings.token)
        assertEquals(60, s.settings.retrySeconds)
        assertNotNull(s.reason)
    }

    @Test
    fun `a temporary keystore failure is Unavailable and retried until it clears`() = runBlocking {
        val store = saved()
        store.flow.value = store.flow.value.toMutablePreferences().apply {
            set(stringPreferencesKey("token_encrypted"), "fail:$GOOD_TOKEN")
        }
        val r = repo(store)
        assertTrue(r.state.first() is SettingsState.Unavailable)
        cipher.healed = true
        val ready = r.state.first { it is SettingsState.Ready }
        assertEquals(GOOD_TOKEN, ready.settings.token)

        // A single collection also recovers on its own, without the data changing.
        cipher.healed = false
        val r2 = repo(store)
        val states = mutableListOf<SettingsState>()
        val seen = kotlinx.coroutines.withTimeout(5_000) {
            r2.state.first { s ->
                states += s
                if (s is SettingsState.Unavailable) cipher.healed = true
                s is SettingsState.Ready
            }
        }
        assertTrue(states.first() is SettingsState.Unavailable)
        assertTrue(seen is SettingsState.Ready)
    }

    @Test
    fun `an unusable saved url needs setup`() = runBlocking {
        val s = repo(saved(url = "not a url")).state.first()
        assertTrue(s is SettingsState.NeedsSetup)
        assertEquals("not a url", s.settings.serverUrl)
    }

    @Test
    fun `out of range numbers are clamped and a wrongly typed value is ignored`() = runBlocking {
        val store = saved()
        store.flow.value = store.flow.value.toMutablePreferences().apply {
            set(intPreferencesKey("max_dimension"), 16_384) // older versions allowed this; the server doesn't
            set(intPreferencesKey("retry_seconds"), 1)
            remove(intPreferencesKey("default_interval_seconds"))
            set(stringPreferencesKey("default_interval_seconds"), "oops") // wrong type
        }
        val s = repo(store).state.first() as SettingsState.Ready
        assertEquals(MAX_MAX_DIMENSION, s.settings.maxDimension)
        assertEquals(MIN_RETRY_SECONDS, s.settings.retrySeconds)
        assertEquals(Settings.DEFAULT_INTERVAL_SECONDS, s.settings.defaultIntervalSeconds)
    }

    @Test
    fun `a corrupt settings file is replaced and treated as a first launch that says why`() = runBlocking {
        val file = File(tmp.root, "settings.preferences_pb")
        file.writeBytes(byteArrayOf(0x7f, 0x01, 0x02, 0x03, 0x55, 0x66)) // not a valid protobuf
        val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
        try {
            val store = PreferenceDataStoreFactory.create(
                corruptionHandler = SettingsRepository.corruptionHandler(),
                scope = scope,
                produceFile = { file },
            )
            val r = SettingsRepository(store, cipher, Dispatchers.IO, retryMs = 10)
            val s = r.state.first() as SettingsState.NeedsSetup
            assertNotNull(s.reason)

            // Saving works afterwards and clears the "damaged" notice.
            r.save(Settings(serverUrl = "https://x.example.com", token = GOOD_TOKEN))
            assertTrue(r.state.first() is SettingsState.Ready)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun `save drops unknown keys`() = runBlocking {
        val store = MemoryStore(mutablePreferencesOf(stringPreferencesKey("old_setting") to "x"))
        repo(store).save(Settings(serverUrl = "https://x.example.com", token = GOOD_TOKEN))
        assertNull(store.flow.value[stringPreferencesKey("old_setting")])
    }

    @Test
    fun `the flow emits Unavailable and keeps retrying when the store can't be read`() = runBlocking {
        var failures = 2
        val store = object : androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences> {
            val inner = saved()
            override val data = kotlinx.coroutines.flow.flow {
                if (failures-- > 0) throw java.io.IOException("disk busy")
                emitAll(inner.data)
            }

            override suspend fun updateData(
                transform: suspend (t: androidx.datastore.preferences.core.Preferences) -> androidx.datastore.preferences.core.Preferences,
            ) = inner.updateData(transform)
        }
        val states = repo2(store).state.take(3).toList()
        assertTrue(states[0] is SettingsState.Unavailable)
        assertTrue(states[1] is SettingsState.Unavailable)
        assertTrue(states[2] is SettingsState.Ready)
    }

    @Test
    fun `orientation defaults to landscape`() = runBlocking {
        assertEquals(ScreenOrientation.Landscape, repo(MemoryStore()).state.first().settings.orientation)
        assertEquals(ScreenOrientation.Landscape, repo(saved()).state.first().settings.orientation)
    }

    @Test
    fun `orientation round trips`() = runBlocking {
        for (o in ScreenOrientation.entries) {
            val store = MemoryStore()
            repo(store).save(Settings(serverUrl = "https://x.example.com", token = GOOD_TOKEN, orientation = o))
            assertEquals(o, repo(store).state.first().settings.orientation)
        }
    }

    @Test
    fun `an unknown stored orientation reads as landscape`() = runBlocking {
        val store = saved()
        store.flow.value = store.flow.value.toMutablePreferences().apply {
            set(stringPreferencesKey("orientation"), "Sideways")
        }
        assertEquals(ScreenOrientation.Landscape, repo(store).state.first().settings.orientation)
    }

    private fun repo2(store: androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences>) =
        SettingsRepository(store, cipher, Dispatchers.Unconfined, retryMs = 10)
}
