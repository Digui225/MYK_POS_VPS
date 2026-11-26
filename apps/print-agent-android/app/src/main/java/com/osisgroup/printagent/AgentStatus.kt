package com.osisgroup.printagent

/** Dernier état connu de l'agent, affiché par l'écran de réglage. */
object AgentStatus {
    @Volatile var line: String = "Arrêté"
    @Volatile var lastPrinted: String = "-"
    @Volatile var printedCount: Int = 0
}
