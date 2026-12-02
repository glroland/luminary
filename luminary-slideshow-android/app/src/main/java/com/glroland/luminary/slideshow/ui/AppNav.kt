package com.glroland.luminary.slideshow.ui

import androidx.compose.runtime.Composable
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.glroland.luminary.slideshow.ui.settings.SettingsScreen
import com.glroland.luminary.slideshow.ui.slideshow.SlideshowScreen

@Composable
fun AppNav() {
    val nav = rememberNavController()
    NavHost(nav, startDestination = "slideshow") {
        composable("slideshow") {
            SlideshowScreen(onOpenSettings = { nav.navigate("settings") { launchSingleTop = true } })
        }
        composable("settings") {
            SettingsScreen(onDone = { nav.popBackStack() })
        }
    }
}
