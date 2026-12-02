package com.glroland.luminary.slideshow.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test
import org.junit.Assert.assertNull

class TransitionsTest {
    @Test fun unknownNameFallsBackToFade() {
        assertEquals(TransitionStyle.Fade, TransitionStyle.fromName("nope"))
        assertEquals(TransitionStyle.Zoom, TransitionStyle.fromName("Zoom"))
    }

    @Test fun randomResolvesToConcreteAndIsStablePerSeed() {
        for (seed in -5..20) {
            val s = TransitionStyle.Random.resolve(seed)
            assertNotEquals(TransitionStyle.Random, s)
            assertEquals(s, TransitionStyle.Random.resolve(seed))
        }
        assertEquals(TransitionStyle.Slide, TransitionStyle.Slide.resolve(3))
    }

    @Test fun durationIsClamped() {
        assertEquals(MIN_TRANSITION_MS, clampTransitionMs(0))
        assertEquals(MAX_TRANSITION_MS, clampTransitionMs(99_999))
    }

    @Test fun headerValuesMapToStyles() {
        assertEquals(TransitionStyle.FadeThroughBlack, TransitionStyle.fromHeader("fade_through_black"))
        assertEquals(TransitionStyle.Random, TransitionStyle.fromHeader(" Random "))
        assertNull(TransitionStyle.fromHeader("spin"))
        assertNull(TransitionStyle.fromHeader(null))
    }
}
