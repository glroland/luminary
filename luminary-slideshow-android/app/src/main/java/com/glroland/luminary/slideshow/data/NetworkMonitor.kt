package com.glroland.luminary.slideshow.data

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Log
import java.util.Collections
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * Counts "a network just became usable" events (connected, or newly validated as having internet), so a
 * loop waiting out a retry after a network failure can try again as soon as Wi-Fi is back. A counter rather
 * than an event stream, so a change that happens while nobody is waiting isn't missed.
 * Best-effort: if the callback can't be registered the count simply never moves and retries keep their schedule.
 */
class NetworkMonitor(context: Context) {
    private val _changes = MutableStateFlow(0L)
    val changes: StateFlow<Long> = _changes.asStateFlow()

    private val validated: MutableSet<Network> = Collections.synchronizedSet(HashSet())

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = bump()

        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            // Fires often (e.g. signal strength); only "now validated" is news.
            if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) {
                if (validated.add(network)) bump()
            } else {
                validated.remove(network)
            }
        }

        override fun onLost(network: Network) {
            validated.remove(network)
        }
    }

    init {
        try {
            val cm = context.getSystemService(ConnectivityManager::class.java)
            cm?.registerNetworkCallback(
                NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(),
                callback,
            )
        } catch (e: Exception) {
            Log.w(TAG, "Can't watch network changes; retries will keep their schedule", e)
        }
    }

    private fun bump() = _changes.update { it + 1 }

    private companion object {
        const val TAG = "NetworkMonitor"
    }
}
