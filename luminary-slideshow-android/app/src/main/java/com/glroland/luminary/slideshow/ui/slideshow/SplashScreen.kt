package com.glroland.luminary.slideshow.ui.slideshow

import android.graphics.BitmapFactory
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.scale as scaleDraw
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.glroland.luminary.slideshow.R
import java.util.Calendar
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** How long the logo is held on launch (the first image loads underneath it meanwhile). */
const val SPLASH_MS = 2_000L

private val DancingScript = FontFamily(Font(R.font.dancing_script_bold, FontWeight.Bold))
private val Ember = Color(0xFFFF8A1F)
private val Cream = Color(0xFFFFF3AE)

/** Size of the title (lantern + wordmark) at scale 1, and how much of the screen it may grow to fill. */
private const val TITLE_BASE_WIDTH_DP = 310f
private const val TITLE_BASE_HEIGHT_DP = 112f
private const val TITLE_WIDTH_FRACTION = 0.75f
private const val TITLE_HEIGHT_FRACTION = 0.55f

/** The fire sprite sheet (bin/render-logo-flames.py in the repository root): its grid and frame rate. */
private const val FLAME_COLUMNS = 6
private const val FLAME_ROWS = 10
private const val FLAME_FPS = 20

/** The frame of the looping fire to show this long after it started. */
fun flameFrame(elapsedMs: Long): Int = (elapsedMs * FLAME_FPS / 1000 % (FLAME_COLUMNS * FLAME_ROWS)).toInt()

/** How much to enlarge the title for a screen of the given size; never below its base size. */
fun titleScale(screenWidthDp: Float, screenHeightDp: Float): Float = minOf(
    screenWidthDp * TITLE_WIDTH_FRACTION / TITLE_BASE_WIDTH_DP,
    screenHeightDp * TITLE_HEIGHT_FRACTION / TITLE_BASE_HEIGHT_DP,
).coerceAtLeast(1f)

/** One line describing what the first load is doing, for the bottom of the splash. */
fun splashStatus(state: SlideshowUiState): String = when (state) {
    SlideshowUiState.Loading -> "Loading first image…"
    is SlideshowUiState.Showing -> "Ready"
    SlideshowUiState.NotConfigured -> "Not configured yet"
    SlideshowUiState.Empty -> "Album is empty"
    SlideshowUiState.Unauthorized -> "Token rejected"
    is SlideshowUiState.Problem -> state.message
}

@Composable
fun SplashScreen(status: String, modifier: Modifier = Modifier) {
    val year = remember { Calendar.getInstance().get(Calendar.YEAR) }
    BoxWithConstraints(modifier.fillMaxSize().background(Color.Black)) {
        val scale = titleScale(maxWidth.value, maxHeight.value)
        // Sized in dp so a large system font setting can't push the wordmark off screen.
        val titleSize = with(LocalDensity.current) { (56f * scale).dp.toSp() }
        Column(
            Modifier.align(Alignment.Center),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Lantern(Modifier.width((96f * scale).dp))
                BurningWordmark(titleSize, scale, Modifier.padding(start = (4f * scale).dp))
            }
            Text(
                "© $year Lee Roland. All rights reserved.",
                color = Color.White.copy(alpha = 0.55f),
                fontSize = 12.sp,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = 12.dp),
            )
        }
        Text(
            status,
            color = Color.White.copy(alpha = 0.7f),
            fontSize = 14.sp,
            textAlign = TextAlign.Center,
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .navigationBarsPadding()
                .padding(horizontal = 32.dp, vertical = 32.dp),
        )
    }
}

/**
 * "Luminary" on fire. The flames are placed as in the web `Logo.jsx`, where the wordmark is 224 units wide at font
 * size 55 and the flame frame spans x 72..328, y -24..84 around its start (x 88) and baseline (y 62.5).
 */
@Composable
private fun BurningWordmark(fontSize: TextUnit, scale: Float, modifier: Modifier = Modifier) {
    val resources = LocalContext.current.resources
    // Decoded off the main thread; the lettering shows without fire until it's ready (or if it can't be).
    val sheet by produceState<ImageBitmap?>(null, resources) {
        value = withContext(Dispatchers.IO) {
            val options = BitmapFactory.Options().apply { inScaled = false }
            BitmapFactory.decodeResource(resources, R.drawable.logo_flames, options)?.asImageBitmap()
        }
    }
    var frame by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) {
        val start = withFrameMillis { it }
        while (true) withFrameMillis { frame = flameFrame(it - start) }
    }
    var baseline by remember { mutableStateOf(0f) }
    val fontPx = with(LocalDensity.current) { fontSize.toPx() }
    Text(
        "Luminary",
        style = TextStyle(
            fontFamily = DancingScript,
            fontWeight = FontWeight.Bold,
            fontSize = fontSize,
            brush = Brush.verticalGradient(listOf(Ember, Cream)),
            shadow = Shadow(Color(0xF2500E00), Offset.Zero, 6f * scale),
        ),
        onTextLayout = { baseline = it.firstBaseline },
        modifier = modifier.drawBehind {
            val image = sheet ?: return@drawBehind
            val unitX = size.width / 224f
            val unitY = fontPx / 55f
            val cell = IntSize(image.width / FLAME_COLUMNS, image.height / FLAME_ROWS)
            drawImage(
                image,
                srcOffset = IntOffset(frame % FLAME_COLUMNS * cell.width, frame / FLAME_COLUMNS * cell.height),
                srcSize = cell,
                dstOffset = IntOffset((-16f * unitX).roundToInt(), (baseline - 86.5f * unitY).roundToInt()),
                dstSize = IntSize((256f * unitX).roundToInt(), (108f * unitY).roundToInt()),
            )
        },
    )
}

/** The luminaria: a paper-bag lantern with a candle halo that breathes. Mirrors the web `LanternArt` (72x84 units). */
@Composable
private fun Lantern(modifier: Modifier = Modifier) {
    val flicker = rememberInfiniteTransition(label = "flicker")
    val haloScale by flicker.animateFloat(
        1f, 0.94f,
        infiniteRepeatable(tween(2_000, easing = FastOutSlowInEasing), RepeatMode.Reverse),
        label = "haloScale",
    )
    val haloAlpha by flicker.animateFloat(
        1f, 0.72f,
        infiniteRepeatable(tween(2_000, easing = FastOutSlowInEasing), RepeatMode.Reverse),
        label = "haloAlpha",
    )
    Canvas(modifier.aspectRatio(72f / 84f)) {
        val s = size.width / 72f
        scaleDraw(s, s, pivot = Offset.Zero) { drawLantern(haloScale, haloAlpha) }
    }
}

private fun DrawScope.drawLantern(haloScale: Float, haloAlpha: Float) {
    // Halo (centre 36,46 in the web art; the canvas has 4 units of headroom above it).
    val c = Offset(36f, 46f)
    scaleDraw(haloScale, haloScale, pivot = c) {
        drawCircle(
            brush = Brush.radialGradient(
                0f to Color(0xFFFFC24A).copy(alpha = 0.75f * haloAlpha),
                0.55f to Color(0xFFFF9D2E).copy(alpha = 0.22f * haloAlpha),
                1f to Color.Transparent,
                center = c, radius = 36f,
            ),
            radius = 36f, center = c,
        )
    }
    // Glow on the ground.
    drawOval(Color(0x66FFB347), Offset(11f, 70.3f), androidx.compose.ui.geometry.Size(54f, 6.4f))

    // Side panel.
    drawPath(
        Path().apply { moveTo(56f, 22f); lineTo(62f, 18.5f); lineTo(62f, 69f); lineTo(56f, 73f); close() },
        Brush.verticalGradient(0f to Color(0xFFA8500F), 1f to Color(0xFFD98324), startY = 18f, endY = 73f),
    )
    // Front face with a pinked top edge.
    val face = Path().apply {
        moveTo(16f, 22f)
        var x = 16f
        var up = true
        while (x < 56f) {
            x += 4f
            lineTo(x, if (up) 17f else 22f)
            up = !up
        }
        lineTo(56f, 73f); lineTo(16f, 73f); close()
    }
    drawPath(
        face,
        Brush.radialGradient(
            0f to Color(0xFFFFFBE0), 0.3f to Color(0xFFFFDC73), 0.7f to Color(0xFFF6A534), 1f to Color(0xFFD9731C),
            center = Offset(36f, 62f), radius = 48f,
        ),
    )
    drawLine(Color(0x59C9701F), Offset(36f, 22f), Offset(36f, 73f), strokeWidth = 0.6f)
    // Star and dots cut into the face, where the candlelight shows through.
    val cut = Color(0xFFFFFDF0)
    drawPath(
        Path().apply {
            moveTo(36f, 31f); quadraticTo(37.6f, 42.4f, 49f, 44f); quadraticTo(37.6f, 45.6f, 36f, 57f)
            quadraticTo(34.4f, 45.6f, 23f, 44f); quadraticTo(34.4f, 42.4f, 36f, 31f); close()
        },
        cut,
    )
    for ((x, y) in listOf(24f to 30f, 48f to 30f, 24f to 61f, 48f to 61f)) drawCircle(cut, 1.7f, Offset(x, y))
}
