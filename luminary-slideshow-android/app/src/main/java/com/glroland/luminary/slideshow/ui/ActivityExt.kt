package com.glroland.luminary.slideshow.ui

import android.content.Context
import android.content.ContextWrapper
import com.glroland.luminary.slideshow.MainActivity

fun Context.findMainActivity(): MainActivity? {
    var c: Context? = this
    while (c is ContextWrapper) {
        if (c is MainActivity) return c
        c = c.baseContext
    }
    return null
}
