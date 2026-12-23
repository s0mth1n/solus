package dev.stick.core

import dev.stick.core.DozeExemption.State
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * B19: the app once said it was exempt from battery optimisation while it was
 * not on the device-idle whitelist. Only the OS saying yes reads as exempt.
 */
class DozeExemptionTest {

    @Test
    fun only_the_os_saying_yes_is_exempt() {
        assertEquals(State.EXEMPT, DozeExemption.of(true))
        assertEquals(State.NOT_EXEMPT, DozeExemption.of(false))
        assertEquals(State.UNKNOWN, DozeExemption.of(null))
    }

    @Test
    fun unknown_is_never_reported_as_exempt() {
        // the B19 false positive: a read that failed must not become true
        assertNull(DozeExemption.reportValue(State.UNKNOWN))
        assertNotEquals("Exempt", DozeExemption.label(State.UNKNOWN))
        assertTrue(DozeExemption.offerRequest(State.UNKNOWN))
    }

    @Test
    fun the_report_is_true_only_for_exempt() {
        assertEquals(true, DozeExemption.reportValue(State.EXEMPT))
        assertEquals(false, DozeExemption.reportValue(State.NOT_EXEMPT))
        for (s in State.entries) {
            if (s != State.EXEMPT) assertNotEquals(true, DozeExemption.reportValue(s), "$s")
        }
    }

    @Test
    fun unknown_and_not_exempt_read_differently() {
        // "could not ask" and "the OS said no" need different fixes
        assertNotEquals(DozeExemption.label(State.NOT_EXEMPT), DozeExemption.label(State.UNKNOWN))
        assertNotEquals(DozeExemption.reportValue(State.NOT_EXEMPT), DozeExemption.reportValue(State.UNKNOWN))
    }

    @Test
    fun the_grant_button_shows_until_exempt() {
        assertFalse(DozeExemption.offerRequest(State.EXEMPT))
        assertTrue(DozeExemption.offerRequest(State.NOT_EXEMPT))
    }

    @Test
    fun every_state_has_words() {
        for (s in State.entries) {
            assertTrue(DozeExemption.label(s).isNotBlank(), "$s label")
            assertTrue(DozeExemption.detail(s).isNotBlank(), "$s detail")
        }
    }
}
