package dev.agentmonitor

import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class LanRedirectPolicyTest {
    @Test fun httpAndWebSocketRedirectsNeverSendTheViewerTokenToAnotherOrigin() {
        for (webSocket in listOf(false, true)) {
            val loopback = InetAddress.getByName("127.0.0.1")
            ServerSocket(0, 2, loopback).use { origin ->
                ServerSocket(0, 2, loopback).use { target ->
                    origin.soTimeout = 5_000
                    target.soTimeout = 300
                    val config = requireNotNull(RelayConfig.parse("http://127.0.0.1:${origin.localPort}",
                        "viewer_test_123", allowDebugLoopback = false, allowLanHttp = true))
                    val worker = Executors.newSingleThreadExecutor()
                    try {
                        val served = worker.submit {
                            origin.accept().use { socket ->
                                socket.soTimeout = 5_000
                                val headers = socket.readHeaders()
                                assertEquals("Bearer viewer_test_123", headers["authorization"])
                                val location = "http://127.0.0.1:${target.localPort}/unexpected"
                                socket.getOutputStream().write(("HTTP/1.1 302 Found\r\nLocation: $location\r\n" +
                                    "Content-Length: 0\r\nConnection: close\r\n\r\n").toByteArray(Charsets.US_ASCII))
                                socket.getOutputStream().flush()
                            }
                        }
                        if (webSocket) {
                            val failed = CompletableDeferred<Int?>()
                            val socket = RelayStreamClient.openStream(config, Subscription(0, null), object : WebSocketListener() {
                                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                                    failed.complete(response?.code)
                                }
                            })
                            try {
                                assertEquals(302, runBlocking { withTimeout(5_000) { failed.await() } })
                            } finally { socket.cancel() }
                        } else {
                            val error = assertThrows(HttpStatusException::class.java) {
                                runBlocking { RelayStreamClient.fetchSnapshot(config) }
                            }
                            assertEquals(302, error.code)
                        }
                        served.get(5, TimeUnit.SECONDS)
                        assertThrows(SocketTimeoutException::class.java) { target.accept().close() }
                    } finally {
                        worker.shutdownNow()
                    }
                }
            }
        }
    }

    private fun Socket.readHeaders(): Map<String, String> {
        val reader = getInputStream().bufferedReader(Charsets.US_ASCII)
        require(reader.readLine().startsWith("GET "))
        return buildMap {
            while (true) {
                val line = reader.readLine() ?: error("Truncated request")
                if (line.isEmpty()) break
                val parts = line.split(':', limit = 2)
                require(parts.size == 2)
                put(parts[0].lowercase(), parts[1].trim())
            }
        }
    }
}
