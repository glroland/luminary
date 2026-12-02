package com.glroland.luminary.slideshow.ui.slideshow

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.glroland.luminary.slideshow.ui.findMainActivity
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull

private const val LONG_PRESS_MS = 2_000L
private const val GEAR_VISIBLE_MS = 4_000L
private const val CROSSFADE_MS = 1_000

@Composable
fun SlideshowScreen(
    onOpenSettings: () -> Unit,
    viewModel: SlideshowViewModel = viewModel(factory = SlideshowViewModel.Factory),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val keepScreenOn by viewModel.keepScreenOn.collectAsStateWithLifecycle()
    val lifecycleOwner = LocalLifecycleOwner.current

    // Paused while backgrounded (or while Settings covers this screen); resumes with a fresh fetch.
    LaunchedEffect(lifecycleOwner, viewModel) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) { viewModel.runLoop() }
    }
    LaunchedEffect(state) {
        if (state is SlideshowUiState.NotConfigured && viewModel.consumeSetupPrompt()) onOpenSettings()
    }

    val activity = LocalContext.current.findMainActivity()
    DisposableEffect(activity) {
        activity?.setImmersiveMode(true)
        onDispose { activity?.setImmersiveMode(false) }
    }
    DisposableEffect(activity, keepScreenOn) {
        activity?.setKeepScreenOn(keepScreenOn)
        onDispose { activity?.setKeepScreenOn(false) }
    }

    var tapCount by remember { mutableIntStateOf(0) }
    var gearVisible by remember { mutableStateOf(false) }
    LaunchedEffect(tapCount) {
        if (tapCount > 0) {
            gearVisible = true
            delay(GEAR_VISIBLE_MS)
            gearVisible = false
        }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(Color.Black)
            .pointerInput(Unit) {
                awaitEachGesture {
                    awaitFirstDown()
                    var timedOut = true
                    val up = withTimeoutOrNull(LONG_PRESS_MS) {
                        waitForUpOrCancellation().also { timedOut = false }
                    }
                    if (timedOut) {
                        onOpenSettings()
                        waitForUpOrCancellation()
                    } else if (up != null) {
                        tapCount++
                    }
                }
            },
    ) {
        Crossfade(
            targetState = state,
            animationSpec = tween(CROSSFADE_MS),
            modifier = Modifier.fillMaxSize(),
            label = "slide",
        ) { s ->
            when (s) {
                is SlideshowUiState.Showing -> {
                    val image = remember(s.slide) { s.slide.bitmap.asImageBitmap() }
                    Image(
                        bitmap = image,
                        contentDescription = null,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxSize(),
                    )
                }
                SlideshowUiState.Loading -> Box(Modifier.fillMaxSize(), Alignment.Center) {
                    CircularProgressIndicator(color = Color.White.copy(alpha = 0.6f))
                }
                SlideshowUiState.Empty -> Message("Album is empty", null, onOpenSettings)
                SlideshowUiState.Unauthorized ->
                    Message("Token rejected. Open Settings", null, onOpenSettings)
                SlideshowUiState.NotConfigured ->
                    Message("Not configured yet", "Enter the server address and display token.", onOpenSettings)
                is SlideshowUiState.Problem -> Message(s.message, null, onOpenSettings)
            }
        }

        AnimatedVisibility(
            visible = gearVisible,
            enter = fadeIn(),
            exit = fadeOut(tween(600)),
            modifier = Modifier.align(Alignment.TopEnd).padding(16.dp),
        ) {
            IconButton(
                onClick = onOpenSettings,
                modifier = Modifier.clip(CircleShape).background(Color.Black.copy(alpha = 0.45f)),
            ) {
                Icon(Icons.Default.Settings, contentDescription = "Settings", tint = Color.White.copy(alpha = 0.8f))
            }
        }
    }
}

@Composable
private fun Message(title: String, detail: String?, onOpenSettings: () -> Unit) {
    Column(
        Modifier.fillMaxSize().padding(32.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(title, color = Color.White.copy(alpha = 0.75f), textAlign = TextAlign.Center)
        if (detail != null) {
            Text(detail, color = Color.White.copy(alpha = 0.5f), textAlign = TextAlign.Center)
        }
        OutlinedButton(onClick = onOpenSettings) { Text("Open Settings", color = Color.White.copy(alpha = 0.8f)) }
    }
}
