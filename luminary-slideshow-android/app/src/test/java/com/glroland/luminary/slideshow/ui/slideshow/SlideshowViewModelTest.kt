package com.glroland.luminary.slideshow.ui.slideshow

import com.glroland.luminary.slideshow.data.FailureKind
import com.glroland.luminary.slideshow.data.FakeCipher
import com.glroland.luminary.slideshow.data.FetchResult
import com.glroland.luminary.slideshow.data.GOOD_TOKEN
import com.glroland.luminary.slideshow.data.MemoryStore
import com.glroland.luminary.slideshow.data.PixelSize
import com.glroland.luminary.slideshow.data.Settings
import com.glroland.luminary.slideshow.data.SettingsRepository
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class SlideshowViewModelTest {
    private val dispatcher = StandardTestDispatcher()
    private val store = MemoryStore()
    private val repo = SettingsRepository(store, FakeCipher(), dispatcher)
    private val network = MutableStateFlow(0L)

    /** Each call takes the next scripted result (the last one repeats); a throwable is thrown. */
    private val script = ArrayDeque<Any>()
    private val calls = mutableListOf<String>()

    @Before fun setUp() = Dispatchers.setMain(dispatcher)
    @After fun tearDown() = Dispatchers.resetMain()

    private fun vm() = SlideshowViewModel(
        repo,
        { url, _, _, _ ->
            calls += url
            val next = if (script.size > 1) script.removeFirst() else script.first()
            if (next is Throwable) throw next
            next as FetchResult
        },
        screenSize = { PixelSize(1920, 1080) },
        decode = { _, _ -> null },
        clock = { dispatcher.scheduler.currentTime },
        networkChanges = network,
        decodeDispatcher = dispatcher,
    )

    private suspend fun save(url: String = "https://a.example.com", retrySeconds: Int = 5) =
        repo.save(Settings(serverUrl = url, token = GOOD_TOKEN, retrySeconds = retrySeconds))

    private fun TestScope.start(vm: SlideshowViewModel) = backgroundScope.launch { vm.runLoop() }

    @Test
    fun `a 401 keeps being rechecked instead of stopping`() = runTest(dispatcher) {
        save()
        script += FetchResult.Unauthorized
        script += FetchResult.Empty(60)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        assertEquals(SlideshowUiState.Unauthorized, vm.state.value)
        assertEquals(1, calls.size)

        testScheduler.advanceTimeBy(SlideshowViewModel.MIN_UNAUTHORIZED_RETRY_MS + 1)
        assertEquals(2, calls.size)
        assertEquals(SlideshowUiState.Empty, vm.state.value)
    }

    @Test
    fun `after a network failure the network coming back triggers an early retry`() = runTest(dispatcher) {
        save(retrySeconds = 300)
        script += FetchResult.Failure(FailureKind.Network, "Can't reach the server", detail = "Host name not found")
        script += FetchResult.Empty(60)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        assertTrue(vm.state.value is SlideshowUiState.Problem)
        assertEquals("Host name not found", (vm.state.value as SlideshowUiState.Problem).detail)
        assertNotNull(vm.offlineReason.value)

        testScheduler.advanceTimeBy(1_000)
        assertEquals(1, calls.size)
        network.value = 1 // Wi-Fi is back
        testScheduler.advanceTimeBy(4_001) // not before the quick retry that was due at 5 s anyway
        assertEquals(2, calls.size)
        assertEquals(SlideshowUiState.Empty, vm.state.value)
        assertNull(vm.offlineReason.value)
    }

    @Test
    fun `with no photo yet retries start quickly and back off to the retry interval`() = runTest(dispatcher) {
        save(retrySeconds = 30)
        script += FetchResult.Failure(FailureKind.Network, "x")
        start(vm())
        testScheduler.runCurrent()
        testScheduler.advanceTimeBy(1)
        // Now 1 ms after the first call; each step stays 1 ms after the latest one.
        listOf(5_000L, 10_000L, 20_000L, 30_000L, 30_000L).forEachIndexed { i, wait ->
            testScheduler.advanceTimeBy(wait - 1)
            assertEquals(i + 1, calls.size)
            testScheduler.advanceTimeBy(1)
            assertEquals(i + 2, calls.size)
        }
    }

    @Test
    fun `during a long wait the network coming back triggers an early retry`() = runTest(dispatcher) {
        save(retrySeconds = 300)
        script += FetchResult.Failure(FailureKind.Network, "x")
        start(vm())
        testScheduler.advanceTimeBy(315_001) // failures at 0, 5, 15, 35, 75, 155, 315 s; now waiting 300 s
        assertEquals(7, calls.size)
        testScheduler.advanceTimeBy(20_000)
        network.value = 1
        testScheduler.advanceTimeBy(SlideshowViewModel.NETWORK_SETTLE_MS + 1)
        assertEquals(8, calls.size)
    }

    @Test
    fun `with a photo up a failure waits the whole retry interval`() {
        assertEquals(300_000L, SlideshowViewModel.retryDelayMs(true, 1, 300_000))
        assertEquals(5_000L, SlideshowViewModel.retryDelayMs(false, 1, 300_000))
        assertEquals(300_000L, SlideshowViewModel.retryDelayMs(false, 1_000, 300_000))
        assertEquals(5_000L, SlideshowViewModel.retryDelayMs(false, 4, 5_000))
    }

    @Test
    fun `first launch asks for setup and starts once settings are saved`() = runTest(dispatcher) {
        script += FetchResult.Empty(60)
        val vm = vm()
        var setupRequested = false
        backgroundScope.launch { vm.setupRequests.first(); setupRequested = true }
        start(vm)
        testScheduler.runCurrent()
        assertEquals(SlideshowUiState.NotConfigured, vm.state.value)
        assertTrue(setupRequested)
        assertEquals(0, calls.size)

        save()
        testScheduler.runCurrent()
        assertEquals(1, calls.size)
    }

    @Test
    fun `an unexpected exception doesn't end the loop`() = runTest(dispatcher) {
        save()
        script += IllegalStateException("boom")
        script += FetchResult.Empty(60)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        assertTrue(vm.state.value is SlideshowUiState.Problem)

        testScheduler.advanceTimeBy(SlideshowViewModel.RESTART_MS + 1)
        assertEquals(2, calls.size)
        assertEquals(SlideshowUiState.Empty, vm.state.value)
    }

    @Test
    fun `a settings change applies to the next load`() = runTest(dispatcher) {
        save(url = "https://a.example.com")
        script += FetchResult.Failure(FailureKind.Server, "Server error (HTTP 500)")
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        save(url = "https://b.example.com")
        testScheduler.advanceTimeBy(5_001)
        assertEquals(listOf("https://a.example.com", "https://b.example.com"), calls)
    }

    @Test
    fun `asking for the next image cuts a wait short, once`() = runTest(dispatcher) {
        save()
        script += FetchResult.Empty(600)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        vm.requestNext()
        testScheduler.runCurrent()
        assertEquals(2, calls.size)
        testScheduler.advanceTimeBy(599_000)
        assertEquals(2, calls.size)
    }

    @Test
    fun `asking for the next image retries a network failure at once`() = runTest(dispatcher) {
        save(retrySeconds = 300)
        script += FetchResult.Failure(FailureKind.Network, "x")
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        vm.requestNext()
        testScheduler.runCurrent()
        assertEquals(2, calls.size)
        testScheduler.advanceTimeBy(4_000) // the failed answer doesn't trigger yet another try
        assertEquals(2, calls.size)
    }

    @Test
    fun `asking for the next image doesn't override a throttle`() = runTest(dispatcher) {
        save()
        script += FetchResult.Throttled(120)
        script += FetchResult.Empty(600)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        vm.requestNext()
        testScheduler.advanceTimeBy(119_000)
        assertEquals(1, calls.size)
        testScheduler.advanceTimeBy(1_001)
        assertEquals(2, calls.size)
        testScheduler.advanceTimeBy(500_000)
        assertEquals(2, calls.size)
    }

    @Test
    fun `an undecodable image is retried`() = runTest(dispatcher) {
        save()
        script += FetchResult.Image(byteArrayOf(1, 2, 3), "text/html", "p1", 60)
        val vm = vm()
        start(vm)
        testScheduler.runCurrent()
        assertTrue(vm.state.value is SlideshowUiState.Problem)
        testScheduler.advanceTimeBy(5_001)
        assertEquals(2, calls.size)
    }
}
