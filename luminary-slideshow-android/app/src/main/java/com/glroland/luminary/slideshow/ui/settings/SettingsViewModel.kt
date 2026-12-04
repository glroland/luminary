package com.glroland.luminary.slideshow.ui.settings

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.glroland.luminary.slideshow.LuminarySlideshowApp
import com.glroland.luminary.slideshow.data.LuminaryApi
import com.glroland.luminary.slideshow.data.ScreenOrientation
import com.glroland.luminary.slideshow.data.Settings
import com.glroland.luminary.slideshow.data.SettingsRepository
import com.glroland.luminary.slideshow.data.SettingsState
import com.glroland.luminary.slideshow.data.PixelSize
import com.glroland.luminary.slideshow.data.requestImageSize
import com.glroland.luminary.slideshow.ui.screenSize
import com.glroland.luminary.slideshow.data.testFailureDetail
import com.glroland.luminary.slideshow.data.DEFAULT_TRANSITION_MS
import com.glroland.luminary.slideshow.data.UrlCheck
import com.glroland.luminary.slideshow.data.checkInterval
import com.glroland.luminary.slideshow.data.checkMaxDimension
import com.glroland.luminary.slideshow.data.checkRetry
import com.glroland.luminary.slideshow.data.checkServerUrl
import com.glroland.luminary.slideshow.data.checkToken
import com.glroland.luminary.slideshow.data.describeTestResult
import com.glroland.luminary.slideshow.data.isTestSuccess
import com.glroland.luminary.slideshow.data.parseDisplayLink
import android.util.Log
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** Unsaved edits, as typed. Discarded with the screen's ViewModel on Back/Cancel. */
data class SettingsForm(
    val url: String = "",
    val token: String = "",
    val autoDimension: Boolean = true,
    val dimension: String = "",
    val interval: String = Settings.DEFAULT_INTERVAL_SECONDS.toString(),
    val keepScreenOn: Boolean = true,
    val retry: String = Settings.DEFAULT_RETRY_SECONDS.toString(),
    val transitionMillis: Int = DEFAULT_TRANSITION_MS,
    val kenBurns: Boolean = false,
    val orientation: ScreenOrientation = ScreenOrientation.DEFAULT,
)

/**
 * A display link pasted into the URL or token field fills in both. Only when the link arrives in one
 * edit: one being typed out already had its `#token=` before, and isn't cut off mid-token.
 */
internal fun fillFromDisplayLink(before: SettingsForm, after: SettingsForm): SettingsForm {
    fun pasted(old: String, new: String) =
        if (new != old && "#token=" !in old) parseDisplayLink(new) else null
    val link = pasted(before.url, after.url) ?: pasted(before.token, after.token) ?: return after
    return after.copy(url = link.serverUrl, token = link.token)
}

data class FormErrors(
    val url: String? = null,
    val token: String? = null,
    val dimension: String? = null,
    val interval: String? = null,
    val retry: String? = null,
) {
    val any get() = url != null || token != null || dimension != null || interval != null || retry != null
}

/** [detail] is the underlying reason for a failure, shown at the bottom of the screen. */
data class TestOutcome(val text: String, val ok: Boolean, val detail: String? = null)

class SettingsViewModel(
    private val repository: SettingsRepository,
    private val api: LuminaryApi,
    private val screenSize: () -> PixelSize,
) : ViewModel() {

    var form by mutableStateOf(SettingsForm())
        private set
    var loaded by mutableStateOf(false)
        private set
    var showErrors by mutableStateOf(false)
        private set
    var testing by mutableStateOf(false)
        private set
    var testOutcome by mutableStateOf<TestOutcome?>(null)
        private set
    var saved by mutableStateOf(false)
        private set
    var saving by mutableStateOf(false)
        private set
    var saveError by mutableStateOf<String?>(null)
        private set

    /** True on a first launch or after damaged/unusable settings: no Cancel/Back until a valid Save. */
    var setupRequired by mutableStateOf(false)
        private set

    /** Why the settings need attention (damaged, unreadable...), shown at the top; null when all is well. */
    var notice by mutableStateOf<String?>(null)
        private set

    private var edited = false
    private var testJob: Job? = null

    init {
        // Keep following the saved state until the user edits anything, so a settings read that was
        // failing (e.g. the Keystore just after boot) fills the form in once it succeeds.
        viewModelScope.launch {
            repository.state.collect { state ->
                notice = when (state) {
                    is SettingsState.Ready -> null
                    is SettingsState.NeedsSetup -> state.reason
                    is SettingsState.Unavailable ->
                        "Can't read the saved settings right now (${state.reason}). Retrying; you can also enter them again and save."
                }
                setupRequired = state is SettingsState.NeedsSetup
                if (!edited) {
                    form = toForm(state.settings)
                    loaded = true
                }
            }
        }
    }

    private fun toForm(s: Settings) = SettingsForm(
                url = s.serverUrl,
                token = s.token,
                autoDimension = s.maxDimension == null,
                dimension = s.maxDimension?.toString() ?: "",
                interval = s.defaultIntervalSeconds.toString(),
                keepScreenOn = s.keepScreenOn,
                retry = s.retrySeconds.toString(),
                transitionMillis = s.transitionMillis,
                kenBurns = s.kenBurns,
                orientation = s.orientation,
            )

    fun update(change: (SettingsForm) -> SettingsForm) {
        edited = true
        form = fillFromDisplayLink(form, change(form))
        testOutcome = null
        saveError = null
    }

    /** Save is offered only once every value is valid. */
    val canSave: Boolean get() = loaded && !saving && !errors.any

    val errors: FormErrors
        get() = FormErrors(
            url = (checkServerUrl(form.url) as? UrlCheck.Bad)?.reason,
            token = checkToken(form.token),
            dimension = if (form.autoDimension) null else checkMaxDimension(form.dimension),
            interval = checkInterval(form.interval),
            retry = checkRetry(form.retry),
        )

    /** Plain http is allowed but warned about. */
    val urlIsInsecure: Boolean get() = (checkServerUrl(form.url) as? UrlCheck.Ok)?.insecure == true

    private fun toSettings(): Settings? {
        val e = errors
        if (e.any) return null
        return Settings(
            serverUrl = (checkServerUrl(form.url) as UrlCheck.Ok).url,
            token = form.token.trim(),
            maxDimension = if (form.autoDimension) null else form.dimension.trim().toInt(),
            defaultIntervalSeconds = form.interval.trim().toInt(),
            keepScreenOn = form.keepScreenOn,
            retrySeconds = form.retry.trim().toInt(),
            transitionMillis = form.transitionMillis,
            kenBurns = form.kenBurns,
            orientation = form.orientation,
        )
    }

    fun save() {
        val s = toSettings()
        if (s == null) {
            showErrors = true
            return
        }
        saving = true
        saveError = null
        viewModelScope.launch {
            try {
                repository.save(s)
                saved = true
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e("Settings", "Couldn't save settings", e)
                saveError = "Couldn't save: ${e.javaClass.simpleName}: ${e.message ?: "no detail"}"
            } finally {
                saving = false
            }
        }
    }

    /** One real request; touches nothing but this screen's own result line. */
    fun testConnection() {
        val e = errors
        if (e.url != null || e.token != null || e.dimension != null) {
            showErrors = true
            return
        }
        val url = (checkServerUrl(form.url) as UrlCheck.Ok).url
        val token = form.token.trim()
        // Same size the slideshow asks for, so the test doesn't download a full-size original.
        val fixed = if (form.autoDimension) null else form.dimension.trim().toInt()
        val size = requestImageSize(fixed, screenSize(), form.orientation)
        val defaultSeconds = form.interval.trim().toIntOrNull() ?: Settings.DEFAULT_INTERVAL_SECONDS
        testJob?.cancel()
        testing = true
        testOutcome = null
        testJob = viewModelScope.launch {
            try {
                val result = api.fetchImage(url, token, exclude = null, maxSize = size)
                testOutcome = TestOutcome(
                    describeTestResult(result, defaultSeconds),
                    isTestSuccess(result),
                    testFailureDetail(result),
                )
            } finally {
                testing = false
            }
        }
    }

    companion object {
        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer {
                val app = this[ViewModelProvider.AndroidViewModelFactory.APPLICATION_KEY] as LuminarySlideshowApp
                SettingsViewModel(app.settingsRepository, app.api, { app.screenSize() })
            }
        }
    }
}
