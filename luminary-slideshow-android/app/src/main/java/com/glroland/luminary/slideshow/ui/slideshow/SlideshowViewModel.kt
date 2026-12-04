package com.glroland.luminary.slideshow.ui.slideshow

import android.graphics.Bitmap
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.glroland.luminary.slideshow.LuminarySlideshowApp
import com.glroland.luminary.slideshow.data.DEFAULT_TRANSITION_MS
import com.glroland.luminary.slideshow.data.FailureKind
import com.glroland.luminary.slideshow.data.FetchResult
import com.glroland.luminary.slideshow.data.LuminaryApi
import com.glroland.luminary.slideshow.data.SettingsRepository
import com.glroland.luminary.slideshow.data.SettingsState
import com.glroland.luminary.slideshow.data.TransitionStyle
import com.glroland.luminary.slideshow.data.PixelSize
import com.glroland.luminary.slideshow.data.requestImageSize
import com.glroland.luminary.slideshow.ui.screenSize
import com.glroland.luminary.slideshow.data.resolveDisplaySeconds
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Identity-compared on purpose: every new slide crossfades, even a repeat of the same photo. */
class Slide(
    val bitmap: Bitmap,
    val photoId: String?,
    val displaySeconds: Int = 0,
    /** From the album (`X-Luminary-Transition`); Fade when the server didn't say. */
    val transition: TransitionStyle = TransitionStyle.Fade,
)

data class DisplaySettings(
    val millis: Int = DEFAULT_TRANSITION_MS,
    val kenBurns: Boolean = false,
)

sealed interface SlideshowUiState {
    data object Loading : SlideshowUiState
    data object NotConfigured : SlideshowUiState
    data object Empty : SlideshowUiState
    data object Unauthorized : SlideshowUiState

    /** Nothing to show yet and the server can't be reached / is throttling. [detail] is the underlying reason. */
    data class Problem(val message: String, val detail: String? = null) : SlideshowUiState
    data class Showing(val slide: Slide) : SlideshowUiState
}

class SlideshowViewModel(
    private val settingsRepository: SettingsRepository,
    /** [LuminaryApi.fetchImage]: (baseUrl, token, exclude, maxSize). */
    private val fetchImage: suspend (String, String, String?, PixelSize?) -> FetchResult,
    /** The screen's current resolution; read before every fetch. */
    private val screenSize: () -> PixelSize,
    private val decode: (ByteArray, Int) -> Bitmap? = ImageDecoding::decode,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    /** Bumps whenever a network becomes usable (see NetworkMonitor); cuts a post-network-failure wait short. */
    private val networkChanges: StateFlow<Long> = MutableStateFlow(0L),
    private val decodeDispatcher: CoroutineDispatcher = Dispatchers.Default,
) : ViewModel() {

    private val _state = MutableStateFlow<SlideshowUiState>(SlideshowUiState.Loading)
    val state: StateFlow<SlideshowUiState> = _state.asStateFlow()

    val keepScreenOn: StateFlow<Boolean> = settingsRepository.state
        .map { it.settings.keepScreenOn }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), true)

    /** Transition choices for the screen; live, so a change in Settings applies on return. */
    val display: StateFlow<DisplaySettings> = settingsRepository.state
        .map { DisplaySettings(it.settings.transitionMillis, it.settings.kenBurns) }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), DisplaySettings())

    private val _offlineReason = MutableStateFlow<String?>(null)

    /**
     * Non-null while the last attempt failed (server unreachable, throttling, bad image...): why, in plain
     * words. The current photo stays up meanwhile.
     */
    val offlineReason: StateFlow<String?> = _offlineReason.asStateFlow()

    private val _setupRequests = Channel<Unit>(Channel.CONFLATED)

    /** Emits when Settings must be completed before anything can be shown (first launch, damaged settings...). */
    val setupRequests: Flow<Unit> = _setupRequests.receiveAsFlow()

    /** Counts [requestNext] calls; the loop compares it with what it has already answered. */
    private val nextRequests = MutableStateFlow(0L)

    /** The user wants another photo now: cuts the current wait short (but never a server's throttle). */
    fun requestNext() {
        nextRequests.value++
    }

    private var loadedFor: String? = null
    private var currentPhotoId: String? = null

    private val _splashDone = MutableStateFlow(false)

    /** False for the first [SPLASH_MS] after launch; the loop runs underneath the logo. Survives rotation. */
    val splashDone: StateFlow<Boolean> = _splashDone.asStateFlow()

    suspend fun runSplash() {
        if (_splashDone.value) return
        delay(SPLASH_MS)
        _splashDone.value = true
    }

    private class Pending(val slide: Slide, val seconds: Int)

    /**
     * The slideshow loop. Runs until cancelled (the screen runs it under `repeatOnLifecycle(STARTED)`);
     * it never gives up on its own. Anything unexpected is logged, shown, and the loop starts over after
     * [RESTART_MS]. Every start fetches afresh and keeps whatever is on screen until the new image is
     * ready; the ViewModel outlives configuration changes.
     */
    suspend fun runLoop() {
        while (true) {
            try {
                loop()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                recoverFrom(e)
            } catch (e: OutOfMemoryError) {
                recoverFrom(e)
            }
        }
    }

    private suspend fun recoverFrom(e: Throwable) {
        Log.e(TAG, "Slideshow loop failed; starting over", e)
        reportProblem("Something went wrong, retrying", e.toString())
        delay(RESTART_MS)
    }

    private suspend fun loop() {
        if (_state.value !is SlideshowUiState.Showing) _state.value = SlideshowUiState.Loading

        var pending: Pending? = null
        var deadline = clock() // when the current slide's time is up (now = fetch straight away)
        var fetchAt = deadline
        var wakeOnNetwork = false
        var failures = 0 // in a row; drives the quick retries while there's no photo yet
        var networkSeen = networkChanges.value
        var nextSeen = nextRequests.value // requests made before this start are moot: it fetches anyway
        var throttled = false

        while (true) {
            if (pending == null) {
                // A throttled wait is the server's to decide, so the user can't cut it short.
                if (throttled) delayUntil(fetchAt) else waitToFetch(fetchAt, wakeOnNetwork, networkSeen, nextSeen)
                if (throttled) nextSeen = nextRequests.value
                throttled = false
                wakeOnNetwork = false
                // Asked for another photo: the current one's time is up.
                if (nextRequests.value != nextSeen) deadline = minOf(deadline, clock())

                // Read afresh every time, so a settings change applies to the very next load.
                val settings = when (val s = settingsRepository.state.first()) {
                    is SettingsState.Ready -> s.settings
                    is SettingsState.NeedsSetup -> {
                        loadedFor = null
                        currentPhotoId = null
                        _offlineReason.value = null
                        _state.value = SlideshowUiState.NotConfigured
                        _setupRequests.trySend(Unit)
                        settingsRepository.state.first { it is SettingsState.Ready } // i.e. until saved
                        _state.value = SlideshowUiState.Loading
                        deadline = clock()
                        fetchAt = deadline
                        continue
                    }
                    is SettingsState.Unavailable -> {
                        reportProblem("Can't read the saved settings, retrying", s.reason)
                        fetchAt = clock() + SettingsRepository.RETRY_MS
                        continue
                    }
                }

                val key = settings.serverUrl + "\u0000" + settings.token
                if (key != loadedFor) {
                    // Another server or album: nothing on screen belongs to it.
                    if (loadedFor != null) _state.value = SlideshowUiState.Loading
                    loadedFor = key
                    currentPhotoId = null
                    failures = 0
                }
                val screen = screenSize()
                val maxSize = requestImageSize(settings.maxDimension, screen, settings.orientation)
                val retryMs = settings.retrySeconds * 1000L

                networkSeen = networkChanges.value
                when (val r = fetchImage(settings.serverUrl, settings.token, currentPhotoId, maxSize)) {
                    is FetchResult.Image -> {
                        val bitmap = withContext(decodeDispatcher) { decode(r.bytes, screen.longSide) }
                        if (bitmap == null) {
                            val detail = "Content-Type: ${r.contentType ?: "none"}, ${r.bytes.size} bytes"
                            reportProblem("Couldn't decode the image, retrying", detail)
                            nextSeen = nextRequests.value // this attempt was the answer to any request
                            val wait = nextRetry(++failures, retryMs)
                            Log.w(TAG, "Couldn't decode the image ($detail); next try in ${wait / 1000} s")
                            fetchAt = clock() + wait
                        } else {
                            failures = 0
                            _offlineReason.value = null
                            val seconds = resolveDisplaySeconds(r.displaySeconds, settings.defaultIntervalSeconds)
                            pending = Pending(
                                Slide(bitmap, r.photoId, seconds, r.transition ?: TransitionStyle.Fade),
                                seconds,
                            )
                        }
                    }
                    is FetchResult.Empty -> {
                        failures = 0
                        _offlineReason.value = null
                        delayUntilOrNext(deadline, nextSeen)
                        nextSeen = nextRequests.value
                        currentPhotoId = null
                        _state.value = SlideshowUiState.Empty
                        deadline = clock()
                        fetchAt = deadline + resolveDisplaySeconds(r.displaySeconds, settings.defaultIntervalSeconds) * 1000L
                    }
                    FetchResult.Unauthorized -> {
                        // Keep checking: a 401 can be temporary (a proxy in front of the server, a restore).
                        failures = 0
                        nextSeen = nextRequests.value
                        _offlineReason.value = null
                        currentPhotoId = null
                        _state.value = SlideshowUiState.Unauthorized
                        deadline = clock()
                        fetchAt = deadline + maxOf(retryMs, MIN_UNAUTHORIZED_RETRY_MS)
                    }
                    is FetchResult.Throttled -> {
                        reportProblem("Throttled by the server, retrying", r.retryAfterSeconds?.let { "Retry-After: $it s" })
                        val wait = r.retryAfterSeconds?.coerceAtMost(MAX_RETRY_AFTER_SECONDS)?.times(1000L)
                            ?: retryMs
                        fetchAt = clock() + wait
                        nextSeen = nextRequests.value
                        throttled = true
                    }
                    is FetchResult.Failure -> {
                        nextSeen = nextRequests.value
                        reportProblem(
                            if (r.kind == FailureKind.Network) "Can't reach the server, retrying" else r.message,
                            r.detail,
                        )
                        val wait = nextRetry(++failures, retryMs)
                        Log.w(TAG, "No photo from the server; next try in ${wait / 1000} s")
                        fetchAt = clock() + wait
                        wakeOnNetwork = r.kind != FailureKind.BadResponse
                    }
                }
                continue
            }

            // A next image is ready: hold it until the current one's time is up (or it's asked for), then swap.
            delayUntilOrNext(deadline, nextSeen)
            nextSeen = nextRequests.value
            val next: Pending = pending
            pending = null
            currentPhotoId = next.slide.photoId
            _state.value = SlideshowUiState.Showing(next.slide)
            deadline = clock() + next.seconds * 1000L
            fetchAt = maxOf(clock(), deadline - PRELOAD_MS)
        }
    }

    /** How long to wait after the [failures]th failure in a row; call after [reportProblem]. */
    private fun nextRetry(failures: Int, retryMs: Long): Long =
        retryDelayMs(_state.value is SlideshowUiState.Showing, failures, retryMs)

    /** Errors never replace a good image; they only describe why there isn't one yet. */
    private fun reportProblem(message: String, detail: String?) {
        _offlineReason.value = detail?.let { "$message: $it" } ?: message
        if (_state.value !is SlideshowUiState.Showing) {
            _state.value = SlideshowUiState.Problem(message, detail)
        }
    }

    /** Waits until [timeMs], or until [requestNext] is called after [nextSeen]. */
    private suspend fun delayUntilOrNext(timeMs: Long, nextSeen: Long) {
        val wait = timeMs - clock()
        if (wait > 0) withTimeoutOrNull(wait) { nextRequests.first { it != nextSeen } }
    }

    /**
     * Waits until [fetchAt] (or a [requestNext] after [nextSeen]), or, after a network/server failure, until a network has (re)appeared since
     * [networkSeen], then a short settle so DNS/DHCP are ready, never sooner than [MIN_NETWORK_RETRY_MS]
     * after the failed attempt.
     */
    private suspend fun waitToFetch(fetchAt: Long, wakeOnNetwork: Boolean, networkSeen: Long, nextSeen: Long) {
        if (!wakeOnNetwork) {
            delayUntilOrNext(fetchAt, nextSeen)
            return
        }
        val failedAt = clock()
        val woke = withTimeoutOrNull((fetchAt - clock()).coerceAtLeast(0)) {
            merge(networkChanges.filter { it != networkSeen }, nextRequests.filter { it != nextSeen }).first()
        } != null
        if (woke && nextRequests.value == nextSeen) {
            delayUntilOrNext(
                minOf(fetchAt, maxOf(clock() + NETWORK_SETTLE_MS, failedAt + MIN_NETWORK_RETRY_MS)),
                nextSeen,
            )
        } else if (!woke) {
            delayUntilOrNext(fetchAt, nextSeen)
        }
    }

    private suspend fun delayUntil(timeMs: Long) {
        val wait = timeMs - clock()
        if (wait > 0) delay(wait)
    }

    companion object {
        private const val TAG = "Slideshow"
        const val PRELOAD_MS = 20_000L
        const val MAX_RETRY_AFTER_SECONDS = 3600
        const val RESTART_MS = 30_000L
        const val MIN_UNAUTHORIZED_RETRY_MS = 60_000L
        const val NETWORK_SETTLE_MS = 3_000L
        const val MIN_NETWORK_RETRY_MS = 10_000L
        const val FIRST_RETRY_MS = 5_000L

        /**
         * With a photo up, a failure waits the whole [retryMs]. With nothing to show yet (e.g. the network
         * isn't ready just after boot) it retries after 5, 10, 20, 40... s, never longer than [retryMs].
         */
        fun retryDelayMs(hasPhoto: Boolean, failures: Int, retryMs: Long): Long =
            if (hasPhoto) retryMs
            else minOf(retryMs, FIRST_RETRY_MS shl (failures - 1).coerceIn(0, 20))

        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer {
                val app = this[ViewModelProvider.AndroidViewModelFactory.APPLICATION_KEY] as LuminarySlideshowApp
                SlideshowViewModel(
                    app.settingsRepository,
                    app.api::fetchImage,
                    { app.screenSize() },
                    networkChanges = app.networkMonitor.changes,
                )
            }
        }
    }
}
