package com.glroland.luminary.slideshow.data

import android.util.Log
import java.io.IOException
import java.io.InterruptedIOException
import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLHandshakeException
import javax.net.ssl.SSLPeerUnverifiedException
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.HttpUrl.Companion.toHttpUrl

enum class FailureKind { Network, Server, BadResponse }

/** Outcome of one call to the album display endpoint. */
sealed interface FetchResult {
    /** 200. [displaySeconds] is null when the interval header is missing or unparsable. */
    class Image(
        val bytes: ByteArray,
        val contentType: String?,
        val photoId: String?,
        val displaySeconds: Int?,
        /** The album's transition from `X-Luminary-Transition`; null when absent. */
        val transition: TransitionStyle? = null,
    ) : FetchResult

    /** 204: the album is empty (the interval header is still sent). */
    data class Empty(val displaySeconds: Int?) : FetchResult

    /** 401: the token is invalid, regenerated or deleted. */
    data object Unauthorized : FetchResult

    /** 429: [retryAfterSeconds] is the `Retry-After` value, if the server sent a usable one. */
    data class Throttled(val retryAfterSeconds: Int?) : FetchResult

    /** [message] is a short summary; [detail] is the underlying reason (exception, server's error text), if known. */
    data class Failure(
        val kind: FailureKind,
        val message: String,
        val httpCode: Int? = null,
        val detail: String? = null,
    ) : FetchResult
}

/**
 * Client for `GET {baseUrl}/api/remote/album/image`. The token travels only in the
 * `Authorization` header (the server refuses a query parameter) and is never logged.
 */
class LuminaryApi(private val client: OkHttpClient = defaultClient()) {

    suspend fun fetchImage(
        baseUrl: String,
        token: String,
        exclude: String? = null,
        maxSize: PixelSize? = null,
    ): FetchResult {
        val url = try {
            baseUrl.toHttpUrl().newBuilder()
                .addPathSegments(PATH)
                .apply {
                    if (!exclude.isNullOrEmpty()) addQueryParameter("exclude", exclude)
                    if (maxSize != null) {
                        addQueryParameter("max_width", maxSize.width.toString())
                        addQueryParameter("max_height", maxSize.height.toString())
                        // For a server that predates the two above (it ignores them).
                        addQueryParameter("max_dimension", maxSize.longSide.toString())
                    }
                }
                .build()
        } catch (e: IllegalArgumentException) {
            return FetchResult.Failure(FailureKind.BadResponse, "Invalid server URL", detail = e.message)
        }
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $token")
            .header("Accept", "image/*")
            .get()
            .build()
        val started = System.nanoTime()
        val result = client.newCall(request).awaitResult()
        logUnsuccessful(result, (System.nanoTime() - started) / 1_000_000, token)
        return result
    }

    /** Why a request didn't produce a photo and how long it took, for logcat (`make logs`). Never the token. */
    private fun logUnsuccessful(result: FetchResult, millis: Long, token: String) {
        val what = when (result) {
            is FetchResult.Image, is FetchResult.Empty -> return
            FetchResult.Unauthorized -> "token rejected (HTTP 401)"
            is FetchResult.Throttled -> "throttled (HTTP 429, Retry-After: ${result.retryAfterSeconds ?: "none"})"
            is FetchResult.Failure -> listOfNotNull(
                result.message, result.httpCode?.let { "HTTP $it" }, result.detail,
            ).joinToString("; ")
        }
        Log.w(TAG, "Request failed after $millis ms: ${what.replace(token, "<token>")}")
    }

    private suspend fun Call.awaitResult(): FetchResult = suspendCancellableCoroutine { cont ->
        cont.invokeOnCancellation { cancel() }
        enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                cont.resume(FetchResult.Failure(FailureKind.Network, "Can't reach the server", detail = describeNetworkError(e)))
            }

            // Runs on OkHttp's thread: anything thrown here would kill the process, so nothing may escape.
            override fun onResponse(call: Call, response: Response) {
                val result = try {
                    response.use(::toResult)
                } catch (e: IOException) {
                    FetchResult.Failure(FailureKind.Network, "Connection lost", detail = describeNetworkError(e))
                } catch (e: OutOfMemoryError) {
                    FetchResult.Failure(FailureKind.BadResponse, "Image too large for this device's memory")
                } catch (e: Throwable) {
                    FetchResult.Failure(FailureKind.BadResponse, "Unreadable response", detail = e.toString())
                }
                cont.resume(result)
            }
        })
    }

    private fun toResult(response: Response): FetchResult {
        val seconds = response.header(HEADER_SECONDS)?.trim()?.toIntOrNull()
        return when (val code = response.code) {
            200 -> {
                val bytes = readCapped(response) ?: return FetchResult.Failure(
                    FailureKind.BadResponse,
                    "Image too large",
                    code,
                    "Larger than ${MAX_IMAGE_BYTES / (1024 * 1024)} MB; lower Max image size",
                )
                if (bytes.isEmpty()) {
                    FetchResult.Failure(FailureKind.BadResponse, "Server sent an empty image", code)
                } else {
                    FetchResult.Image(
                        bytes = bytes,
                        contentType = response.header("Content-Type"),
                        photoId = response.header(HEADER_PHOTO_ID)?.trim()?.ifEmpty { null },
                        displaySeconds = seconds,
                        transition = TransitionStyle.fromHeader(response.header(HEADER_TRANSITION)),
                    )
                }
            }
            204 -> FetchResult.Empty(seconds)
            401 -> FetchResult.Unauthorized
            429 -> FetchResult.Throttled(
                response.header("Retry-After")?.trim()?.toIntOrNull()?.takeIf { it > 0 }
            )
            in 500..599 -> FetchResult.Failure(FailureKind.Server, "Server error (HTTP $code)", code, errorText(response))
            else -> FetchResult.Failure(FailureKind.BadResponse, "Unexpected response (HTTP $code)", code, errorText(response))
        }
    }

    /** The body, or null when it is over [MAX_IMAGE_BYTES] (checked before buffering it all where possible). */
    private fun readCapped(response: Response): ByteArray? {
        val body = response.body ?: return ByteArray(0)
        if (body.contentLength() > MAX_IMAGE_BYTES) return null
        val source = body.source()
        if (source.request(MAX_IMAGE_BYTES + 1)) return null
        return source.readByteArray()
    }

    /** The server's own explanation of an error (FastAPI's `{"detail": ...}`, or the first line of text). */
    private fun errorText(response: Response): String? = try {
        val text = response.peekBody(4096).string().trim()
        val detail = DETAIL_REGEX.find(text)?.groupValues?.get(1)
        (detail ?: text.lineSequence().firstOrNull()?.trim())?.take(200)?.ifEmpty { null }
    } catch (e: Exception) {
        null
    }

    companion object {
        private const val TAG = "LuminaryApi"
        const val PATH = "api/remote/album/image"
        const val HEADER_SECONDS = "X-Luminary-Display-Seconds"
        const val HEADER_TRANSITION = "X-Luminary-Transition"
        const val HEADER_PHOTO_ID = "X-Luminary-Photo-Id"

        /** Larger than any reasonably sized display image; keeps a bad response from exhausting memory. */
        const val MAX_IMAGE_BYTES = 64L * 1024 * 1024

        private val DETAIL_REGEX = Regex("\"detail\"\\s*:\\s*\"([^\"]*)\"")

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .writeTimeout(15, TimeUnit.SECONDS)
            .callTimeout(90, TimeUnit.SECONDS)
            .build()
    }
}

/** Plain words for why a request never got an answer: DNS, refused, timed out, certificate... */
fun describeNetworkError(e: IOException): String {
    val msg = e.message?.takeIf { it.isNotBlank() }
    return when (e) {
        is UnknownHostException -> "Host name not found (DNS or no network)" + (msg?.let { ": $it" } ?: "")
        is SSLPeerUnverifiedException -> "Server's certificate doesn't match its address" + (msg?.let { ": $it" } ?: "")
        is SSLHandshakeException -> "Secure connection failed (certificate or TLS): " + rootMessage(e)
        is ConnectException -> "Connection refused or unreachable" + (msg?.let { ": $it" } ?: "")
        is NoRouteToHostException -> "No route to the server" + (msg?.let { ": $it" } ?: "")
        is SocketTimeoutException -> "Timed out waiting for the server" + (msg?.let { ": $it" } ?: "")
        is InterruptedIOException -> if (msg == "timeout") "Timed out (the whole request took too long)" else "Interrupted: ${msg ?: "no detail"}"
        else -> "${e.javaClass.simpleName}: ${msg ?: "no detail"}"
    }
}

private fun rootMessage(e: Throwable): String {
    var t: Throwable = e
    while (t.cause != null && t.cause !== t) t = t.cause!!
    return t.message ?: t.javaClass.simpleName
}
