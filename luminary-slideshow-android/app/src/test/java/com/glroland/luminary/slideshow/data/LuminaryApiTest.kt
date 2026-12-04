package com.glroland.luminary.slideshow.data

import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class LuminaryApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: LuminaryApi
    private val token = "abcdefghijklmnop1234"

    @Before
    fun setUp() {
        server = MockWebServer().apply { start() }
        api = LuminaryApi(
            OkHttpClient.Builder()
                .connectTimeout(2, TimeUnit.SECONDS)
                .readTimeout(2, TimeUnit.SECONDS)
                .build()
        )
    }

    @After
    fun tearDown() {
        runCatching { server.shutdown() }
    }

    private fun base() = server.url("/").toString().trimEnd('/')

    private fun fetch(exclude: String? = null, max: PixelSize? = null) =
        runBlocking { api.fetchImage(base(), token, exclude, max) }

    @Test
    fun `200 returns bytes and headers and sends bearer token only in header`() {
        val bytes = byteArrayOf(1, 2, 3, 4)
        server.enqueue(
            MockResponse()
                .setBody(Buffer().write(bytes))
                .setHeader("Content-Type", "image/jpeg")
                .setHeader("X-Luminary-Display-Seconds", "900")
                .setHeader("X-Luminary-Photo-Id", "photo-42")
        )
        val r = fetch(exclude = "photo-1", max = PixelSize(2560, 1600)) as FetchResult.Image
        assertArrayEquals(bytes, r.bytes)
        assertEquals("image/jpeg", r.contentType)
        assertEquals("photo-42", r.photoId)
        assertEquals(900, r.displaySeconds)

        val req = server.takeRequest()
        assertEquals("Bearer $token", req.getHeader("Authorization"))
        assertEquals("/api/remote/album/image", req.requestUrl!!.encodedPath)
        assertEquals("photo-1", req.requestUrl!!.queryParameter("exclude"))
        assertEquals("2560", req.requestUrl!!.queryParameter("max_width"))
        assertEquals("1600", req.requestUrl!!.queryParameter("max_height"))
        assertEquals("2560", req.requestUrl!!.queryParameter("max_dimension"))
        assertTrue(!req.path!!.contains(token))
    }

    @Test
    fun `transition comes from the header and is null when missing or unknown`() {
        server.enqueue(MockResponse().setBody(Buffer().write(byteArrayOf(1, 2, 3))).setHeader("X-Luminary-Transition", "zoom"))
        server.enqueue(MockResponse().setBody(Buffer().write(byteArrayOf(1, 2, 3))))
        server.enqueue(MockResponse().setBody(Buffer().write(byteArrayOf(1, 2, 3))).setHeader("X-Luminary-Transition", "spin"))
        assertEquals(TransitionStyle.Zoom, (fetch() as FetchResult.Image).transition)
        assertNull((fetch() as FetchResult.Image).transition)
        assertNull((fetch() as FetchResult.Image).transition)
    }

    @Test
    fun `optional query params are omitted when not given`() {
        server.enqueue(MockResponse().setResponseCode(204))
        fetch()
        val url = server.takeRequest().requestUrl!!
        assertNull(url.query)
    }

    @Test
    fun `base url with a path prefix is preserved`() {
        server.enqueue(MockResponse().setResponseCode(204))
        runBlocking { api.fetchImage(base() + "/luminary", token) }
        assertEquals("/luminary/api/remote/album/image", server.takeRequest().requestUrl!!.encodedPath)
    }

    @Test
    fun `204 is an empty album and keeps the interval`() {
        server.enqueue(MockResponse().setResponseCode(204).setHeader("X-Luminary-Display-Seconds", "300"))
        assertEquals(FetchResult.Empty(300), fetch())
    }

    @Test
    fun `401 is unauthorized`() {
        server.enqueue(MockResponse().setResponseCode(401))
        assertEquals(FetchResult.Unauthorized, fetch())
    }

    @Test
    fun `429 with Retry-After`() {
        server.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "120"))
        assertEquals(FetchResult.Throttled(120), fetch())
    }

    @Test
    fun `429 without or with unusable Retry-After`() {
        server.enqueue(MockResponse().setResponseCode(429))
        server.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "Wed, 21 Oct 2026 07:28:00 GMT"))
        assertEquals(FetchResult.Throttled(null), fetch())
        assertEquals(FetchResult.Throttled(null), fetch())
    }

    @Test
    fun `missing interval header gives null`() {
        server.enqueue(MockResponse().setBody("x").setHeader("X-Luminary-Photo-Id", "p"))
        assertNull((fetch() as FetchResult.Image).displaySeconds)
    }

    @Test
    fun `malformed interval header gives null`() {
        server.enqueue(MockResponse().setBody("x").setHeader("X-Luminary-Display-Seconds", "soon"))
        assertNull((fetch() as FetchResult.Image).displaySeconds)
    }

    @Test
    fun `5xx is a server failure`() {
        server.enqueue(MockResponse().setResponseCode(503))
        val r = fetch() as FetchResult.Failure
        assertEquals(FailureKind.Server, r.kind)
        assertEquals(503, r.httpCode)
    }

    @Test
    fun `200 with empty body is a bad response`() {
        server.enqueue(MockResponse().setResponseCode(200))
        assertEquals(FailureKind.BadResponse, (fetch() as FetchResult.Failure).kind)
    }

    @Test
    fun `network failure when the server is down`() {
        val url = base()
        server.shutdown()
        val r = runBlocking { api.fetchImage(url, token) } as FetchResult.Failure
        assertEquals(FailureKind.Network, r.kind)
    }

    @Test
    fun `connection dropped mid-response is a network failure`() {
        server.enqueue(
            MockResponse().setBody("0123456789").setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_DURING_RESPONSE_BODY)
        )
        assertEquals(FailureKind.Network, (fetch() as FetchResult.Failure).kind)
    }

    @Test
    fun `invalid base url is reported not thrown`() {
        val r = runBlocking { api.fetchImage("not a url", token) } as FetchResult.Failure
        assertEquals(FailureKind.BadResponse, r.kind)
    }

    @Test
    fun `an oversized body is refused instead of exhausting memory`() {
        val api = LuminaryApi(OkHttpClient(), )
        server.enqueue(MockResponse().setBody("x").setHeader("Content-Length", (LuminaryApi.MAX_IMAGE_BYTES + 1).toString())
            .setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AT_END))
        val r = runBlocking { api.fetchImage(base(), token) } as FetchResult.Failure
        assertEquals(FailureKind.BadResponse, r.kind)
        assertEquals("Image too large", r.message)
    }

    @Test
    fun `server error carries the server's own explanation`() {
        server.enqueue(MockResponse().setResponseCode(502).setBody("""{"detail":"Could not read the image from the photos backend"}"""))
        val r = fetch() as FetchResult.Failure
        assertEquals(FailureKind.Server, r.kind)
        assertEquals("Could not read the image from the photos backend", r.detail)
    }

    @Test
    fun `422 is a bad response with the server's detail`() {
        server.enqueue(MockResponse().setResponseCode(422).setBody("""{"detail":"max_dimension too large"}"""))
        val r = fetch() as FetchResult.Failure
        assertEquals(FailureKind.BadResponse, r.kind)
        assertEquals("max_dimension too large", r.detail)
    }

    @Test
    fun `network failures say why`() {
        val url = base()
        server.shutdown()
        val r = runBlocking { api.fetchImage(url, token) } as FetchResult.Failure
        assertTrue(r.detail!!.startsWith("Connection refused"))

        val dns = runBlocking { api.fetchImage("http://no-such-host.invalid", token) } as FetchResult.Failure
        assertEquals(FailureKind.Network, dns.kind)
        assertTrue(dns.detail!!, dns.detail!!.startsWith("Host name not found"))
    }

    @Test
    fun `network error descriptions`() {
        assertTrue(describeNetworkError(java.net.SocketTimeoutException("read timed out")).startsWith("Timed out"))
        assertTrue(
            describeNetworkError(javax.net.ssl.SSLHandshakeException("handshake").apply {
                initCause(java.security.cert.CertificateException("Trust anchor for certification path not found."))
            }).contains("Trust anchor")
        )
        assertTrue(describeNetworkError(java.io.InterruptedIOException("timeout")).startsWith("Timed out"))
    }
}
