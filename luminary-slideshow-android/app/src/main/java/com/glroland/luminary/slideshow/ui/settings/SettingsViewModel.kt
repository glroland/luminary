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
import com.glroland.luminary.slideshow.data.Settings
import com.glroland.luminary.slideshow.data.SettingsRepository
import com.glroland.luminary.slideshow.data.DEFAULT_TRANSITION_MS
import com.glroland.luminary.slideshow.data.TransitionStyle
import com.glroland.luminary.slideshow.data.UrlCheck
import com.glroland.luminary.slideshow.data.checkInterval
import com.glroland.luminary.slideshow.data.checkMaxDimension
import com.glroland.luminary.slideshow.data.checkRetry
import com.glroland.luminary.slideshow.data.checkServerUrl
import com.glroland.luminary.slideshow.data.checkToken
import com.glroland.luminary.slideshow.data.describeTestResult
import com.glroland.luminary.slideshow.data.isTestSuccess
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.first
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
    val transitionStyle: TransitionStyle = TransitionStyle.Fade,
    val transitionMillis: Int = DEFAULT_TRANSITION_MS,
    val kenBurns: Boolean = false,
)

data class FormErrors(
    val url: String? = null,
    val token: String? = null,
    val dimension: String? = null,
    val interval: String? = null,
    val retry: String? = null,
) {
    val any get() = url != null || token != null || dimension != null || interval != null || retry != null
}

data class TestOutcome(val text: String, val ok: Boolean)

class SettingsViewModel(
    private val repository: SettingsRepository,
    private val api: LuminaryApi,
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

    private var testJob: Job? = null

    init {
        viewModelScope.launch {
            val s = repository.settings.first()
            form = SettingsForm(
                url = s.serverUrl,
                token = s.token,
                autoDimension = s.maxDimension == null,
                dimension = s.maxDimension?.toString() ?: "",
                interval = s.defaultIntervalSeconds.toString(),
                keepScreenOn = s.keepScreenOn,
                retry = s.retrySeconds.toString(),
                transitionStyle = s.transitionStyle,
                transitionMillis = s.transitionMillis,
                kenBurns = s.kenBurns,
            )
            loaded = true
        }
    }

    fun update(change: (SettingsForm) -> SettingsForm) {
        form = change(form)
        testOutcome = null
    }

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
            transitionStyle = form.transitionStyle,
            transitionMillis = form.transitionMillis,
            kenBurns = form.kenBurns,
        )
    }

    fun save() {
        val s = toSettings()
        if (s == null) {
            showErrors = true
            return
        }
        viewModelScope.launch {
            repository.save(s)
            saved = true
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
        val dimension = if (form.autoDimension) null else form.dimension.trim().toInt()
        val defaultSeconds = form.interval.trim().toIntOrNull() ?: Settings.DEFAULT_INTERVAL_SECONDS
        testJob?.cancel()
        testing = true
        testOutcome = null
        testJob = viewModelScope.launch {
            try {
                val result = api.fetchImage(url, token, exclude = null, maxDimension = dimension)
                testOutcome = TestOutcome(describeTestResult(result, defaultSeconds), isTestSuccess(result))
            } finally {
                testing = false
            }
        }
    }

    companion object {
        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer {
                val app = this[ViewModelProvider.AndroidViewModelFactory.APPLICATION_KEY] as LuminarySlideshowApp
                SettingsViewModel(app.settingsRepository, app.api)
            }
        }
    }
}
