package dev.agentmonitor

import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.time.Instant
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class RelayConfigAndLanTest {
    private val viewer = "viewer_test_123"
    private val lanOrigins = listOf(
        "http://192.168.1.20:8765", "http://[2001:db8::20]:8765", "http://relay.example.com:8765",
        "http://100.64.10.20:8765", "http://relay.tailnet.example:8765", "http://203.0.113.20:8765",
    )
    private fun parse(url: String, lan: Boolean, debug: Boolean = false) =
        RelayConfig.parse(url, viewer, allowDebugLoopback = debug, allowLanHttp = lan)
    private fun uri(url: String, scheme: String = "agentmonitorlan") =
        "$scheme://pair?v=1&url=${URLEncoder.encode(url, StandardCharsets.UTF_8.name())}&token=$viewer&label=Test+relay"

    @Test fun serverKeepsHttpsAndExactDebugLoopbackPolicy() {
        for (origin in lanOrigins + listOf("http://localhost:8765", "http://[::1]:8765")) {
            assertNull(origin, parse(origin, lan = false))
            assertNull(origin, parse(origin, lan = false, debug = true))
        }
        assertNull(parse("http://127.0.0.1:8765", lan = false))
        assertNotNull(parse("http://127.0.0.1:8765", lan = false, debug = true))
        assertNotNull(parse("https://relay.example.com", lan = false))
    }

    @Test fun lanAllowsSavedIpv4Ipv6HostnameOverlayAndHttpsOrigins() {
        for (url in lanOrigins + "https://relay.example.com") {
            val first = requireNotNull(parse(url, lan = true))
            val restored = RelayConfig.parse(first.origin.toString(), first.viewerToken,
                allowDebugLoopback = false, allowLanHttp = true)
            assertEquals(first, restored)
            val result = PairingUriParser.parse(uri(url), allowDebugLoopback = false, allowLanHttp = true)
            assertTrue(url, result is PairingParseResult.Success)
            assertEquals(first, ((result as PairingParseResult.Success).draft as PairingDraft.Remote).config)
        }
    }

    @Test fun configAndPairingRejectInvalidOriginsInBothModes() {
        val badUrls = listOf(
            "http://user:pass@relay.example.com", "http://@relay.example.com", "http://relay.example.com@evil.example.com",
            "https://relay.example.com/path", "https://relay.example.com/..", "https://relay.example.com/%2e%2e",
            "https://relay.example.com?query=x", "https://relay.example.com?", "https://relay.example.com#fragment",
            "https://relay.example.com#", "https://relay.example.com\\evil", "https://relay.example.com\n",
            "http://relay.example.com:65536", "http://[2001:db8::20", "http:///relay.example.com",
            "http:relay.example.com", "ws://relay.example.com", "file:///tmp/relay", "https://relay.example.com:0",
        )
        for (lan in listOf(false, true)) for (url in badUrls) {
            assertNull("lan=$lan $url", parse(url, lan))
            assertTrue("lan=$lan $url", PairingUriParser.parse(uri(url, if (lan) "agentmonitorlan" else "agentmonitor"),
                allowDebugLoopback = false, allowLanHttp = lan) is PairingParseResult.Failure)
        }
    }

    @Test fun legacyPairingKeysTokensAndHttpsCodesRemainCompatible() {
        val legacy = uri("https://relay.example.com", "agentmonitor")
        val server = PairingUriParser.parse(legacy, allowDebugLoopback = false, allowLanHttp = false)
        val lan = PairingUriParser.parse(legacy, allowDebugLoopback = false, allowLanHttp = true)
        assertTrue(server is PairingParseResult.Success)
        assertEquals(server, lan)
        assertEquals("Test relay", (server as PairingParseResult.Success).draft.label)
        val ipv6 = PairingUriParser.parse(uri("http://[2001:db8::20]:8765"),
            allowDebugLoopback = false, allowLanHttp = true) as PairingParseResult.Success
        assertEquals("[2001:db8::20]:8765", ipv6.draft.hostDisplay)
        for (suffix in listOf("&source=dsh", "&v=1", "&url=https%3A%2F%2Fother.example.com", "#x")) {
            assertTrue(PairingUriParser.parse(legacy + suffix, allowLanHttp = true) is PairingParseResult.Failure)
        }
        for (token in listOf("amc_write_key", "amc1-write-key", "token with space", "")) {
            assertNull(RelayConfig.parse("https://relay.example.com", token, allowLanHttp = true))
        }
    }

    @Test fun aLanSchemeNeverWidensServerTransportPolicy() {
        for (url in lanOrigins + "https://relay.example.com") {
            assertTrue(PairingUriParser.parse(uri(url), allowDebugLoopback = false,
                allowLanHttp = false) is PairingParseResult.Failure)
        }
        assertEquals(if (BuildConfig.ALLOW_LAN_HTTP) "agentmonitorlan" else "agentmonitor", BuildConfig.PAIRING_SCHEME)
        assertNotNull(RelayConfig.parse("https://relay.example.com", viewer))
        assertEquals(BuildConfig.ALLOW_LAN_HTTP, RelayConfig.parse(lanOrigins.first(), viewer) != null)
    }

    @Test fun v2DesktopPairingAlwaysKeepsHttpsAndItsIdentityInBothBuildPolicies() {
        val now = Instant.ofEpochSecond(1_800_000_000)
        val device = "12345678-1234-4abc-9def-1234567890ab"
        val fingerprint = "sha256:" + "A".repeat(43)
        val fields = "v=2&mode=lan&device_id=$device&name=Desktop&host=192.0.2.8&port=8765" +
            "&fp=$fingerprint&secret=${"B".repeat(43)}&exp=${now.epochSecond + 300}"
        for (lan in listOf(false, true)) {
            val schemes = if (lan) listOf("agentmonitor", "agentmonitorlan") else listOf("agentmonitor")
            for (scheme in schemes) {
                val raw = "$scheme://pair?$fields"
                val parsed = PairingUriParser.parse(raw, allowDebugLoopback = false, now = now, allowLanHttp = lan)
                val draft = (parsed as PairingParseResult.Success).draft as PairingDraft.Lan
                assertTrue(draft.endpoint.isHttps)
                assertEquals(device, draft.deviceId)
                assertEquals(fingerprint, draft.spkiFingerprint)
                assertTrue(PairingUriParser.parse(raw.replace("host=192.0.2.8", "host=http%3A%2F%2F192.0.2.8"),
                    now = now, allowLanHttp = lan) is PairingParseResult.Failure)
            }
        }
    }

    @Test fun cameraDisabledBuildStillStagesManualPairingForExplicitConfirmation() {
        assertFalse(BuildConfig.ENABLE_QR_SCANNER)
        val state = ConnectSheetState()
        state.pairingInput = uri("https://relay.example.com", BuildConfig.PAIRING_SCHEME)
        state.stage(state.pairingInput)
        assertTrue(state.open)
        assertFalse(state.scannerOpen)
        assertTrue(state.draft is PairingDraft.Remote)
        assertEquals("", state.pairingInput)
        assertFalse(state.draft.toString().contains(viewer))
        state.pairingInput = "unfinished private input"
        state.close()
        assertNull(state.draft)
        assertEquals("", state.pairingInput)
        assertFalse(state.open)
    }

    @Test fun viewerCredentialIsAttachedOnlyToTheConfiguredOrigin() {
        val config = requireNotNull(parse(lanOrigins.first(), lan = true))
        val sameOrigin = config.origin.newBuilder().addPathSegments("api/v1/snapshot").build()
        val request = RelayStreamClient.request(config, sameOrigin)
        assertEquals("GET", request.method)
        assertEquals("Bearer $viewer", request.header("Authorization"))
        for (other in listOf("https://192.168.1.20:8765/api/v1/snapshot", "http://192.168.1.20:8766/ws/v1/stream",
            "http://other.example.com:8765/api/v1/snapshot", "http://user@192.168.1.20:8765/api/v1/snapshot")) {
            assertFalse(config.contains(other.toHttpUrl()))
            assertThrows(IllegalArgumentException::class.java) { RelayStreamClient.request(config, other.toHttpUrl()) }
        }
        for (client in listOf(RelayStreamClient.http, RelayStreamClient.wsHttp)) {
            assertFalse(client.followRedirects)
            assertFalse(client.followSslRedirects)
        }
    }
}
