package com.osisgroup.printagent

import android.content.Context

/** Réglages de l'agent, gardés sur le terminal (le jeton ne quitte pas l'appareil). */
class AgentSettings(context: Context) {
    private val prefs = context.getSharedPreferences("agent", Context.MODE_PRIVATE)

    var apiUrl: String
        get() = prefs.getString("api_url", DEFAULT_API_URL) ?: DEFAULT_API_URL
        set(value) = prefs.edit().putString("api_url", value.trim().trimEnd('/')).apply()

    var token: String
        get() = prefs.getString("token", "") ?: ""
        set(value) = prefs.edit().putString("token", value.trim()).apply()

    var enabled: Boolean
        get() = prefs.getBoolean("enabled", false)
        set(value) = prefs.edit().putBoolean("enabled", value).apply()

    val isConfigured: Boolean get() = apiUrl.startsWith("http") && token.startsWith("pt_")

    companion object {
        const val DEFAULT_API_URL = "https://caisse.osispos.com"
    }
}
