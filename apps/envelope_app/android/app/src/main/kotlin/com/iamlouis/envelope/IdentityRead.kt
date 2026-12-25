package com.iamlouis.envelope

import javax.crypto.SecretKey

internal data class StoreReadSpec(
    val alias: String,
    val algorithm: String,
    val keySize: Int,
    val blockMode: String,
    val padding: String,
)

internal typealias StoreReadKey = (StoreReadSpec) -> SecretKey

// One synchronous MethodChannel operation. Only the key handle can be
// shared. Each slot must still parse its record, create and initialize
// its own cipher and complete its own decryption before returning.
internal fun readIdentityPair(
    loadKey: StoreReadKey,
    readIdentity: (StoreReadKey) -> Map<String, Any?>?,
    readState: (StoreReadKey) -> String?,
): Pair<Map<String, Any?>?, String?> {
    var binding: StoreReadSpec? = null
    var handle: SecretKey? = null
    try {
        val identity = readIdentity { spec ->
            loadKey(spec).also {
                binding = spec
                handle = it
            }
        }
        val state = readState { spec ->
            val first = handle
            if (first != null && spec == binding) first else loadKey(spec)
        }
        return identity to state
    } finally {
        handle = null
    }
}
