package com.iamlouis.envelope

import javax.crypto.SecretKey

// Offline JVM check. No Android framework, platform keys or app files.
private class TestHandle : SecretKey {
    override fun getAlgorithm() = "AES"
    override fun getFormat(): String? = null
    override fun getEncoded(): ByteArray? = null
}

fun main() {
    val spec = StoreReadSpec("a", "AES-256-GCM", 256, "GCM", "NoPadding")
    val mismatched = listOf(
        spec.copy(alias = "b"),
        spec.copy(algorithm = "AES-128-GCM"),
        spec.copy(keySize = 128),
        spec.copy(blockMode = "CBC"),
        spec.copy(padding = "PKCS7Padding"),
    )
    var last: SecretKey? = null
    for (next in listOf(spec, spec.copy()) + mismatched) {
        var lookups = 0
        var opened = 0
        var first: SecretKey? = null
        val pair = readIdentityPair(
            loadKey = { lookups++; TestHandle() },
            readIdentity = { resolve ->
                check(++opened == 1)
                first = resolve(spec)
                check(first !== last)
                mapOf("sample" to true)
            },
            readState = { resolve ->
                check(++opened == 2)
                val second = resolve(next)
                check((second === first) == (next == spec))
                "test state"
            },
        )
        last = first
        check(pair.first?.get("sample") == true && pair.second == "test state")
        check(opened == 2 && lookups == if (next == spec) 1 else 2)
    }

    for (hasIdentity in listOf(false, true)) {
        for (hasState in listOf(false, true)) {
            var reads = 0
            val pair = readIdentityPair(
                loadKey = { reads++; TestHandle() },
                readIdentity = { resolve ->
                    if (hasIdentity) { resolve(spec); emptyMap() } else null
                },
                readState = { resolve ->
                    if (hasState) { resolve(spec); "state" } else null
                },
            )
            check((pair.first != null) == hasIdentity)
            check((pair.second != null) == hasState)
            check(reads == if (hasIdentity || hasState) 1 else 0)
        }
    }

    for (fail in listOf("lookup", "identity", "state")) {
        var lookups = 0
        var stateReads = 0
        val failure = IllegalStateException(fail)
        val error = runCatching {
            readIdentityPair(
                loadKey = {
                    lookups++
                    if (fail == "lookup") throw failure
                    TestHandle()
                },
                readIdentity = { resolve ->
                    resolve(spec)
                    if (fail == "identity") throw failure
                    emptyMap()
                },
                readState = { resolve ->
                    stateReads++
                    resolve(spec)
                    throw failure
                },
            )
        }.exceptionOrNull()
        check(error === failure)
        check(lookups == 1 && stateReads == if (fail == "state") 1 else 0)
    }
}
