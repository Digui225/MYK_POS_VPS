package com.osisgroup.printagent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Agent d'impression : interroge la caisse toutes les 2 s, imprime le travail reçu sur
 * l'imprimante intégrée et rend le résultat. Tourne en service de premier plan (notification
 * fixe) et garde le processeur et le Wi-Fi éveillés, écran éteint compris.
 */
class AgentService : Service() {
    @Volatile private var running = false
    private var worker: Thread? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(NOTIFICATION_ID, notification("Démarrage…"))
        if (!running) {
            running = true
            acquireLocks()
            worker = Thread({ loop() }, "print-agent").also { it.start() }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        worker?.interrupt()
        wakeLock?.let { if (it.isHeld) it.release() }
        wifiLock?.let { if (it.isHeld) it.release() }
        AgentStatus.line = "Arrêté"
        super.onDestroy()
    }

    private fun loop() {
        val settings = AgentSettings(this)
        val printer = try {
            PrinterDriver.get(this)
        } catch (e: Throwable) {
            report("Bibliothèque de l'imprimante absente : ${e.message}")
            return
        }
        var backoffMs = POLL_MS
        while (running) {
            if (!settings.isConfigured) {
                report("À configurer : adresse de la caisse et jeton du terminal")
                sleep(5_000)
                continue
            }
            val api = ApiClient(settings.apiUrl, settings.token)
            try {
                val state = printer.state()
                val job = api.poll(state)
                backoffMs = POLL_MS
                if (job == null) {
                    report(if (state.online) "En ligne, en attente de bons" else "En ligne - ${state.detail}")
                    sleep(POLL_MS)
                    continue
                }
                report("Impression ${job.type}…")
                try {
                    printer.print(job.content)
                    api.result(job.id, printed = true, error = null)
                    AgentStatus.printedCount += 1
                    AgentStatus.lastPrinted = "${job.type} à ${hour()}"
                } catch (e: PrintFailed) {
                    // La caisse le confie au comptoir
                    api.result(job.id, printed = false, error = e.message)
                    report("Échec : ${e.message} (relayé au comptoir)")
                }
                // Travail suivant tout de suite
            } catch (e: AuthRejected) {
                report(e.message ?: "Jeton refusé")
                sleep(30_000)
            } catch (e: Exception) {
                Log.w(TAG, "Caisse injoignable", e)
                report("Caisse injoignable, nouvel essai… (${e.javaClass.simpleName})")
                sleep(backoffMs)
                backoffMs = (backoffMs * 2).coerceAtMost(MAX_BACKOFF_MS)
            }
        }
    }

    private fun report(line: String) {
        if (AgentStatus.line == line) return
        AgentStatus.line = line
        getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, notification(line))
    }

    private fun notification(text: String): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "Agent d'impression", NotificationManager.IMPORTANCE_LOW),
            )
        }
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        @Suppress("DEPRECATION")
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL) else Notification.Builder(this)
        return builder
            .setContentTitle("Imprimante des bons cuisine")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_menu_upload)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    private fun acquireLocks() {
        val power = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "osispos:print-agent").apply {
            setReferenceCounted(false)
            acquire()
        }
        val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        @Suppress("DEPRECATION")
        wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "osispos:print-agent").apply {
            setReferenceCounted(false)
            acquire()
        }
    }

    private fun sleep(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
        }
    }

    private fun hour(): String = SimpleDateFormat("HH:mm:ss", Locale.FRANCE).format(Date())

    companion object {
        private const val TAG = "AgentService"
        private const val CHANNEL = "agent"
        private const val NOTIFICATION_ID = 1
        private const val POLL_MS = 2_000L
        private const val MAX_BACKOFF_MS = 30_000L

        fun start(context: Context) {
            val intent = Intent(context, AgentService::class.java)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent) else context.startService(intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, AgentService::class.java))
        }
    }
}
