package com.glroland.luminary.slideshow.ui.slideshow

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.ContentTransform
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.ui.graphics.graphicsLayer
import com.glroland.luminary.slideshow.data.TransitionStyle
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.size
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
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
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.filled.Close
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
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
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
private const val OVERLAY_VISIBLE_MS = 4_000L
private const val CROSSFADE_MS = 1_000

@Composable
fun SlideshowScreen(
    onOpenSettings: () -> Unit,
    viewModel: SlideshowViewModel = viewModel(factory = SlideshowViewModel.Factory),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val keepScreenOn by viewModel.keepScreenOn.collectAsStateWithLifecycle()
    val splashDone by viewModel.splashDone.collectAsStateWithLifecycle()
    val display by viewModel.display.collectAsStateWithLifecycle()
    val offlineReason by viewModel.offlineReason.collectAsStateWithLifecycle()
    val offline = offlineReason != null
    val lifecycleOwner = LocalLifecycleOwner.current

    // Paused while backgrounded (or while Settings covers this screen); resumes with a fresh fetch.
    LaunchedEffect(lifecycleOwner, viewModel) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) { viewModel.runLoop() }
    }
    LaunchedEffect(viewModel) { viewModel.runSplash() }
    // First launch, damaged or unusable settings: Settings opens itself (and can't be left until saved).
    LaunchedEffect(viewModel, splashDone) {
        if (splashDone) viewModel.setupRequests.collect { onOpenSettings() }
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
    var overlayVisible by remember { mutableStateOf(false) }
    LaunchedEffect(tapCount) {
        if (tapCount > 0) {
            overlayVisible = true
            delay(OVERLAY_VISIBLE_MS)
            overlayVisible = false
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
                        // The first tap opens the overlay; while it's open a tap asks for another photo.
                        // (Its buttons consume their own taps, so those never get here.)
                        if (overlayVisible && splashDone) viewModel.requestNext()
                        tapCount++
                    }
                }
            },
    ) {
        AnimatedContent(
            targetState = state,
            transitionSpec = { transitionFor(display, targetState) },
            modifier = Modifier.fillMaxSize(),
            label = "slide",
        ) { s ->
            when (s) {
                is SlideshowUiState.Showing -> {
                    val image = remember(s.slide) { s.slide.bitmap.asImageBitmap() }
                    val drift = remember { Animatable(0f) }
                    LaunchedEffect(s.slide, display.kenBurns) {
                        drift.snapTo(0f)
                        if (display.kenBurns) {
                            val ms = (s.slide.displaySeconds * 1000L + display.millis).coerceAtLeast(1_000L)
                            drift.animateTo(1f, tween(ms.coerceAtMost(Int.MAX_VALUE.toLong()).toInt(), easing = LinearEasing))
                        }
                    }
                    Image(
                        bitmap = image,
                        contentDescription = null,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxSize().graphicsLayer {
                            val p = drift.value
                            val scale = 1f + KEN_BURNS_ZOOM * p
                            scaleX = scale
                            scaleY = scale
                            // Drift towards a corner picked from the slide, so successive slides differ.
                            val dir = kenBurnsDirection(System.identityHashCode(s.slide))
                            translationX = dir.first * size.width * KEN_BURNS_PAN * p
                            translationY = dir.second * size.height * KEN_BURNS_PAN * p
                        },
                    )
                }
                SlideshowUiState.Loading -> Box(Modifier.fillMaxSize(), Alignment.Center) {
                    CircularProgressIndicator(color = Color.White.copy(alpha = 0.6f))
                }
                SlideshowUiState.Empty -> Message("Album is empty", null, onOpenSettings)
                SlideshowUiState.Unauthorized ->
                    Message("Token rejected. Open Settings", "Checking again periodically.", onOpenSettings)
                SlideshowUiState.NotConfigured ->
                    Message("Not configured yet", "Enter the server address and display token.", onOpenSettings)
                is SlideshowUiState.Problem -> Message(s.message, s.detail, onOpenSettings)
            }
        }

        AnimatedVisibility(
            visible = !splashDone,
            enter = fadeIn(tween(0)),
            exit = fadeOut(tween(CROSSFADE_MS)),
        ) {
            SplashScreen(splashStatus(state))
        }

        AnimatedVisibility(
            visible = offline && splashDone,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp),
        ) {
            OfflineIcon()
        }

        // A tap (which shows the overlay) also says why the red icon is up.
        AnimatedVisibility(
            visible = offline && overlayVisible && splashDone && state is SlideshowUiState.Showing,
            enter = fadeIn(),
            exit = fadeOut(tween(600)),
            modifier = Modifier.align(Alignment.BottomStart).padding(start = 16.dp, end = 72.dp, bottom = 20.dp),
        ) {
            Text(
                offlineReason.orEmpty(),
                color = Color.White.copy(alpha = 0.85f),
                modifier = Modifier.background(Color.Black.copy(alpha = 0.55f)).padding(horizontal = 10.dp, vertical = 6.dp),
            )
        }

        AnimatedVisibility(
            visible = overlayVisible && splashDone,
            enter = fadeIn(),
            exit = fadeOut(tween(600)),
            modifier = Modifier.align(Alignment.TopStart).padding(16.dp),
        ) {
            OverlayButton(Icons.Default.Close, "Exit app", onClick = { activity?.finishAndRemoveTask() })
        }

        // Only over a photo: the message screens have their own text and button in the centre.
        AnimatedVisibility(
            visible = overlayVisible && splashDone && state is SlideshowUiState.Showing,
            enter = fadeIn(),
            exit = fadeOut(tween(600)),
            modifier = Modifier.align(Alignment.Center),
        ) {
            OverlayButton(
                Icons.AutoMirrored.Filled.ArrowForward,
                "Next image",
                size = 96.dp,
                onClick = {
                    viewModel.requestNext()
                    tapCount++ // keeps the overlay up
                },
            )
        }

        AnimatedVisibility(
            visible = overlayVisible && splashDone,
            enter = fadeIn(),
            exit = fadeOut(tween(600)),
            modifier = Modifier.align(Alignment.TopEnd).padding(16.dp),
        ) {
            OverlayButton(Icons.Default.Settings, "Settings", onClick = onOpenSettings)
        }
    }
}

@Composable
private fun OverlayButton(icon: ImageVector, description: String, onClick: () -> Unit, size: Dp = 48.dp) {
    IconButton(
        onClick = onClick,
        modifier = Modifier.size(size).clip(CircleShape).background(Color.Black.copy(alpha = 0.45f)),
    ) {
        Icon(icon, contentDescription = description, modifier = Modifier.size(size / 2), tint = Color.White.copy(alpha = 0.8f))
    }
}

private const val KEN_BURNS_ZOOM = 0.12f
private const val KEN_BURNS_PAN = 0.03f

private fun kenBurnsDirection(seed: Int): Pair<Float, Float> = when (Math.floorMod(seed, 4)) {
    0 -> -1f to -1f
    1 -> 1f to -1f
    2 -> -1f to 1f
    else -> 1f to 1f
}

private fun transitionFor(display: DisplaySettings, target: SlideshowUiState): ContentTransform {
    val d = display.millis
    val slide = (target as? SlideshowUiState.Showing)?.slide
    val seed = slide?.let(System::identityHashCode) ?: 0
    return when ((slide?.transition ?: TransitionStyle.Fade).resolve(seed)) {
        TransitionStyle.FadeThroughBlack ->
            fadeIn(tween(d / 2, delayMillis = d / 2)) togetherWith fadeOut(tween(d / 2))
        TransitionStyle.Slide ->
            (slideInHorizontally(tween(d)) { it } + fadeIn(tween(d))) togetherWith
                (slideOutHorizontally(tween(d)) { -it } + fadeOut(tween(d)))
        TransitionStyle.Zoom ->
            (fadeIn(tween(d)) + scaleIn(tween(d), initialScale = 0.9f)) togetherWith
                (fadeOut(tween(d)) + scaleOut(tween(d), targetScale = 1.1f))
        else -> fadeIn(tween(d)) togetherWith fadeOut(tween(d))
    }
}

/** A thick red ring with a diagonal bar: "can't reach the server". */
@Composable
private fun OfflineIcon() {
    Canvas(Modifier.size(40.dp).semantics { contentDescription = "Can't reach the server" }) {
        val stroke = 5.dp.toPx()
        val r = (size.minDimension - stroke) / 2
        val red = Color(0xFFE53935)
        drawCircle(Color.Black.copy(alpha = 0.45f), radius = r)
        drawCircle(red, radius = r, style = Stroke(width = stroke))
        val d = r * 0.7071f // inscribed at 45 degrees
        val c = center
        drawLine(red, Offset(c.x - d, c.y - d), Offset(c.x + d, c.y + d), strokeWidth = stroke, cap = StrokeCap.Round)
        drawLine(red, Offset(c.x + d, c.y - d), Offset(c.x - d, c.y + d), strokeWidth = stroke, cap = StrokeCap.Round)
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
