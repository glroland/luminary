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
        assertEquals(MAX_DISPLAY_SECONDS, resolveDisplaySeconds(Int.MAX_VALUE, 60))
    }

    @Test
    fun `max image size stays within what the server accepts`() {
        assertNull(checkMaxDimension("8192"))
        assertNotNull(checkMaxDimension("8193"))
        val screen = PixelSize(2560, 1600)
        assertEquals(screen, requestImageSize(null, screen, ScreenOrientation.Auto))
        assertEquals(screen, requestImageSize(null, PixelSize(1600, 2560), ScreenOrientation.Landscape))
        assertEquals(PixelSize(1600, 2560), requestImageSize(null, screen, ScreenOrientation.Portrait))
        assertEquals(PixelSize(1024, 1024), requestImageSize(1024, screen, ScreenOrientation.Portrait))
        assertEquals(
            PixelSize(MAX_MAX_DIMENSION, MIN_MAX_DIMENSION),
            requestImageSize(null, PixelSize(10_000, 0), ScreenOrientation.Auto),
        )
    }

    @Test
    fun `retry interval is validated`() {
        assertNull(checkRetry("300"))
        assertNull(checkRetry("5"))
        assertNotNull(checkRetry("4"))
        assertNotNull(checkRetry(""))
        assertNotNull(checkRetry("86401"))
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
    fun `display link splits into server url and token`() {
        val token = "abcDEF123_-abcDEF"
        assertEquals(
            DisplayLink("https://a.example.com", token),
            parseDisplayLink(" https://a.example.com/display#token=$token\n"),
        )
        assertEquals(
            DisplayLink("http://192.168.1.5:8080/photos", token),
            parseDisplayLink("http://192.168.1.5:8080/photos/display/#token=$token"),
        )
        assertNull(parseDisplayLink("https://a.example.com"))
        assertNull(parseDisplayLink("https://a.example.com/display#token=short"))
        assertNull(parseDisplayLink("a.example.com/display#token=$token"))
        assertNull(parseDisplayLink("https://a.example.com/other#token=$token"))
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
        assertEquals("Host name not found", testFailureDetail(FetchResult.Failure(FailureKind.Network, "x", detail = "Host name not found")))
        assertNull(testFailureDetail(FetchResult.Empty(60)))
    }
}
