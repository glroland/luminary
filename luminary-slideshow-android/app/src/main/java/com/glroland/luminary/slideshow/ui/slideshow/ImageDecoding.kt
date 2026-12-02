package com.glroland.luminary.slideshow.ui.slideshow

import android.graphics.Bitmap
import android.graphics.BitmapFactory

object ImageDecoding {
    /** Decodes [bytes] downsampled so the longer side is not much more than [targetPx]; null if undecodable. */
    fun decode(bytes: ByteArray, targetPx: Int): Bitmap? = try {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        val longSide = maxOf(bounds.outWidth, bounds.outHeight)
        if (longSide <= 0) {
            null
        } else {
            var sample = 1
            while (longSide / (sample * 2) >= targetPx) sample *= 2
            BitmapFactory.decodeByteArray(
                bytes, 0, bytes.size,
                BitmapFactory.Options().apply { inSampleSize = sample },
            )
        }
    } catch (e: OutOfMemoryError) {
        null
    } catch (e: Exception) {
        null
    }
}
