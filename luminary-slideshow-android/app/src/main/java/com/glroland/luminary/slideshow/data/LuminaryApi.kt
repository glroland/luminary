package com.glroland.luminary.slideshow.data

import java.io.IOException
import java.util.concurrent.TimeUnit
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

    data class Failure(
        val kind: FailureKind,
        val message: String,
        val httpCode: Int? = null,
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
        maxDimension: Int? = null,
    ): FetchResult {
        val url = try {
            baseUrl.toHttpUrl().newBuilder()
                .addPathSegments(PATH)
                .apply {
                    if (!exclude.isNullOrEmpty()) addQueryParameter("exclude", exclude)
                    if (maxDimension != null) addQueryParameter("max_dimension", maxDimension.toString())
                }
                .build()
        } catch (e: IllegalArgumentException) {
            return FetchResult.Failure(FailureKind.BadResponse, "Invalid server URL")
        }
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $token")
            .header("Accept", "image/*")
            .get()
            .build()
        return client.newCall(request).awaitResult()
    }

    private suspend fun Call.awaitResult(): FetchResult = suspendCancellableCoroutine { cont ->
        cont.invokeOnCancellation { cancel() }
        enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                cont.resume(FetchResult.Failure(FailureKind.Network, e.message ?: e.javaClass.simpleName))
            }

            override fun onResponse(call: Call, response: Response) {
                val result = try {
                    response.use(::toResult)
                } catch (e: IOException) {
                    FetchResult.Failure(FailureKind.Network, e.message ?: "Connection lost")
                }
                cont.resume(result)
            }
        })
    }

    private fun toResult(response: Response): FetchResult {
        val seconds = response.header(HEADER_SECONDS)?.trim()?.toIntOrNull()
        return when (val code = response.code) {
            200 -> {
                val bytes = (response.body?.bytes() ?: ByteArray(0))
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
            in 500..599 -> FetchResult.Failure(FailureKind.Server, "Server error (HTTP $code)", code)
            else -> FetchResult.Failure(FailureKind.BadResponse, "Unexpected response (HTTP $code)", code)
        }
    }

    companion object {
        const val PATH = "api/remote/album/image"
        const val HEADER_SECONDS = "X-Luminary-Display-Seconds"
        const val HEADER_TRANSITION = "X-Luminary-Transition"
        const val HEADER_PHOTO_ID = "X-Luminary-Photo-Id"

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .writeTimeout(15, TimeUnit.SECONDS)
            .callTimeout(90, TimeUnit.SECONDS)
            .build()
    }
}
