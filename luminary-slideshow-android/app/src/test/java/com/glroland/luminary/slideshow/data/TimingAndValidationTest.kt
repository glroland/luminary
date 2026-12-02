package com.glroland.luminary.slideshow.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TimingAndValidationTest {
    @Test
    fun `interval uses header, falls back to default, clamps to 5s`() {
        assertEquals(900, resolveDisplaySeconds(900, 60))
        assertEquals(60, resolveDisplaySeconds(null, 60))
        assertEquals(5, resolveDisplaySeconds(1, 60))
        assertEquals(5, resolveDisplaySeconds(-3, 60))
        assertEquals(5, resolveDisplaySeconds(null, 2))
    }

    @Test
    fun `error backoff doubles from 5s and caps at 5min`() {
        val b = Backoff.forErrors()
        val seq = List(8) { b.next() }
        assertEquals(listOf(5_000L, 10_000, 20_000, 40_000, 80_000, 160_000, 300_000, 300_000), seq)
        b.reset()
        assertEquals(5_000L, b.next())
    }

    @Test
    fun `throttle backoff doubles from 30s and caps at 10min`() {
        val b = Backoff.forThrottle()
        val seq = List(7) { b.next() }
        assertEquals(listOf(30_000L, 60_000, 120_000, 240_000, 480_000, 600_000, 600_000), seq)
    }

    @Test
    fun `url is trimmed and trailing slashes stripped`() {
        assertEquals(UrlCheck.Ok("https://a.example.com", false), checkServerUrl("  https://a.example.com// "))
        assertEquals(UrlCheck.Ok("http://192.168.1.5:8080", true), checkServerUrl("http://192.168.1.5:8080/"))
        assertTrue(checkServerUrl("ftp://x") is UrlCheck.Bad)
        assertTrue(checkServerUrl("example.com") is UrlCheck.Bad)
        assertTrue(checkServerUrl("") is UrlCheck.Bad)
        assertTrue(checkServerUrl("https://x.com/?token=abc") is UrlCheck.Bad)
    }

    @Test
    fun `token validation`() {
        assertNull(checkToken("abcDEF123_-abcDEF"))
        assertNull(checkToken("  abcDEF123_-abcDEF  "))
        assertNotNull(checkToken("short"))
        assertNotNull(checkToken("has space in it 12345"))
        assertNotNull(checkToken("a".repeat(129)))
        assertNull(checkToken("a".repeat(128)))
    }

    @Test
    fun `number fields`() {
        assertNull(checkInterval("900"))
        assertNotNull(checkInterval("4"))
        assertNotNull(checkInterval(""))
        assertNull(checkMaxDimension("2560"))
        assertNotNull(checkMaxDimension("10"))
    }

    @Test
    fun `test connection messages`() {
        assertEquals(
            "OK: image received, 15 min interval",
            describeTestResult(FetchResult.Image(byteArrayOf(1), null, "p", 900), 60),
        )
        assertEquals("Album is empty", describeTestResult(FetchResult.Empty(60), 60))
        assertEquals("Token rejected", describeTestResult(FetchResult.Unauthorized, 60))
        assertTrue(describeTestResult(FetchResult.Throttled(null), 60).startsWith("Throttled"))
        assertEquals(
            "Can't reach server",
            describeTestResult(FetchResult.Failure(FailureKind.Network, "boom"), 60),
        )
    }
}
