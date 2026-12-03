package com.glroland.luminary.slideshow.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProvisioningTest {
    private val cipher = FakeCipher()
    private val store = MemoryStore()
    private val repo = SettingsRepository(store, cipher, Dispatchers.Unconfined, retryMs = 10)
    private val provisioning = Provisioning(repo, waitMs = 50)

    @Test
    fun `a fresh device reports nothing`() = runBlocking {
        val c = provisioning.current()
        assertEquals("", c.serverUrl)
        assertNull(c.tokenHint)
    }

    @Test
    fun `setting both makes the app ready and keeps the other settings`() = runBlocking {
        repo.save(Settings(retrySeconds = 60, kenBurns = true))
        assertEquals(Provisioning.Result.Saved, provisioning.set("https://x.example.com/ ", GOOD_TOKEN))
        val s = repo.state.first() as SettingsState.Ready
        assertEquals("https://x.example.com", s.settings.serverUrl)
        assertEquals(GOOD_TOKEN, s.settings.token)
        assertEquals(60, s.settings.retrySeconds)
        assertTrue(s.settings.kenBurns)
        assertEquals(Provisioning.Current("https://x.example.com", "1234"), provisioning.current())
    }

    @Test
    fun `a missing value keeps the device's and the same values change nothing`() = runBlocking {
        provisioning.set("https://x.example.com", GOOD_TOKEN)
        assertEquals(Provisioning.Result.Saved, provisioning.set("https://y.example.com", null))
        assertEquals(GOOD_TOKEN, repo.state.first().settings.token)
        assertEquals(Provisioning.Result.Unchanged, provisioning.set(null, GOOD_TOKEN))
    }

    @Test
    fun `bad values are rejected and nothing is saved`() = runBlocking {
        assertTrue(provisioning.set("ftp://x", GOOD_TOKEN) is Provisioning.Result.Rejected)
        assertTrue(provisioning.set("https://x.example.com", "short") is Provisioning.Result.Rejected)
        assertTrue(provisioning.set("https://x.example.com", null) is Provisioning.Result.Rejected)
        assertEquals("", repo.state.first().settings.serverUrl)
    }
}
