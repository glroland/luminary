package com.glroland.luminary.slideshow.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.provider.Settings as AndroidSettings

/**
 * The app can be the tablet's home screen (see the manifest's HOME intent filter): Android then starts it
 * after a reboot and brings it back after a crash. Choosing it, or switching back to the normal launcher,
 * is done in Android's own settings; these helpers report the current choice and open that screen.
 */
object HomeApp {
    /** True when this app is the default home screen. */
    fun isDefault(context: Context): Boolean = try {
        val home = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
        context.packageManager.resolveActivity(home, PackageManager.MATCH_DEFAULT_ONLY)
            ?.activityInfo?.packageName == context.packageName
    } catch (e: Exception) {
        false
    }

    /** Opens Android's "Home app" chooser, falling back to the main settings screen where it doesn't exist. */
    fun openChooser(context: Context) {
        val candidates = listOf(
            Intent(AndroidSettings.ACTION_HOME_SETTINGS),
            Intent(AndroidSettings.ACTION_SETTINGS),
        )
        for (intent in candidates) {
            try {
                context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                return
            } catch (e: ActivityNotFoundException) {
                // try the next one
            } catch (e: SecurityException) {
                // try the next one
            }
        }
    }
}
