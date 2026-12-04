package com.herd.phoneagent

/** Pure logic of the Wi-Fi Direct link (P2pLinkService): input validation, retry rule, state JSON. No Android classes. */
object P2pLink {
    const val SCHEMA = 1
    const val RETRY_MS = 30000L
    const val NEVER = Long.MIN_VALUE / 2

    private val NAME_RE = Regex("DIRECT-[A-Za-z0-9]{2}[A-Za-z0-9_-]{0,22}")

    fun isValidName(name: String?): Boolean = name != null && NAME_RE.matches(name)

    /** 8 to 63 printable ASCII characters (0x20..0x7E). */
    fun isValidPass(pass: String?): Boolean = pass != null && pass.length in 8..63 && pass.all { it in ' '..'~' }

    /** null (extra absent) means the default "2"; anything but 2, 5, auto is invalid (returns null for invalid). */
    fun normalizeBand(band: String?): String? = when (band) {
        null -> "2"
        "2", "5", "auto" -> band
        else -> null
    }

    /** "" when everything is valid, else the first error in the order name, pass, band. */
    fun validate(name: String?, pass: String?, band: String?): String = when {
        !isValidName(name) -> "name_invalid"
        !isValidPass(pass) -> "pass_invalid"
        normalizeBand(band) == null -> "band_invalid"
        else -> ""
    }

    /** Role is established when a group exists, the role matches and (if the name is known) it is the wanted network. */
    fun roleEstablished(wanted: String, groupFormed: Boolean, isOwner: Boolean, networkName: String, wantedName: String): Boolean {
        if (!groupFormed) return false
        if (networkName.isNotEmpty() && networkName != wantedName) return false
        return when (wanted) {
            "owner" -> isOwner
            "client" -> !isOwner
            else -> false
        }
    }

    /** Retry every RETRY_MS while a role is wanted and not established. */
    fun mayRetry(wanted: String, established: Boolean, nowMs: Long, lastAttemptMs: Long): Boolean =
        (wanted == "owner" || wanted == "client") && !established && nowMs - lastAttemptMs >= RETRY_MS

    /** WifiP2pManager.ActionListener failure codes. */
    fun failure(op: String, code: Int): String = op + "_failed_" + when (code) {
        0 -> "error"
        1 -> "p2p_unsupported"
        2 -> "busy"
        3 -> "no_service_requests"
        else -> "code_$code"
    }
}

/** Own state (files/herd/p2p-state.json). Never contains the passphrase. */
class P2pState {
    var timeMs = 0L
    var serviceRunning = false
    var wanted = "none"
    var groupFormed = false
    var isOwner = false
    var networkName = ""
    var iface = ""
    var ownAddress = ""
    var ownerAddress = ""
    var frequencyMhz = 0
    var clients = 0
    var attempts = 0
    var lastError = ""
    var lastErrorMs = 0L
    var sdk = 0

    fun clearGroup() {
        groupFormed = false; isOwner = false; networkName = ""; iface = ""; ownAddress = ""; ownerAddress = ""; frequencyMhz = 0; clients = 0
    }

    fun toJson(): String {
        val q = BleState.Companion::q
        return StringBuilder(512)
            .append("{\"schema\":").append(P2pLink.SCHEMA)
            .append(",\"time_ms\":").append(timeMs)
            .append(",\"service_running\":").append(serviceRunning)
            .append(",\"wanted\":").append(q(wanted))
            .append(",\"group_formed\":").append(groupFormed)
            .append(",\"is_owner\":").append(isOwner)
            .append(",\"network_name\":").append(q(networkName))
            .append(",\"interface\":").append(q(iface))
            .append(",\"own_address\":").append(q(ownAddress))
            .append(",\"owner_address\":").append(q(ownerAddress))
            .append(",\"frequency_mhz\":").append(frequencyMhz)
            .append(",\"clients\":").append(clients)
            .append(",\"attempts\":").append(attempts)
            .append(",\"last_error\":").append(q(lastError))
            .append(",\"last_error_ms\":").append(lastErrorMs)
            .append(",\"sdk\":").append(sdk)
            .append('}').toString()
    }
}
