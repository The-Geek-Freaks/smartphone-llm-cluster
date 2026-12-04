package com.herd.phoneagent

import org.junit.Assert.*
import org.junit.Test

class P2pLinkTest {
    @Test fun validNames() {
        for (n in listOf("DIRECT-ab", "DIRECT-A1", "DIRECT-ab-x_Y", "DIRECT-ab" + "c".repeat(22), "DIRECT-9z-"))
            assertTrue(n, P2pLink.isValidName(n))
    }

    @Test fun invalidNames() {
        val bad = listOf(null, "", "DIRECT-", "DIRECT-a", "direct-ab", "DIRECT_ab", "DIRECT-a-", "DIRECT-_b", "DIRECT-ab" + "c".repeat(23),
            "DIRECT-ab c", "DIRECT-ab\n", "DIRECT-äb", "xDIRECT-ab", "DIRECT-ab.", "DIRECT-ab\"")
        for (n in bad) assertFalse(n.toString(), P2pLink.isValidName(n))
    }

    @Test fun passphraseLengthBoundaries() {
        assertFalse(P2pLink.isValidPass(null))
        assertFalse(P2pLink.isValidPass("1234567"))
        assertTrue(P2pLink.isValidPass("12345678"))
        assertTrue(P2pLink.isValidPass("a".repeat(63)))
        assertFalse(P2pLink.isValidPass("a".repeat(64)))
    }

    @Test fun passphrasePrintableAsciiOnly() {
        assertTrue(P2pLink.isValidPass("pass word!\"#~"))   // space and ~ are printable
        assertTrue(P2pLink.isValidPass(" ".repeat(8)))
        assertFalse(P2pLink.isValidPass("passw\u007Frd1"))  // DEL
        assertFalse(P2pLink.isValidPass("passw\trd1"))      // tab
        assertFalse(P2pLink.isValidPass("pässword1"))       // non-ASCII
        assertFalse(P2pLink.isValidPass("password1\n"))
    }

    @Test fun bandValues() {
        assertEquals("2", P2pLink.normalizeBand(null))
        assertEquals("2", P2pLink.normalizeBand("2"))
        assertEquals("5", P2pLink.normalizeBand("5"))
        assertEquals("auto", P2pLink.normalizeBand("auto"))
        for (b in listOf("", "6", "AUTO", "2.4", "5ghz", " 2")) assertNull(b, P2pLink.normalizeBand(b))
    }

    @Test fun validateOrderAndResult() {
        assertEquals("", P2pLink.validate("DIRECT-hd", "secret-pass-1", null))
        assertEquals("", P2pLink.validate("DIRECT-hd", "secret-pass-1", "auto"))
        assertEquals("name_invalid", P2pLink.validate("hd", "secret-pass-1", "2"))
        assertEquals("pass_invalid", P2pLink.validate("DIRECT-hd", "short", "2"))
        assertEquals("band_invalid", P2pLink.validate("DIRECT-hd", "secret-pass-1", "7"))
        assertEquals("name_invalid", P2pLink.validate(null, null, "7"))   // first error wins
        assertEquals("pass_invalid", P2pLink.validate("DIRECT-hd", null, "7"))
    }

    @Test fun roleEstablishedRules() {
        assertFalse(P2pLink.roleEstablished("owner", false, true, "DIRECT-hd", "DIRECT-hd"))
        assertTrue(P2pLink.roleEstablished("owner", true, true, "DIRECT-hd", "DIRECT-hd"))
        assertFalse(P2pLink.roleEstablished("owner", true, false, "DIRECT-hd", "DIRECT-hd"))
        assertTrue(P2pLink.roleEstablished("client", true, false, "DIRECT-hd", "DIRECT-hd"))
        assertFalse(P2pLink.roleEstablished("client", true, true, "DIRECT-hd", "DIRECT-hd"))
        assertFalse(P2pLink.roleEstablished("owner", true, true, "DIRECT-other", "DIRECT-hd"))  // other network
        assertTrue(P2pLink.roleEstablished("client", true, false, "", "DIRECT-hd"))             // name not (yet) known
        assertFalse(P2pLink.roleEstablished("none", true, true, "DIRECT-hd", "DIRECT-hd"))
    }

    @Test fun retryEvery30Seconds() {
        assertTrue(P2pLink.mayRetry("owner", false, 1000, P2pLink.NEVER))
        assertFalse(P2pLink.mayRetry("owner", false, 1000 + 29_999, 1000))
        assertTrue(P2pLink.mayRetry("owner", false, 1000 + 30_000, 1000))
        assertTrue(P2pLink.mayRetry("client", false, 31_000, 1000))
        assertFalse(P2pLink.mayRetry("client", true, 99_000, 1000))   // established: no retry
        assertFalse(P2pLink.mayRetry("none", false, 99_000, 1000))    // role no longer wanted
    }

    @Test fun failureNames() {
        assertEquals("create_group_failed_busy", P2pLink.failure("create_group", 2))
        assertEquals("connect_failed_p2p_unsupported", P2pLink.failure("connect", 1))
        assertEquals("connect_failed_error", P2pLink.failure("connect", 0))
        assertEquals("remove_group_failed_no_service_requests", P2pLink.failure("remove_group", 3))
        assertEquals("connect_failed_code_9", P2pLink.failure("connect", 9))
    }

    @Test fun jsonDefaults() {
        assertEquals(
            "{\"schema\":1,\"time_ms\":0,\"service_running\":false,\"wanted\":\"none\",\"group_formed\":false,\"is_owner\":false," +
                "\"network_name\":\"\",\"interface\":\"\",\"own_address\":\"\",\"owner_address\":\"\",\"frequency_mhz\":0,\"clients\":0," +
                "\"attempts\":0,\"last_error\":\"\",\"last_error_ms\":0,\"sdk\":0}",
            P2pState().toJson())
    }

    @Test fun jsonFilledAndEscaped() {
        val s = P2pState()
        s.timeMs = 1733300000000; s.serviceRunning = true; s.wanted = "owner"; s.groupFormed = true; s.isOwner = true
        s.networkName = "DIRECT-hd"; s.iface = "p2p-wlan0-0"; s.ownAddress = "192.168.49.1"; s.ownerAddress = "192.168.49.1"
        s.frequencyMhz = 2437; s.clients = 3; s.attempts = 2; s.lastError = "create_group_failed_busy\"\\"; s.lastErrorMs = 1733300000500; s.sdk = 34
        val j = s.toJson()
        assertTrue(j.contains("\"wanted\":\"owner\""))
        assertTrue(j.contains("\"group_formed\":true,\"is_owner\":true"))
        assertTrue(j.contains("\"interface\":\"p2p-wlan0-0\",\"own_address\":\"192.168.49.1\",\"owner_address\":\"192.168.49.1\""))
        assertTrue(j.contains("\"frequency_mhz\":2437,\"clients\":3,\"attempts\":2"))
        assertTrue(j.contains("\"last_error\":\"create_group_failed_busy\\\"\\\\\""))
        assertTrue(j.endsWith("\"sdk\":34}"))
    }

    @Test fun jsonHasNoPassphraseField() {
        val j = P2pState().toJson()
        assertFalse(j.contains("pass"))
        assertFalse(j.contains("secret"))
    }

    @Test fun clearGroupResetsGroupFields() {
        val s = P2pState()
        s.groupFormed = true; s.isOwner = true; s.networkName = "DIRECT-hd"; s.iface = "p2p0"; s.ownAddress = "1.2.3.4"
        s.ownerAddress = "1.2.3.4"; s.frequencyMhz = 5180; s.clients = 2; s.attempts = 4; s.lastError = "x"
        s.clearGroup()
        assertFalse(s.groupFormed); assertFalse(s.isOwner)
        assertEquals("", s.networkName); assertEquals("", s.iface); assertEquals("", s.ownAddress); assertEquals("", s.ownerAddress)
        assertEquals(0, s.frequencyMhz); assertEquals(0, s.clients)
        assertEquals(4, s.attempts); assertEquals("x", s.lastError)   // history kept
    }
}
