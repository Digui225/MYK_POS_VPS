package com.osisgroup.printagent

import android.app.Activity
import android.graphics.Typeface
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast

/**
 * Réglage de l'agent : adresse de la caisse, jeton du terminal (créé depuis la caisse),
 * marche/arrêt et ticket de test local (sans passer par la caisse).
 */
class MainActivity : Activity() {
    private lateinit var settings: AgentSettings
    private lateinit var status: TextView
    private val handler = Handler(Looper.getMainLooper())
    private val refresh = object : Runnable {
        override fun run() {
            status.text = "État : ${AgentStatus.line}\n" +
                "Bons imprimés : ${AgentStatus.printedCount} (dernier : ${AgentStatus.lastPrinted})"
            handler.postDelayed(this, 1_000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = AgentSettings(this)
        val pad = (16 * resources.displayMetrics.density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        fun label(text: String) = TextView(this).apply {
            this.text = text
            textSize = 14f
            setPadding(0, pad, 0, pad / 4)
        }

        root.addView(TextView(this).apply {
            text = "Imprimante des bons cuisine"
            textSize = 22f
            setTypeface(typeface, Typeface.BOLD)
        })
        root.addView(TextView(this).apply {
            text = "Les bons envoyés depuis la caisse ouverte dans Chrome sur ce terminal sortent ici. " +
                "S'ils ne peuvent pas sortir, le comptoir les imprime."
            textSize = 14f
        })

        root.addView(label("Adresse de la caisse"))
        val url = EditText(this).apply {
            setText(settings.apiUrl)
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            isSingleLine = true
        }
        root.addView(url, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        root.addView(label("Jeton du terminal (pt_…)"))
        val token = EditText(this).apply {
            hint = if (settings.token.isEmpty()) "pt_…" else "Jeton enregistré (laisser vide pour le garder)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSingleLine = true
        }
        root.addView(token, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        status = TextView(this).apply {
            textSize = 15f
            setPadding(0, pad, 0, pad)
        }
        root.addView(status)

        root.addView(Button(this).apply {
            text = "Enregistrer et démarrer"
            setOnClickListener {
                settings.apiUrl = url.text.toString()
                if (token.text.isNotBlank()) settings.token = token.text.toString()
                token.text.clear()
                if (!settings.isConfigured) {
                    toast("Adresse (http…) et jeton (pt_…) requis")
                    return@setOnClickListener
                }
                settings.enabled = true
                AgentService.stop(this@MainActivity)
                AgentService.start(this@MainActivity)
                toast("Agent démarré")
            }
        })
        root.addView(Button(this).apply {
            text = "Ticket de test"
            setOnClickListener { printTest() }
        })
        root.addView(Button(this).apply {
            text = "Arrêter l'agent"
            setOnClickListener {
                settings.enabled = false
                AgentService.stop(this@MainActivity)
                toast("Agent arrêté : les bons sortiront au comptoir")
            }
        })

        setContentView(ScrollView(this).apply { addView(root) })
        if (settings.enabled && settings.isConfigured) AgentService.start(this)
    }

    override fun onResume() {
        super.onResume()
        handler.post(refresh)
    }

    override fun onPause() {
        handler.removeCallbacks(refresh)
        super.onPause()
    }

    private fun printTest() {
        Thread {
            val message = try {
                val printer = PrinterDriver.get(this)
                val state = printer.state()
                if (!state.online) {
                    state.detail
                } else {
                    printer.print(TEST_TICKET)
                    "Ticket de test imprimé"
                }
            } catch (e: Throwable) {
                "Échec : ${e.message}"
            }
            android.util.Log.i("MainActivity", "Ticket de test : $message")
            runOnUiThread { toast(message) }
        }.start()
    }

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    companion object {
        private const val ESC = "\u001b"
        private const val GS = "\u001d"
        private const val BIG = "\u001b!8" // gras, double hauteur et double largeur
        private const val REVERSE = "\u001dB\u0001" // blanc sur noir
        val TEST_TICKET = "$REVERSE$BIG CUISINE \n$ESC@" +
            "${BIG}T5\n$ESC@" +
            "Serveur : Test   Couverts : 2\n" +
            "--------------------------------\n" +
            "$ESC!\u0018 1 Foufou bœuf      3 500\n$ESC@" +
            "$ESC!\u0008Gras normal\n$ESC@" +
            "Accents : é è à ç ô\n" +
            "12345678901234567890123456789012\n" +
            "--------------------------------\n" +
            "TICKET DE TEST - AGENT Z100C\n"
    }
}
