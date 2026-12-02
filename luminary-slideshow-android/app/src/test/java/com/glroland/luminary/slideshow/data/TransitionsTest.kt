package com.glroland.luminary.slideshow.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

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
}
