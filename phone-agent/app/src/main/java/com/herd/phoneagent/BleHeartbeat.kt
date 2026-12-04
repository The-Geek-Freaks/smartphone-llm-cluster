package com.herd.phoneagent

/**
 * Pure (Android-free) logic of the BLE heartbeat: packet pack/unpack, slot id hash,
 * sightings table, JSON rendering and error-code mapping. See BLE-HEARTBEAT.md.
 *
 * Payload v1 (8 bytes, carried as Service Data under SERVICE_UUID):
 *  0      version (=1)
 *  1..2   slot id, uint16 big endian (FNV-1a 32 of slot name, upper xor lower half)
 *  3      flags: bit0 wifi, bit1 wireless debugging, bit2 charging (bits 3..7 reserved, sent as 0)
 *  4      battery percent 0..100, 255 = unknown
 *  5..6   counter, uint16 big endian, +1 per tick, wraps
 *  7      CRC-8 (poly 0x07, init 0) over bytes 0..6
 */
object BleHeartbeat {
    const val VERSION = 1
    const val PAYLOAD_SIZE = 8
    const val SERVICE_UUID = "6b1f7a52-3c0e-4d8a-9f21-5e4a8c7d1b03"
    const val FLAG_WIFI = 0x01
    const val FLAG_WIRELESS_DEBUGGING = 0x02
    const val FLAG_CHARGING = 0x04
    const val BATTERY_UNKNOWN = 255
    const val MAX_SLOT_LENGTH = 32

    data class Frame(val version: Int, val id: Int, val flags: Int, val battery: Int, val counter: Int) {
        val wifi get() = flags and FLAG_WIFI != 0
        val wirelessDebugging get() = flags and FLAG_WIRELESS_DEBUGGING != 0
        val charging get() = flags and FLAG_CHARGING != 0
    }

    /** 1..32 chars of [A-Za-z0-9_-]; anything else is invalid (null). */
    fun isValidSlotName(name: String?): Boolean =
        name != null && name.length in 1..MAX_SLOT_LENGTH &&
            name.all { it in 'a'..'z' || it in 'A'..'Z' || it in '0'..'9' || it == '_' || it == '-' }

    fun slotId(name: String?): Int? {
        if (!isValidSlotName(name)) return null
        var h = 0x811C9DC5L
        for (c in name!!) { h = ((h xor c.code.toLong()) * 0x01000193L) and 0xFFFFFFFFL }
        return (((h ushr 16) xor h) and 0xFFFFL).toInt()
    }

    const val BT_ENABLE_MIN_INTERVAL_MS = 60_000L
    const val BT_ENABLE_NEVER = -1L

    /**
     * May the service call BluetoothAdapter.enable() now? Only if a role is wanted, the adapter exists and is off,
     * SDK < 33 (refused for apps from 33), BLUETOOTH_CONNECT is granted on 31/32, and the last try is at least 60 s ago.
     * lastAttemptMs = BT_ENABLE_NEVER if never tried; times are SystemClock.elapsedRealtime().
     */
    fun mayEnableBluetooth(wanted: Boolean, adapterPresent: Boolean, adapterEnabled: Boolean, sdk: Int,
                           connectGranted: Boolean, nowMs: Long, lastAttemptMs: Long): Boolean {
        if (!wanted || !adapterPresent || adapterEnabled || sdk >= 33) return false
        if (sdk >= 31 && !connectGranted) return false
        return lastAttemptMs == BT_ENABLE_NEVER || nowMs - lastAttemptMs >= BT_ENABLE_MIN_INTERVAL_MS
    }

    fun idHex(id: Int): String = "%04x".format(id and 0xFFFF)

    fun crc8(data: ByteArray, length: Int = data.size): Int {
        var crc = 0
        for (i in 0 until length) {
            crc = crc xor (data[i].toInt() and 0xFF)
            repeat(8) { crc = if (crc and 0x80 != 0) ((crc shl 1) xor 0x07) and 0xFF else (crc shl 1) and 0xFF }
        }
        return crc
    }

    /** Returns null if a field is out of range. */
    fun pack(f: Frame): ByteArray? {
        if (f.version != VERSION || f.id !in 0..0xFFFF || f.flags !in 0..0xFF || f.counter !in 0..0xFFFF) return null
        if (f.battery != BATTERY_UNKNOWN && f.battery !in 0..100) return null
        val b = ByteArray(PAYLOAD_SIZE)
        b[0] = f.version.toByte()
        b[1] = (f.id shr 8).toByte(); b[2] = f.id.toByte()
        b[3] = f.flags.toByte()
        b[4] = f.battery.toByte()
        b[5] = (f.counter shr 8).toByte(); b[6] = f.counter.toByte()
        b[7] = crc8(b, 7).toByte()
        return b
    }

    /** Returns null for wrong length, wrong version, bad CRC or battery out of range. */
    fun unpack(b: ByteArray?): Frame? {
        if (b == null || b.size != PAYLOAD_SIZE) return null
        if ((b[7].toInt() and 0xFF) != crc8(b, 7)) return null
        val version = b[0].toInt() and 0xFF
        if (version != VERSION) return null
        val battery = b[4].toInt() and 0xFF
        if (battery != BATTERY_UNKNOWN && battery > 100) return null
        return Frame(
            version,
            ((b[1].toInt() and 0xFF) shl 8) or (b[2].toInt() and 0xFF),
            b[3].toInt() and 0xFF,
            battery,
            ((b[5].toInt() and 0xFF) shl 8) or (b[6].toInt() and 0xFF)
        )
    }

    fun nextCounter(c: Int): Int = (c + 1) and 0xFFFF

    fun flags(wifi: Boolean, wirelessDebugging: Boolean, charging: Boolean): Int =
        (if (wifi) FLAG_WIFI else 0) or (if (wirelessDebugging) FLAG_WIRELESS_DEBUGGING else 0) or (if (charging) FLAG_CHARGING else 0)

    // Android constants: AdvertiseCallback.ADVERTISE_FAILED_*
    fun advertiseFailure(code: Int): String = when (code) {
        1 -> "advertise_data_too_large"
        2 -> "advertise_too_many_advertisers"
        3 -> "advertise_already_started"
        4 -> "advertise_internal_error"
        5 -> "advertise_feature_unsupported"
        else -> "advertise_failed_$code"
    }

    // Android constants: ScanCallback.SCAN_FAILED_*
    fun scanFailure(code: Int): String = when (code) {
        1 -> "scan_already_started"
        2 -> "scan_registration_failed"
        3 -> "scan_internal_error"
        4 -> "scan_feature_unsupported"
        5 -> "scan_out_of_hardware_resources"
        6 -> "scan_too_frequent"
        else -> "scan_failed_$code"
    }
}

class Sighting(
    val id: Int, val version: Int, var rssi: Int, var flags: Int, var battery: Int, var counter: Int,
    val firstSeenElapsedMs: Long, var lastSeenElapsedMs: Long, var counterChangedElapsedMs: Long, var seenCount: Long
)

/** Latest sighting per slot id, capped (oldest by last sighting is evicted). Not thread-safe; use from one thread. */
class SightingTable(private val max: Int = 64) {
    private val map = LinkedHashMap<Int, Sighting>()
    val size get() = map.size

    fun observe(f: BleHeartbeat.Frame, rssi: Int, nowElapsedMs: Long) {
        val s = map[f.id]
        if (s == null) {
            if (map.size >= max) map.values.minByOrNull { it.lastSeenElapsedMs }?.let { map.remove(it.id) }
            map[f.id] = Sighting(f.id, f.version, rssi, f.flags, f.battery, f.counter, nowElapsedMs, nowElapsedMs, nowElapsedMs, 1)
        } else {
            if (s.counter != f.counter) s.counterChangedElapsedMs = nowElapsedMs
            s.rssi = rssi; s.flags = f.flags; s.battery = f.battery; s.counter = f.counter
            s.lastSeenElapsedMs = nowElapsedMs; s.seenCount++
        }
    }

    fun snapshot(): List<Sighting> = map.values.sortedBy { it.id }

    fun toJson(writtenWallMs: Long, nowElapsedMs: Long, rejected: Long): String {
        val sb = StringBuilder(256 + map.size * 260)
        sb.append("{\"schema\":1,\"written_ms\":").append(writtenWallMs)
            .append(",\"max_entries\":").append(max)
            .append(",\"rejected_packets\":").append(rejected)
            .append(",\"count\":").append(map.size).append(",\"sightings\":[")
        var first = true
        for (s in snapshot()) {
            if (!first) sb.append(',')
            first = false
            val age = (nowElapsedMs - s.lastSeenElapsedMs).coerceAtLeast(0)
            val f = BleHeartbeat.Frame(s.version, s.id, s.flags, s.battery, s.counter)
            sb.append("{\"id\":\"").append(BleHeartbeat.idHex(s.id)).append('"')
                .append(",\"version\":").append(s.version)
                .append(",\"rssi_dbm\":").append(s.rssi)
                .append(",\"age_ms\":").append(age)
                .append(",\"last_seen_ms\":").append(writtenWallMs - age)
                .append(",\"counter\":").append(s.counter)
                .append(",\"counter_age_ms\":").append((nowElapsedMs - s.counterChangedElapsedMs).coerceAtLeast(0))
                .append(",\"seen_count\":").append(s.seenCount)
                .append(",\"first_seen_age_ms\":").append((nowElapsedMs - s.firstSeenElapsedMs).coerceAtLeast(0))
                .append(",\"wifi\":").append(f.wifi)
                .append(",\"wireless_debugging\":").append(f.wirelessDebugging)
                .append(",\"charging\":").append(f.charging)
                .append(",\"battery_pct\":").append(if (s.battery == BleHeartbeat.BATTERY_UNKNOWN) "null" else s.battery.toString())
                .append('}')
        }
        return sb.append("]}").toString()
    }
}

/** Own state of this phone (files/herd/ble-state.json). No secrets, no personal data. */
class BleState {
    var serviceRunning = false
    var sendRequested = false
    var sending = false
    var listenRequested = false
    var listening = false
    var slot = ""
    var slotId = ""
    var tx = ""
    var wakelock = false
    var bluetooth = "unknown"
    var sdk = 0
    var btEnableAttempts = 0
    var btEnableResult = ""
    var counter = 0
    var sendError = ""
    var listenError = ""
    var lastError = ""
    var lastErrorMs = 0L
    var timeMs = 0L

    fun toJson(): String = StringBuilder(512)
        .append("{\"schema\":1,\"time_ms\":").append(timeMs)
        .append(",\"service_running\":").append(serviceRunning)
        .append(",\"send_requested\":").append(sendRequested)
        .append(",\"sending\":").append(sending)
        .append(",\"listen_requested\":").append(listenRequested)
        .append(",\"listening\":").append(listening)
        .append(",\"slot\":").append(q(slot))
        .append(",\"slot_id\":").append(q(slotId))
        .append(",\"tx\":").append(q(tx))
        .append(",\"wakelock\":").append(wakelock)
        .append(",\"bluetooth\":").append(q(bluetooth))
        .append(",\"sdk\":").append(sdk)
        .append(",\"counter\":").append(counter)
        .append(",\"send_error\":").append(q(sendError))
        .append(",\"listen_error\":").append(q(listenError))
        .append(",\"last_error\":").append(q(lastError))
        .append(",\"last_error_ms\":").append(lastErrorMs)
        .append(",\"bt_enable_attempts\":").append(btEnableAttempts)
        .append(",\"bt_enable_result\":").append(q(btEnableResult))
        .append('}').toString()

    companion object {
        fun q(s: String): String {
            val sb = StringBuilder("\"")
            for (c in s) when {
                c == '"' -> sb.append("\\\"")
                c == '\\' -> sb.append("\\\\")
                c < ' ' -> sb.append("\\u%04x".format(c.code))
                else -> sb.append(c)
            }
            return sb.append('"').toString()
        }
    }
}
