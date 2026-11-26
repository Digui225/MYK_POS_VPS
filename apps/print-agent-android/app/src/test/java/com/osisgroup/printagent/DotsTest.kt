package com.osisgroup.printagent

import org.junit.Assert.assertArrayEquals
import org.junit.Test

class DotsTest {
    @Test
    fun `dots follow the vendor format`() {
        // 10 x 2 : 1re ligne, points 0 et 9 noirs ; 2e ligne, point 7 noir
        val black = setOf(0 to 0, 9 to 0, 7 to 1)
        val dots = TicketRenderer.packDots(10, 2) { x, y -> (x to y) in black }
        val expected = byteArrayOf(
            0, 10, 0, 2, 0, // largeur, hauteur, octet à 0
            0x80.toByte(), 0x40, // ligne 1 : bit 0, puis bit 9 (2e octet, 2e bit)
            0x01, 0x00, // ligne 2 : bit 7
        )
        assertArrayEquals(expected, dots)
    }
}
