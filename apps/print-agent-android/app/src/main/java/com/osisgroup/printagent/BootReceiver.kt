package com.osisgroup.printagent

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Relance l'agent à l'allumage du terminal (et après une mise à jour de l'appli). */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (AgentSettings(context).enabled) AgentService.start(context)
    }
}
