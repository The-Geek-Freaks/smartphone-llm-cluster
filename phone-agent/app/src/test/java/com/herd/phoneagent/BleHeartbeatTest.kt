package com.herd.phoneagent

import org.junit.Assert.*
import org.junit.Test

class BleHeartbeatTest {
    private fun frame(id: Int = 0x1234, flags: Int = 5, battery: Int = 87, counter: Int = 300) =
        BleHeartbeat.Frame(BleHeartbeat.VERSION, id, flags, battery, counter)

    @Test fun roundTripBasic() {
        val f = frame()
        val b = BleHeartbeat.pack(f)!!
        assertEquals(8, b.size)
        assertEquals(f, BleHeartbeat.unpack(b))
        assertTrue(f.wifi); assertFalse(f.wirelessDebugging); assertTrue(f.charging)
    }

    @Test fun roundTripBoundaries() {
        for (id in listOf(0, 1, 0xFFFF, 0x8000)) for (c in listOf(0, 1, 255, 256, 0xFFFF))
            for (bat in listOf(0, 50, 100, BleHeartbeat.BATTERY_UNKNOWN)) for (fl in 0..7) {
                val f = frame(id, fl, bat, c)
                assertEquals(f, BleHeartbeat.unpack(BleHeartbeat.pack(f)))
            }
    }

    @Test fun fixedByteLayout() {
        val b = BleHeartbeat.pack(BleHeartbeat.Frame(1, 0xABCD, 0x07, 100, 0x0102))!!
        assertArrayEquals(
            byteArrayOf(1, 0xAB.toByte(), 0xCD.toByte(), 7, 100, 1, 2, BleHeartbeat.crc8(b, 7).toByte()), b)
    }

    @Test fun crcKnownVector() {
        // CRC-8 (poly 0x07, init 0) of "123456789" is 0xF4
        assertEquals(0xF4, BleHeartbeat.crc8("123456789".toByteArray(Charsets.US_ASCII)))
    }

    @Test fun packRejectsOutOfRange() {
        assertNull(BleHeartbeat.pack(frame(id = 0x10000)))
        assertNull(BleHeartbeat.pack(frame(id = -1)))
        assertNull(BleHeartbeat.pack(frame(counter = 0x10000)))
        assertNull(BleHeartbeat.pack(frame(battery = 101)))
        assertNull(BleHeartbeat.pack(frame(battery = 254)))
        assertNull(BleHeartbeat.pack(frame(flags = 256)))
        assertNull(BleHeartbeat.pack(BleHeartbeat.Frame(2, 1, 0, 0, 0)))
    }

    @Test fun unpackRejectsInvalid() {
        val good = BleHeartbeat.pack(frame())!!
        assertNull(BleHeartbeat.unpack(null))
        assertNull(BleHeartbeat.unpack(ByteArray(0)))
        assertNull(BleHeartbeat.unpack(good.copyOf(7)))
        assertNull(BleHeartbeat.unpack(good + 0))
        for (i in good.indices) { // every single-byte corruption is caught (CRC-8 detects all 1-byte errors)
            val bad = good.copyOf(); bad[i] = (bad[i].toInt() xor 0x40).toByte()
            assertNull("byte $i", BleHeartbeat.unpack(bad))
        }
        // valid CRC but wrong version
        val v2 = good.copyOf(); v2[0] = 2; v2[7] = BleHeartbeat.crc8(v2, 7).toByte()
        assertNull(BleHeartbeat.unpack(v2))
        // valid CRC but battery 101
        val bat = good.copyOf(); bat[4] = 101; bat[7] = BleHeartbeat.crc8(bat, 7).toByte()
        assertNull(BleHeartbeat.unpack(bat))
    }

    @Test fun reservedFlagBitsAreTolerated() {
        val b = BleHeartbeat.pack(frame())!!; b[3] = 0xF5.toByte(); b[7] = BleHeartbeat.crc8(b, 7).toByte()
        assertEquals(0xF5, BleHeartbeat.unpack(b)!!.flags)
    }

    @Test fun slotIdFnvVectors() {
        // FNV-1a 32: "a" = 0xE40C292C, "foobar" = 0xBF9CF968; folded: upper16 xor lower16
        assertEquals(0xE40C xor 0x292C, BleHeartbeat.slotId("a"))
        assertEquals(0xBF9C xor 0xF968, BleHeartbeat.slotId("foobar"))
        assertEquals(BleHeartbeat.slotId("Phone08"), BleHeartbeat.slotId("Phone08"))
        assertNotEquals(BleHeartbeat.slotId("Phone08"), BleHeartbeat.slotId("Phone09"))
        assertEquals("cd20", BleHeartbeat.idHex(BleHeartbeat.slotId("a")!!))
        assertEquals("000a", BleHeartbeat.idHex(10))
    }

    @Test fun slotNamesValidation() {
        assertNull(BleHeartbeat.slotId(null))
        assertNull(BleHeartbeat.slotId(""))
        assertNull(BleHeartbeat.slotId("a".repeat(33)))
        assertNotNull(BleHeartbeat.slotId("a".repeat(32)))
        assertNull(BleHeartbeat.slotId("Phone 08"))
        assertNull(BleHeartbeat.slotId("Telefön"))
        assertNull(BleHeartbeat.slotId("a/b"))
        assertNotNull(BleHeartbeat.slotId("Pixel9Pro_x-1"))
    }

    @Test fun counterWraps() {
        assertEquals(1, BleHeartbeat.nextCounter(0))
        assertEquals(0, BleHeartbeat.nextCounter(0xFFFF))
    }

    @Test fun flagsAndErrorMapping() {
        assertEquals(0, BleHeartbeat.flags(false, false, false))
        assertEquals(7, BleHeartbeat.flags(true, true, true))
        assertEquals(2, BleHeartbeat.flags(false, true, false))
        assertEquals("advertise_feature_unsupported", BleHeartbeat.advertiseFailure(5))
        assertEquals("advertise_failed_99", BleHeartbeat.advertiseFailure(99))
        assertEquals("scan_too_frequent", BleHeartbeat.scanFailure(6))
        assertEquals("scan_failed_0", BleHeartbeat.scanFailure(0))
    }

    @Test fun tableTracksFreshVersusFrozen() {
        val t = SightingTable()
        t.observe(frame(counter = 10), -60, 1000)
        t.observe(frame(counter = 10), -62, 4000) // same counter: frozen
        var s = t.snapshot().single()
        assertEquals(10, s.counter); assertEquals(2, s.seenCount)
        assertEquals(1000, s.counterChangedElapsedMs); assertEquals(4000, s.lastSeenElapsedMs); assertEquals(-62, s.rssi)
        t.observe(frame(counter = 11), -61, 9000)
        s = t.snapshot().single()
        assertEquals(9000, s.counterChangedElapsedMs)
    }

    @Test fun tableCapsAtMaxEvictingOldest() {
        val t = SightingTable(64)
        for (i in 0 until 100) t.observe(frame(id = i), -50, 1000L + i)
        assertEquals(64, t.size)
        assertEquals(64, t.snapshot().size)
        assertTrue(t.snapshot().none { it.id < 36 })
        assertTrue(t.snapshot().any { it.id == 99 })
        // a refreshed old entry survives eviction
        t.observe(frame(id = 36), -50, 5000)
        t.observe(frame(id = 200), -50, 5001)
        assertTrue(t.snapshot().any { it.id == 36 })
        assertFalse(t.snapshot().any { it.id == 37 })
    }

    @Test fun jsonShapeAndBound() {
        val t = SightingTable()
        t.observe(frame(id = 0xCD20, flags = 3, battery = BleHeartbeat.BATTERY_UNKNOWN, counter = 7), -70, 1000)
        val j = t.toJson(1_700_000_000_000L, 3000, 2)
        assertTrue(j, j.startsWith("{\"schema\":1,\"written_ms\":1700000000000,"))
        assertTrue(j.contains("\"id\":\"cd20\""))
        assertTrue(j.contains("\"age_ms\":2000"))
        assertTrue(j.contains("\"last_seen_ms\":1699999998000"))
        assertTrue(j.contains("\"wifi\":true,\"wireless_debugging\":true,\"charging\":false,\"battery_pct\":null"))
        assertTrue(j.contains("\"rejected_packets\":2"))
        val big = SightingTable()
        for (i in 0 until 200) big.observe(frame(id = i, battery = 100, counter = 65535), -100, i.toLong())
        assertTrue(big.toJson(1_700_000_000_000L, 5000, 0).length < 32 * 1024)
    }

    @Test fun stateJsonEscapes() {
        val s = BleState(); s.slot = "a\"b\\c"; s.sending = true; s.sendError = "bluetooth_off"
        val j = s.toJson()
        assertTrue(j.contains("\"slot\":\"a\\\"b\\\\c\""))
        assertTrue(j.contains("\"sending\":true"))
        assertTrue(j.contains("\"send_error\":\"bluetooth_off\""))
    }

    private fun may(wanted: Boolean = true, present: Boolean = true, enabled: Boolean = false, sdk: Int = 30,
                    connect: Boolean = true, now: Long = 100_000, last: Long = BleHeartbeat.BT_ENABLE_NEVER) =
        BleHeartbeat.mayEnableBluetooth(wanted, present, enabled, sdk, connect, now, last)

    @Test fun enableAllowedWhenWantedAndOff() {
        assertTrue(may())
        for (sdk in listOf(24, 28, 30, 31, 32)) assertTrue(may(sdk = sdk))
    }

    @Test fun enableNotAllowedWhenNotNeeded() {
        assertFalse(may(wanted = false))
        assertFalse(may(present = false))
        assertFalse(may(enabled = true))
    }

    @Test fun enableNotAllowedFromApi33() {
        assertFalse(may(sdk = 33)); assertFalse(may(sdk = 36))
    }

    @Test fun enableNeedsConnectPermissionOnApi31And32Only() {
        assertFalse(may(sdk = 31, connect = false)); assertFalse(may(sdk = 32, connect = false))
        assertTrue(may(sdk = 30, connect = false)); assertTrue(may(sdk = 28, connect = false))
    }

    @Test fun enableRateLimitedTo60Seconds() {
        assertFalse(may(now = 130_000, last = 100_000))
        assertFalse(may(now = 159_999, last = 100_000))
        assertTrue(may(now = 160_000, last = 100_000))
        assertTrue(may(now = 0, last = BleHeartbeat.BT_ENABLE_NEVER))
        assertFalse(may(now = 10, last = 0))
    }

    @Test fun stateJsonHasEnableFields() {
        val s = BleState()
        assertTrue(s.toJson().contains("\"bt_enable_attempts\":0,\"bt_enable_result\":\"\""))
        s.btEnableAttempts = 2; s.btEnableResult = "requested"
        val j = s.toJson()
        assertTrue(j.contains("\"bt_enable_attempts\":2,\"bt_enable_result\":\"requested\""))
        assertTrue(j.contains("\"last_error_ms\":0,"))
    }
}
