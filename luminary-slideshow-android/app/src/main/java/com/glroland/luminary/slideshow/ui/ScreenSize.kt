package com.glroland.luminary.slideshow.ui

import android.content.Context
import android.hardware.display.DisplayManager
import android.util.DisplayMetrics
import android.view.Display
import com.glroland.luminary.slideshow.data.PixelSize

/** The whole screen's resolution (system bars included, as the slideshow hides them), as currently rotated. */
fun Context.screenSize(): PixelSize {
    val display = (getSystemService(Context.DISPLAY_SERVICE) as DisplayManager).getDisplay(Display.DEFAULT_DISPLAY)
    val metrics = DisplayMetrics()
    @Suppress("DEPRECATION") // the replacement needs API 30; minSdk is lower
    display.getRealMetrics(metrics)
    return PixelSize(metrics.widthPixels, metrics.heightPixels)
}
