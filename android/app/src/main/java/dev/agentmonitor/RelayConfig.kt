package dev.agentmonitor

import java.net.URI
import java.net.URISyntaxException
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** A user-selected root origin and its read-only credential, never a redirect target. */
internal data class RelayConfig private constructor(val origin: HttpUrl, val viewerToken: String) {
    fun contains(url: HttpUrl): Boolean = origin.scheme == url.scheme && origin.host == url.host &&
        origin.port == url.port && url.username.isEmpty() && url.password.isEmpty()

    companion object {
        fun parse(
            url: String,
            token: String,
            allowDebugLoopback: Boolean = BuildConfig.DEBUG,
            allowLanHttp: Boolean = BuildConfig.ALLOW_LAN_HTTP,
        ): RelayConfig? {
            val raw = url.trim()
            if (url.any { it.isISOControl() } || raw.isEmpty() ||
                raw.any { it.isWhitespace() || it == '\\' } || '@' in raw
            ) {
                return null
            }
            val uri = try { URI(raw) } catch (_: URISyntaxException) { return null }
            // Check before HttpUrl canonicalizes dot paths, slashes, or empty userinfo.
            if (uri.isOpaque || uri.port == 0 || uri.rawAuthority.isNullOrEmpty() || uri.rawUserInfo != null ||
                uri.rawPath.orEmpty() !in setOf("", "/") || uri.rawQuery != null || uri.rawFragment != null
            ) return null
            val origin = raw.toHttpUrlOrNull() ?: return null
            val debugLoopback = allowDebugLoopback && origin.scheme == "http" && origin.host == "127.0.0.1"
            val allowedTransport = origin.isHttps || (origin.scheme == "http" && (allowLanHttp || debugLoopback))
            val collectorToken = token.startsWith("amc_", ignoreCase = true) ||
                token.startsWith("amc1-", ignoreCase = true)
            if (!allowedTransport || origin.encodedPath != "/" || origin.query != null || origin.fragment != null ||
                origin.username.isNotEmpty() || origin.password.isNotEmpty() || token.isEmpty() || collectorToken ||
                token.any { it.code !in 33..126 }
            ) return null
            return RelayConfig(origin, token)
        }
    }
}
