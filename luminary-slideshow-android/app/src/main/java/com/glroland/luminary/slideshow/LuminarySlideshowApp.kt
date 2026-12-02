package com.glroland.luminary.slideshow

import android.app.Application
import androidx.datastore.preferences.preferencesDataStore
import com.glroland.luminary.slideshow.data.KeystoreTokenCipher
import com.glroland.luminary.slideshow.data.LuminaryApi
import com.glroland.luminary.slideshow.data.SettingsRepository

private val android.content.Context.settingsStore by preferencesDataStore(name = "settings")

class LuminarySlideshowApp : Application() {
    val api: LuminaryApi by lazy { LuminaryApi() }
    val settingsRepository: SettingsRepository by lazy {
        SettingsRepository(settingsStore, KeystoreTokenCipher())
    }
}
