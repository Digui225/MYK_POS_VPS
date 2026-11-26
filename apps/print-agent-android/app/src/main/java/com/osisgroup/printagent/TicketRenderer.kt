package com.osisgroup.printagent

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface

/**
 * Dessine le ticket comme le ferait l'imprimante ESC/POS du comptoir, pour que le bon sorte
 * à l'identique sur l'imprimante du terminal (qui, en mode texte, ne sait ni mélanger les
 * tailles sur une ligne ni imprimer en blanc sur noir).
 *
 * Grille de l'imprimante 58 mm : 384 points, 32 colonnes de 12 points, caractères de 24 points
 * de haut ; double largeur et double hauteur doublent la case ; blanc sur noir remplit la case.
 */
object TicketRenderer {
    const val WIDTH_DOTS = 384
    private const val CELL_W = 12
    private const val CELL_H = 24
    private const val LINE_GAP = 6 // interligne par défaut d'une imprimante ESC/POS (30 points)

    private class Run(val text: String, val style: Style)

    fun render(segments: List<Segment>): Bitmap {
        val lines = splitLines(segments)
        val heights = lines.map { line -> lineHeight(line) }
        val total = heights.sum().coerceAtLeast(1)

        val bitmap = Bitmap.createBitmap(WIDTH_DOTS, total, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        canvas.drawColor(Color.WHITE)

        val regular = paint(Typeface.create(Typeface.MONOSPACE, Typeface.NORMAL))
        val bold = paint(Typeface.create(Typeface.MONOSPACE, Typeface.BOLD))
        val black = Paint().apply { color = Color.BLACK }

        var top = 0
        for ((index, line) in lines.withIndex()) {
            val height = heights[index]
            val cellBottom = top + height - LINE_GAP
            val columns = line.sumOf { run -> run.text.length * (if (run.style.wide) 2 else 1) }
            var x = if (line.any { it.style.center }) ((WIDTH_DOTS - columns * CELL_W) / 2).coerceAtLeast(0) else 0
            for (run in line) {
                val sx = if (run.style.wide) 2f else 1f
                val sy = if (run.style.tall) 2f else 1f
                val runWidth = (run.text.length * CELL_W * sx).toInt()
                val runTop = cellBottom - (CELL_H * sy).toInt()
                val p = if (run.style.bold) bold else regular
                if (run.style.reverse) {
                    canvas.drawRect(x.toFloat(), runTop.toFloat(), (x + runWidth).toFloat(), cellBottom.toFloat(), black)
                    p.color = Color.WHITE
                } else {
                    p.color = Color.BLACK
                }
                // Chaque caractère dans sa case : les colonnes restent alignées comme sur le comptoir
                for ((i, ch) in run.text.withIndex()) {
                    canvas.save()
                    canvas.translate(x + i * CELL_W * sx, cellBottom.toFloat())
                    canvas.scale(sx, sy)
                    canvas.drawText(ch.toString(), CELL_W / 2f, -DESCENT, p)
                    canvas.restore()
                }
                x += runWidth
            }
            top += height
        }
        return bitmap
    }

    private fun paint(typeface: Typeface) = Paint().apply {
        this.typeface = typeface
        textSize = TEXT_SIZE
        textAlign = Paint.Align.CENTER
        isAntiAlias = false // l'imprimante ne fait que du noir ou du blanc
        // Police resserrée pour tenir dans une case de 12 points, comme la police A des imprimantes
        textScaleX = CELL_W / (TEXT_SIZE * 0.6f)
    }

    private fun lineHeight(line: List<Run>): Int {
        val tall = line.any { it.style.tall }
        return (if (tall) CELL_H * 2 else CELL_H) + LINE_GAP
    }

    /** Coupe les morceaux stylés en lignes ; une ligne vide garde la hauteur d'une ligne. */
    private fun splitLines(segments: List<Segment>): List<List<Run>> {
        val lines = mutableListOf<MutableList<Run>>(mutableListOf())
        for (segment in segments) {
            val parts = segment.text.split('\n')
            for ((i, part) in parts.withIndex()) {
                if (i > 0) lines += mutableListOf<Run>()
                if (part.isNotEmpty()) lines.last() += Run(part, segment.style)
            }
        }
        if (lines.last().isEmpty()) lines.removeAt(lines.lastIndex)
        return lines
    }

    /**
     * Points de l'imprimante, au format attendu par `Lib_PrnLogo` (comme `Print.Lib_PrnBmp` du
     * fabricant) : largeur et hauteur sur 2 octets chacune, un octet à 0, puis les lignes de
     * points, 1 bit par point, poids fort à gauche, 1 = noir.
     */
    fun toPrinterDots(bitmap: Bitmap, fromRow: Int, rows: Int): ByteArray {
        val w = bitmap.width
        val pixels = IntArray(w * rows)
        bitmap.getPixels(pixels, 0, w, 0, fromRow, w, rows)
        return packDots(w, rows) { x, y -> isDark(pixels[y * w + x]) }
    }

    fun packDots(width: Int, height: Int, isBlack: (Int, Int) -> Boolean): ByteArray {
        val rowBytes = (width + 7) / 8
        val out = ByteArray(5 + rowBytes * height)
        out[0] = (width / 256).toByte()
        out[1] = (width % 256).toByte()
        out[2] = (height / 256).toByte()
        out[3] = (height % 256).toByte()
        for (y in 0 until height) {
            for (x in 0 until width) {
                if (isBlack(x, y)) {
                    val index = 5 + y * rowBytes + x / 8
                    out[index] = (out[index].toInt() or (0x80 shr (x % 8))).toByte()
                }
            }
        }
        return out
    }

    private fun isDark(argb: Int): Boolean {
        val r = (argb shr 16) and 0xff
        val g = (argb shr 8) and 0xff
        val b = argb and 0xff
        return r * 299 + g * 587 + b * 114 < 128_000
    }

    private const val TEXT_SIZE = 22f
    private const val DESCENT = 4f
}
