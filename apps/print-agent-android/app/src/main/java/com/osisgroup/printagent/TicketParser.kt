package com.osisgroup.printagent

import java.text.Normalizer

/** Mise en forme d'un morceau de texte, déduite des codes ESC/POS mis par l'API. */
data class Style(
    val bold: Boolean = false,
    val tall: Boolean = false,
    val wide: Boolean = false,
    val reverse: Boolean = false,
    val center: Boolean = false,
)

/** Morceau de texte d'une même mise en forme ; `text` peut contenir des sauts de ligne. */
data class Segment(val text: String, val style: Style)

/**
 * Traduit le texte d'un travail (déjà mis en page par l'API pour une imprimante ESC/POS) en
 * morceaux de texte stylés pour l'imprimante intégrée, qui ne comprend pas l'ESC/POS.
 *
 * Codes reconnus : ESC ! n (gras, double hauteur, double largeur), ESC E n (gras),
 * GS ! n (taille), GS B n (blanc sur noir), ESC a n (alignement), ESC @ (remise à zéro).
 * Les autres (table de caractères, tiroir, coupe, QR code) sont ignorés.
 */
object TicketParser {
    private const val ESC = '\u001b'
    private const val GS = '\u001d'
    private const val FS = '\u001c'

    fun parse(content: String, foldAccents: Boolean = true): List<Segment> {
        val out = mutableListOf<Segment>()
        val text = StringBuilder()
        var style = Style()

        fun flush() {
            if (text.isNotEmpty()) {
                out += Segment(if (foldAccents) asciiFold(text.toString()) else text.toString(), style)
                text.clear()
            }
        }

        fun change(next: Style) {
            if (next != style) {
                flush()
                style = next
            }
        }

        var i = 0
        val n = content.length
        fun arg(k: Int): Int = if (i + k < n) content[i + k].code and 0xff else 0

        while (i < n) {
            val c = content[i]
            when {
                c == ESC && i + 1 < n -> {
                    when (content[i + 1]) {
                        '!' -> {
                            val m = arg(2)
                            change(style.copy(bold = m and 0x08 != 0, tall = m and 0x10 != 0, wide = m and 0x20 != 0))
                            i += 3
                        }
                        'E' -> { change(style.copy(bold = arg(2) and 1 != 0)); i += 3 }
                        'a' -> { change(style.copy(center = arg(2) == 1 || arg(2) == '1'.code)); i += 3 }
                        '@' -> { change(Style()); i += 2 }
                        't', 'M', 'd', 'J', '-', 'G', 'V' -> i += 3
                        'p' -> i += 5 // impulsion du tiroir : pas de tiroir sur ce terminal
                        else -> i += 2
                    }
                }
                c == GS && i + 1 < n -> {
                    when (content[i + 1]) {
                        'B' -> { change(style.copy(reverse = arg(2) == 1)); i += 3 }
                        '!' -> {
                            val m = arg(2)
                            change(style.copy(wide = m and 0xf0 != 0, tall = m and 0x0f != 0))
                            i += 3
                        }
                        'V' -> i += if (arg(2) == 'A'.code || arg(2) == 'B'.code || arg(2) >= 65) 4 else 3
                        '(' -> i += 5 + arg(3) + (arg(4) shl 8) // GS ( k pL pH … (QR code)
                        else -> i += 3
                    }
                }
                c == FS && i + 1 < n -> i += 2 // FS . : annulation du mode chinois
                c == '\r' || (c.code < 0x20 && c != '\n') -> i += 1
                else -> { text.append(c); i += 1 }
            }
        }
        flush()
        return out
    }

    /** Lettres sans accents et ponctuation simple : la police du terminal est chinoise (GBK). */
    fun asciiFold(s: String): String {
        val replaced = s
            .replace("œ", "oe").replace("Œ", "OE").replace("æ", "ae").replace("Æ", "AE")
            .replace("’", "'").replace("‘", "'").replace("“", "\"").replace("”", "\"")
            .replace("«", "\"").replace("»", "\"").replace("–", "-").replace("—", "-")
            .replace("·", ".").replace("°", "o").replace("€", "EUR").replace(" ", " ")
        val nfd = Normalizer.normalize(replaced, Normalizer.Form.NFD)
        val sb = StringBuilder(nfd.length)
        for (ch in nfd) {
            if (Character.getType(ch) == Character.NON_SPACING_MARK.toInt()) continue
            sb.append(if (ch.code < 0x80) ch else '?')
        }
        return sb.toString()
    }
}
