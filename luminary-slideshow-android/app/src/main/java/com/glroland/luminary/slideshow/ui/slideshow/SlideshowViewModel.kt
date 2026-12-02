package com.glroland.luminary.slideshow.ui.slideshow

import android.graphics.Bitmap
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.glroland.luminary.slideshow.LuminarySlideshowApp
import com.glroland.luminary.slideshow.data.FailureKind
import com.glroland.luminary.slideshow.data.FetchResult
import com.glroland.luminary.slideshow.data.LuminaryApi
import com.glroland.luminary.slideshow.data.SettingsRepository
import com.glroland.luminary.slideshow.data.DEFAULT_TRANSITION_MS
import com.glroland.luminary.slideshow.data.TransitionStyle
import com.glroland.luminary.slideshow.data.resolveDisplaySeconds
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.withContext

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

    /** Nothing to show yet and the server can't be reached / is throttling. */
    data class Problem(val message: String) : SlideshowUiState
    data class Showing(val slide: Slide) : SlideshowUiState
}

class SlideshowViewModel(
    private val settingsRepository: SettingsRepository,
    private val api: LuminaryApi,
    private val screenMaxPx: Int,
    private val decode: (ByteArray, Int) -> Bitmap? = ImageDecoding::decode,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
) : ViewModel() {

    private val _state = MutableStateFlow<SlideshowUiState>(SlideshowUiState.Loading)
    val state: StateFlow<SlideshowUiState> = _state.asStateFlow()

    val keepScreenOn: StateFlow<Boolean> = settingsRepository.settings
        .map { it.keepScreenOn }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), true)

    /** Transition choices for the screen; live, so a change in Settings applies on return. */
    val display: StateFlow<DisplaySettings> = settingsRepository.settings
        .map { DisplaySettings(it.transitionMillis, it.kenBurns) }
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), DisplaySettings())

    private val _offline = MutableStateFlow(false)

    /** True while the server can't be reached (or is throttling); the current photo stays up meanwhile. */
    val offline: StateFlow<Boolean> = _offline.asStateFlow()

    private var loadedFor: String? = null
    private var currentPhotoId: String? = null
    private var setupPrompted = false

    private val _splashDone = MutableStateFlow(false)

    /** False for the first [SPLASH_MS] after launch; the loop runs underneath the logo. Survives rotation. */
    val splashDone: StateFlow<Boolean> = _splashDone.asStateFlow()

    suspend fun runSplash() {
        if (_splashDone.value) return
        delay(SPLASH_MS)
        _splashDone.value = true
    }

    /** True once per ViewModel: the screen sends a first-time user straight to Settings. */
    fun consumeSetupPrompt(): Boolean = !setupPrompted.also { setupPrompted = true }

    private class Pending(val slide: Slide, val seconds: Int)

    /**
     * The slideshow loop. Runs until cancelled (the screen runs it under `repeatOnLifecycle(STARTED)`)
     * or until the token is rejected. Every start fetches afresh and keeps whatever is on screen
     * until the new image is ready; the ViewModel outlives configuration changes.
     */
    suspend fun runLoop() {
        val settings = settingsRepository.settings.first()
        if (!settings.isConfigured) {
            _state.value = SlideshowUiState.NotConfigured
            return
        }
        val key = settings.serverUrl + "\u0000" + settings.token
        if (key != loadedFor) {
            loadedFor = key
            currentPhotoId = null
            _state.value = SlideshowUiState.Loading
        } else if (_state.value !is SlideshowUiState.Showing) {
            _state.value = SlideshowUiState.Loading
        }
        val maxDimension = settings.maxDimension ?: screenMaxPx
        val retryMs = settings.retrySeconds * 1000L

        var pending: Pending? = null
        var deadline = clock() // when the current slide's time is up (now = fetch straight away)
        var fetchAt = deadline

        while (true) {
            if (pending == null) {
                delayUntil(fetchAt)
                when (val r = api.fetchImage(settings.serverUrl, settings.token, currentPhotoId, maxDimension)) {
                    is FetchResult.Image -> {
                        val bitmap = withContext(Dispatchers.Default) { decode(r.bytes, screenMaxPx) }
                        if (bitmap == null) {
                            reportProblem("Couldn't decode the image")
                            fetchAt = clock() + retryMs
                        } else {
                            _offline.value = false
                            pending = Pending(
                                Slide(
                                    bitmap,
                                    r.photoId,
                                    resolveDisplaySeconds(r.displaySeconds, settings.defaultIntervalSeconds),
                                    r.transition ?: TransitionStyle.Fade,
                                ),
                                resolveDisplaySeconds(r.displaySeconds, settings.defaultIntervalSeconds),
                            )
                        }
                    }
                    is FetchResult.Empty -> {
                        _offline.value = false
                        delayUntil(deadline)
                        currentPhotoId = null
                        _state.value = SlideshowUiState.Empty
                        delay(resolveDisplaySeconds(r.displaySeconds, settings.defaultIntervalSeconds) * 1000L)
                        deadline = clock()
                        fetchAt = deadline
                    }
                    FetchResult.Unauthorized -> {
                        currentPhotoId = null
                        _state.value = SlideshowUiState.Unauthorized
                        return
                    }
                    is FetchResult.Throttled -> {
                        reportProblem("Throttled by the server, retrying")
                        val wait = r.retryAfterSeconds?.coerceAtMost(MAX_RETRY_AFTER_SECONDS)?.times(1000L)
                            ?: retryMs
                        fetchAt = clock() + wait
                    }
                    is FetchResult.Failure -> {
                        reportProblem(
                            if (r.kind == FailureKind.Network) "Can't reach the server, retrying" else r.message
                        )
                        fetchAt = clock() + retryMs
                    }
                }
                continue
            }

            // A next image is ready: hold it until the current one's time is up, then swap.
            delayUntil(deadline)
            val next: Pending = pending
            pending = null
            currentPhotoId = next.slide.photoId
            _state.value = SlideshowUiState.Showing(next.slide)
            deadline = clock() + next.seconds * 1000L
            fetchAt = maxOf(clock(), deadline - PRELOAD_MS)
        }
    }

    /** Errors never replace a good image; they only describe why there isn't one yet. */
    private fun reportProblem(message: String) {
        _offline.value = true
        if (_state.value !is SlideshowUiState.Showing) {
            _state.value = SlideshowUiState.Problem(message)
        }
    }

    private suspend fun delayUntil(timeMs: Long) {
        val wait = timeMs - clock()
        if (wait > 0) delay(wait)
    }

    companion object {
        const val PRELOAD_MS = 20_000L
        const val MAX_RETRY_AFTER_SECONDS = 3600

        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer {
                val app = this[ViewModelProvider.AndroidViewModelFactory.APPLICATION_KEY] as LuminarySlideshowApp
                val m = app.resources.displayMetrics
                SlideshowViewModel(
                    app.settingsRepository,
                    app.api,
                    maxOf(m.widthPixels, m.heightPixels),
                )
            }
        }
    }
}
