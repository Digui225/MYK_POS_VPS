package com.osisgroup.printagent

import org.junit.Assert.assertEquals
import org.junit.Test

class TicketParserTest {
    @Test
    fun `kitchen ticket codes become styles`() {
        // Bandeau CUISINE (blanc sur noir, grand), plat en double hauteur, retour au normal
        val content = "\u001dB\u0001\u001b!8 CUISINE \n\u001b@\u001c." +
            "\u001b!\u0018 1 Foufou bœuf\n\u001b@\u001c." +
            "Total 3 500 F\n"

        val segments = TicketParser.parse(content)

        assertEquals(
            listOf(
                Segment(" CUISINE \n", Style(bold = true, tall = true, wide = true, reverse = true)),
                Segment(" 1 Foufou boeuf\n", Style(bold = true, tall = true)),
                Segment("Total 3 500 F\n", Style()),
            ),
            segments,
        )
    }

    @Test
    fun `drawer, cut and code page are ignored`() {
        val content = "\u001b@\u001bt\u0010\u001bp\u0000\u0019úMerci\n\u001dVB\u0000"
        assertEquals(listOf(Segment("Merci\n", Style())), TicketParser.parse(content))
    }

    @Test
    fun `accents are folded to ascii`() {
        assertEquals("Deja envoye (12:40) : \"cafe\" - oeuf", TicketParser.asciiFold("Déjà envoyé (12:40) : «café» – œuf"))
    }
}
