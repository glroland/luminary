package com.glroland.luminary.slideshow

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import com.glroland.luminary.slideshow.data.Provisioning
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * `adb shell am broadcast` target for `make configure` (scripts/configure-device.sh). The manifest guards it
 * with the DUMP permission, which the adb shell holds and no installed app can be granted, so other apps
 * can't read the URL or redirect the token to another server.
 *
 * Replies through the broadcast result, which `am broadcast` prints:
 * - [ACTION_GET]: code [RESULT_OK], data "<token hint or -> <url or ->".
 * - [ACTION_SET] (extras [EXTRA_URL] and/or [EXTRA_TOKEN]; a missing one keeps the device's value):
 *   [RESULT_OK] with data "saved" or "unchanged", or [RESULT_REJECTED] with the reason as data.
 * The token itself is never logged or returned.
 */
class ProvisioningReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as LuminarySlideshowApp
        val provisioning = Provisioning(app.settingsRepository)
        val pending = goAsync()
        scope.launch {
            try {
                when (intent.action) {
                    ACTION_GET -> {
                        val c = provisioning.current()
                        pending.setResult(RESULT_OK, "${c.tokenHint ?: "-"} ${c.serverUrl.ifEmpty { "-" }}", null)
                    }
                    ACTION_SET -> {
                        val result = provisioning.set(
                            intent.getStringExtra(EXTRA_URL),
                            intent.getStringExtra(EXTRA_TOKEN),
                        )
                        when (result) {
                            Provisioning.Result.Saved -> pending.setResult(RESULT_OK, "saved", null)
                            Provisioning.Result.Unchanged -> pending.setResult(RESULT_OK, "unchanged", null)
                            is Provisioning.Result.Rejected -> pending.setResult(RESULT_REJECTED, result.reason, null)
                        }
                        Log.i(TAG, "Settings set over adb: $result")
                    }
                    else -> pending.setResult(RESULT_REJECTED, "Unknown action ${intent.action}", null)
                }
            } catch (e: Exception) {
                Log.w(TAG, "Provisioning failed", e)
                pending.setResult(RESULT_REJECTED, "${e.javaClass.simpleName}: ${e.message}", null)
            } finally {
                pending.finish()
            }
        }
    }

    companion object {
        private const val TAG = "Provisioning"
        const val ACTION_GET = "com.glroland.luminary.slideshow.action.GET_CONNECTION"
        const val ACTION_SET = "com.glroland.luminary.slideshow.action.SET_CONNECTION"
        const val EXTRA_URL = "url"
        const val EXTRA_TOKEN = "token"
        const val RESULT_OK = 1
        const val RESULT_REJECTED = 2

        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    }
}
