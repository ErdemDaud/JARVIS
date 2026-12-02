package com.higgsoft.jarvis

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume

/**
 * Finding the machine, proving who we are, and talking to it.
 *
 * The address is never stored, only the machine's name — a router hands out a
 * different one whenever it feels like it, so every connection starts by asking
 * the network where JARVIS is now. That is what makes reconnecting after a
 * network change automatic rather than something to fix by hand.
 */
class Link(private val context: Context, private val store: Store) {

    private val http = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(300, TimeUnit.SECONDS)      // a local model can think for a while
        .writeTimeout(60, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    @Volatile var base: String? = null
        private set

    // ── discovery ──────────────────────────────────────────────────────
    /**
     * Where the assistant is right now.
     *
     * mDNS first, because it survives a new address. If the network blocks
     * multicast — some routers do — fall back to the last address that worked,
     * then to a sweep of the subnet.
     */
    suspend fun locate(): String? {
        resolveByMdns()?.let { base = it; store.lastAddress = it; return it }

        store.lastAddress?.let { if (reachable(it)) { base = it; return it } }

        sweepSubnet()?.let { base = it; store.lastAddress = it; return it }
        return null
    }

    private suspend fun resolveByMdns(): String? = withTimeoutOrNull(4500) {
        suspendCancellableCoroutine { cont ->
            val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
            var settled = false

            val resolveListener = object : NsdManager.ResolveListener {
                override fun onResolveFailed(info: NsdServiceInfo, code: Int) {
                    if (!settled) { settled = true; cont.resume(null) }
                }

                override fun onServiceResolved(info: NsdServiceInfo) {
                    if (settled) return
                    settled = true
                    val host = info.host?.hostAddress
                    cont.resume(if (host != null) "http://$host:${info.port}" else null)
                }
            }

            val discovery = object : NsdManager.DiscoveryListener {
                override fun onDiscoveryStarted(type: String) {}
                override fun onStartDiscoveryFailed(type: String, code: Int) {
                    if (!settled) { settled = true; cont.resume(null) }
                }
                override fun onStopDiscoveryFailed(type: String, code: Int) {}
                override fun onDiscoveryStopped(type: String) {}
                override fun onServiceLost(info: NsdServiceInfo) {}
                override fun onServiceFound(info: NsdServiceInfo) {
                    @Suppress("DEPRECATION")
                    nsd.resolveService(info, resolveListener)
                }
            }

            try {
                nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discovery)
            } catch (e: Exception) {
                if (!settled) { settled = true; cont.resume(null) }
            }

            cont.invokeOnCancellation {
                runCatching { nsd.stopServiceDiscovery(discovery) }
            }
        }
    }

    /** Last resort: try every address on this subnet, briefly, in parallel. */
    private suspend fun sweepSubnet(): String? = withContext(Dispatchers.IO) {
        val self = localAddress() ?: return@withContext null
        val prefix = self.substringBeforeLast('.')
        val port = store.lastPort

        val found = java.util.concurrent.atomic.AtomicReference<String?>(null)
        val pool = java.util.concurrent.Executors.newFixedThreadPool(32)
        try {
            (1..254).map { i ->
                pool.submit {
                    if (found.get() != null) return@submit
                    val candidate = "http://$prefix.$i:$port"
                    if (reachable(candidate, quick = true)) found.compareAndSet(null, candidate)
                }
            }.forEach { runCatching { it.get(3, TimeUnit.SECONDS) } }
        } finally {
            pool.shutdownNow()
        }
        found.get()
    }

    private fun localAddress(): String? = runCatching {
        java.net.NetworkInterface.getNetworkInterfaces().toList()
            .flatMap { it.inetAddresses.toList() }
            .firstOrNull { !it.isLoopbackAddress && it is java.net.Inet4Address }
            ?.hostAddress
    }.getOrNull()

    /** Is this a JARVIS? /api/hello answers without a token, by design. */
    fun reachable(candidate: String, quick: Boolean = false): Boolean = runCatching {
        val client = if (quick) {
            http.newBuilder().connectTimeout(350, TimeUnit.MILLISECONDS)
                .readTimeout(600, TimeUnit.MILLISECONDS).build()
        } else http
        client.newCall(Request.Builder().url("$candidate/api/hello").build()).execute().use { r ->
            r.isSuccessful && (r.body?.string() ?: "").contains("\"service\":\"jarvis\"")
        }
    }.getOrDefault(false)

    // ── pairing ────────────────────────────────────────────────────────
    /**
     * Trade the code from the desktop's QR for a lasting token.
     *
     * The QR carries the address too, so a phone that has never seen this
     * machine does not need discovery to work the first time.
     */
    suspend fun pair(host: String, port: Int, code: String, name: String): Result<Unit> =
        withContext(Dispatchers.IO) {
            val candidate = "http://$host:$port"
            val body = JSONObject()
                .put("code", code)
                .put("name", name)
                .toString()
                .toRequestBody(JSON)

            runCatching {
                http.newCall(
                    Request.Builder().url("$candidate/api/pair").post(body).build()
                ).execute().use { response ->
                    val text = response.body?.string().orEmpty()
                    if (!response.isSuccessful) {
                        val reason = runCatching { JSONObject(text).optString("error") }.getOrNull()
                        throw IOException(reason.takeUnless { it.isNullOrBlank() } ?: "pairing was refused")
                    }
                    val json = JSONObject(text)
                    store.token = json.getString("token")
                    store.lastAddress = candidate
                    store.lastPort = port
                    base = candidate
                }
            }
        }

    // ── talking ────────────────────────────────────────────────────────
    private fun authed(builder: Request.Builder): Request.Builder {
        store.token?.let { builder.header("Authorization", "Bearer $it") }
        return builder
    }

    suspend fun get(path: String): JSONObject? = withContext(Dispatchers.IO) {
        val root = base ?: return@withContext null
        runCatching {
            http.newCall(authed(Request.Builder().url("$root$path")).build()).execute().use { r ->
                if (!r.isSuccessful) null else JSONObject(r.body?.string().orEmpty())
            }
        }.getOrNull()
    }

    suspend fun ask(text: String): Result<String> = withContext(Dispatchers.IO) {
        val root = base ?: return@withContext Result.failure(IOException("not connected"))
        val body = JSONObject().put("text", text).put("source", "phone").toString().toRequestBody(JSON)
        runCatching {
            http.newCall(
                authed(Request.Builder().url("$root/api/chat").post(body)).build()
            ).execute().use { response ->
                if (response.code == 401) throw IOException("this phone is no longer paired")
                if (!response.isSuccessful) throw IOException("the assistant returned ${response.code}")
                JSONObject(response.body?.string().orEmpty()).optString("text")
            }
        }
    }

    suspend fun upload(name: String, mime: String, bytes: ByteArray): Result<String> =
        withContext(Dispatchers.IO) {
            val root = base ?: return@withContext Result.failure(IOException("not connected"))
            val form = MultipartBody.Builder().setType(MultipartBody.FORM)
                .addFormDataPart("file", name, bytes.toRequestBody(mime.toMediaType()))
                .build()
            runCatching {
                http.newCall(
                    authed(Request.Builder().url("$root/api/documents").post(form)).build()
                ).execute().use { response ->
                    val json = JSONObject(response.body?.string().orEmpty())
                    if (!response.isSuccessful) throw IOException(json.optString("error", "upload failed"))
                    json.optString("summary")
                }
            }
        }

    /** Bytes of a document or a rendered page, for showing it on the phone. */
    suspend fun fetchBytes(path: String): ByteArray? = withContext(Dispatchers.IO) {
        val root = base ?: return@withContext null
        runCatching {
            http.newCall(authed(Request.Builder().url("$root$path")).build()).execute().use { r ->
                if (r.isSuccessful) r.body?.bytes() else null
            }
        }.getOrNull()
    }

    // ── live events ────────────────────────────────────────────────────
    fun openEvents(onEvent: (JSONObject) -> Unit, onClosed: () -> Unit): WebSocket? {
        val root = base ?: return null
        val token = store.token ?: return null
        val url = root.replaceFirst("http", "ws") + "/ws?token=$token"
        return http.newWebSocket(
            Request.Builder().url(url).build(),
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    runCatching { onEvent(JSONObject(text)) }
                }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = onClosed()
                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = onClosed()
            },
        )
    }

    companion object {
        const val SERVICE_TYPE = "_jarvis._tcp"
        private val JSON = "application/json; charset=utf-8".toMediaType()
    }
}
