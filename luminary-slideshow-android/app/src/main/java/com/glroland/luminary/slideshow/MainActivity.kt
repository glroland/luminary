package com.glroland.luminary.slideshow

import android.content.pm.ActivityInfo
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import com.glroland.luminary.slideshow.data.ScreenOrientation
import com.glroland.luminary.slideshow.ui.AppNav
import com.glroland.luminary.slideshow.ui.theme.LuminarySlideshowTheme
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private var immersive = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        followOrientationSetting()
        setContent { LuminarySlideshowTheme { AppNav() } }
    }

    /**
     * Applies the saved orientation to the whole app (Settings included) and re-applies it whenever it's
     * saved. Unreadable or not-yet-saved settings carry the default, landscape.
     */
    private fun followOrientationSetting() {
        lifecycleScope.launch {
            (application as LuminarySlideshowApp).settingsRepository.state
                .map { it.settings.orientation }
                .distinctUntilChanged()
                .collect { requestedOrientation = it.toActivityInfo() }
        }
    }

    private fun ScreenOrientation.toActivityInfo(): Int = when (this) {
        ScreenOrientation.Landscape -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        ScreenOrientation.Portrait -> ActivityInfo.SCREEN_ORIENTATION_SENSOR_PORTRAIT
        ScreenOrientation.Auto -> ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
    }

    /** Slideshow: hide system bars (swipe brings them back briefly). Settings: show them. */
    fun setImmersiveMode(on: Boolean) {
        immersive = on
        applySystemBars()
    }

    fun setKeepScreenOn(on: Boolean) {
        if (on) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    override fun onResume() {
        super.onResume()
        applySystemBars()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) applySystemBars()
    }

    private fun applySystemBars() {
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        if (immersive) {
            controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            controller.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            controller.show(WindowInsetsCompat.Type.systemBars())
        }
    }
}
