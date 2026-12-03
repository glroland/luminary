package com.glroland.luminary.slideshow.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.glroland.luminary.slideshow.LuminarySlideshowApp
import com.glroland.luminary.slideshow.data.SettingsState
import com.glroland.luminary.slideshow.ui.settings.SettingsScreen
import com.glroland.luminary.slideshow.ui.slideshow.SlideshowScreen
import kotlinx.coroutines.flow.first

private const val SLIDESHOW = "slideshow"
private const val SETTINGS = "settings"

@Composable
fun AppNav() {
    // Decided once per launch (saved across rotation, when the NavHost restores its own back stack):
    // settings that must be entered first (a first launch, damaged or unusable settings) open Settings
    // straight away, instead of the slideshow's splash and a "not configured" screen.
    val repository = (LocalContext.current.applicationContext as LuminarySlideshowApp).settingsRepository
    var start by rememberSaveable { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) {
        if (start == null) {
            start = if (repository.state.first() is SettingsState.NeedsSetup) SETTINGS else SLIDESHOW
        }
    }
    val startDestination = start
    if (startDestination == null) {
        // Reading the settings takes milliseconds; black matches the slideshow's background.
        Box(Modifier.fillMaxSize().background(Color.Black))
        return
    }

    val nav = rememberNavController()
    NavHost(nav, startDestination = startDestination) {
        composable(SLIDESHOW) {
            SlideshowScreen(onOpenSettings = { nav.navigate(SETTINGS) { launchSingleTop = true } })
        }
        composable(SETTINGS) {
            SettingsScreen(onDone = {
                if (nav.previousBackStackEntry != null) {
                    nav.popBackStack()
                } else {
                    // Settings was the first screen: replace it with the slideshow.
                    nav.navigate(SLIDESHOW) { popUpTo(SETTINGS) { inclusive = true } }
                }
            })
        }
    }
}
