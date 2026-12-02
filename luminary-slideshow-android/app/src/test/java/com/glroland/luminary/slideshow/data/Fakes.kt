package com.glroland.luminary.slideshow.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.emptyPreferences
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow

/** In-memory DataStore: no files, no threads, so it works under virtual time. */
class MemoryStore(initial: Preferences = emptyPreferences()) : DataStore<Preferences> {
    val flow = MutableStateFlow(initial)
    override val data: Flow<Preferences> = flow

    override suspend fun updateData(transform: suspend (t: Preferences) -> Preferences): Preferences {
        val next = transform(flow.value)
        flow.value = next
        return next
    }
}

/** "enc:<token>" decrypts; "fail:..." is a temporary failure (until [healed]); anything else is unrecoverable. */
class FakeCipher : TokenCipher {
    var healed = false
    var decryptCalls = 0

    override fun encrypt(plain: String) = "enc:$plain"

    override fun decrypt(encoded: String): Decrypted {
        decryptCalls++
        return when {
            encoded.startsWith("enc:") -> Decrypted.Ok(encoded.removePrefix("enc:"))
            encoded.startsWith("fail:") ->
                if (healed) Decrypted.Ok(encoded.removePrefix("fail:")) else Decrypted.Failed("keystore not ready")
            else -> Decrypted.Unrecoverable
        }
    }
}

const val GOOD_TOKEN = "abcdefghijklmnop1234"
