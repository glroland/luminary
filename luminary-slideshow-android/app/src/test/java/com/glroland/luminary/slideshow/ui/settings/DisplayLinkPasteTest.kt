package com.glroland.luminary.slideshow.ui.settings

import org.junit.Assert.assertEquals
import org.junit.Test

class DisplayLinkPasteTest {
    private val token = "abcDEF123_-abcDEF"
    private val link = "https://a.example.com/display#token=$token"
    private val filled = SettingsForm(url = "https://a.example.com", token = token)

    @Test
    fun `pasting a link into either field fills both`() {
        val before = SettingsForm(url = "https://old.example.com/a/much/longer/address/than/the/link", token = "old")
        assertEquals(filled, fillFromDisplayLink(before, before.copy(url = link)))
        assertEquals(filled, fillFromDisplayLink(before, before.copy(token = link)))
    }

    @Test
    fun `a link typed by hand is not cut off mid-token`() {
        val before = SettingsForm(url = link)
        val after = SettingsForm(url = link + "x")
        assertEquals(after, fillFromDisplayLink(before, after))
    }

    @Test
    fun `ordinary edits are left alone`() {
        val after = SettingsForm(url = "https://a.example.com", token = "abc")
        assertEquals(after, fillFromDisplayLink(SettingsForm(), after))
    }
}
