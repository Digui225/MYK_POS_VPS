package com.osisgroup.printagent

import android.content.Context
import android.util.Log
import vpos.apipackage.Print
import vpos.apipackage.Sys
import java.io.File

/** État de l'imprimante, rapporté à l'API à chaque interrogation. */
data class PrinterState(val online: Boolean, val paper: String, val detail: String)

class PrintFailed(message: String) : Exception(message)

/**
 * Imprimante thermique intégrée du Ciontek Z100C (58 mm, 384 points), pilotée par le SDK
 * du fabricant. Une seule impression à la fois.
 */
class PrinterDriver private constructor(private val debugDir: File?) {

    init {
        powerOn()
    }

    /** Allume le module de l'imprimante (éteint après un redémarrage du terminal). */
    private fun powerOn() {
        val ret = Sys.Lib_Setpower(1)
        Log.i(TAG, "Lib_Setpower(1) = $ret")
    }

    @Synchronized
    fun state(): PrinterState {
        // Comme la démo du fabricant : initialiser avant de demander l'état
        val init = prnInit()
        val ret = if (init != 0) init else checkStatus()
        if (ret == NO_RESPONSE) powerOn() // l'imprimante ne répond pas : on la rallume pour le prochain essai
        Log.i(TAG, "état = $ret")
        return when (ret) {
            0 -> PrinterState(online = true, paper = "ok", detail = "Prête")
            NO_PAPER -> PrinterState(online = false, paper = "empty", detail = "Plus de papier")
            TOO_HOT -> PrinterState(online = false, paper = "ok", detail = "Imprimante trop chaude")
            LOW_VOLTAGE -> PrinterState(online = false, paper = "ok", detail = "Batterie trop faible")
            else -> PrinterState(online = false, paper = "unknown", detail = "Imprimante en erreur ($ret)")
        }
    }

    /** Comme le SDK du fabricant : charge et tension de la batterie, puis état de l'imprimante. */
    private fun checkStatus(): Int {
        val millivolts = readSys("/sys/class/power_supply/battery/batt_vol")?.toIntOrNull() ?: 4000
        val charging = readSys("/sys/class/power_supply/battery/status") == "Charging"
        Print.Lib_PrnIsCharge(if (charging) 1 else 0)
        val ret = Print.Lib_PrnSetVoltage(millivolts * 2 / 100)
        Log.i(TAG, "Lib_PrnSetVoltage(${millivolts * 2 / 100}) = $ret")
        if (ret != 0) return ret
        val status = Print.Lib_PrnCheckStatus()
        Log.i(TAG, "Lib_PrnCheckStatus = $status")
        return status
    }

    /** Comme PosApiHelper.PrintInit() du fabricant : tampon vidé, gris 2, police 24 x 24. */
    private fun prnInit(): Int {
        val ret = Print.Lib_PrnInit()
        Log.i(TAG, "Lib_PrnInit = $ret")
        if (ret != 0) return ret
        Print.Lib_PrnSetGray(GRAY)
        return Print.Lib_PrnSetFont(FONT_SIZE, FONT_SIZE, 0)
    }

    private fun readSys(path: String): String? = try {
        File(path).readText().trim()
    } catch (_: Exception) {
        null
    }

    /**
     * Imprime le texte d'un travail. Le ticket est dessiné en image (voir [TicketRenderer]) pour
     * sortir comme sur l'imprimante du comptoir. Lève [PrintFailed] si l'imprimante refuse.
     */
    @Synchronized
    fun print(content: String) {
        // Fin du ticket : quelques lignes blanches pour passer la barre de découpe (pas de massicot)
        val segments = TicketParser.parse(content, foldAccents = false) + Segment("\n\n\n\n", Style())
        val bitmap = TicketRenderer.render(segments)
        debugDir?.let { dir ->
            // Build de debug : copie du dernier ticket (adb shell run-as … cat cache/last-ticket.png)
            File(dir, "last-ticket.png").outputStream().use { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
        }
        check(prnInit(), "initialisation")
        check(checkStatus(), "état")
        var row = 0
        while (row < bitmap.height) {
            val rows = minOf(STRIP_ROWS, bitmap.height - row)
            if (row > 0) check(prnInit(), "initialisation")
            check(Print.Lib_PrnLogo(TicketRenderer.toPrinterDots(bitmap, row, rows)), "image")
            check(Print.Lib_PrnStart(), "impression")
            row += rows
        }
        bitmap.recycle()
    }

    private fun check(ret: Int, step: String) {
        Log.i(TAG, "$step = $ret")
        if (ret != 0) {
            val reason = when (ret) {
                NO_PAPER -> "Plus de papier"
                TOO_HOT -> "Imprimante trop chaude"
                LOW_VOLTAGE -> "Batterie trop faible"
                else -> "Erreur $ret ($step)"
            }
            Log.w(TAG, "Impression refusée : $reason")
            throw PrintFailed(reason)
        }
    }

    companion object {
        @Volatile private var instance: PrinterDriver? = null

        /** Un seul pilote pour l'appli : le service et le ticket de test ne se chevauchent pas. */
        fun get(context: Context): PrinterDriver =
            instance ?: synchronized(this) {
                instance ?: PrinterDriver(if (BuildConfig.DEBUG) context.cacheDir else null).also { instance = it }
            }

        private const val TAG = "PrinterDriver"
        private const val FONT_SIZE: Byte = 24
        private const val GRAY = 2 // valeur par défaut du SDK
        private const val STRIP_ROWS = 400 // hauteur d'une bande d'image envoyée au SDK

        // Codes retour du SDK vpos (appli de démonstration Ciontek)
        const val NO_PAPER = -1
        const val TOO_HOT = -2
        const val LOW_VOLTAGE = -3
        const val NO_RESPONSE = -1002
    }
}
