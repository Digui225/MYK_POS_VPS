package com.osisgroup.printagent

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Travail confié par la caisse. */
data class Job(val id: String, val type: String, val content: String)

class AuthRejected : IOException("Jeton du terminal refusé (401) : le recréer depuis la caisse")

/** Appels de l'agent à l'API : `/print-agent/poll` et `/print-agent/jobs/{id}/result`. */
class ApiClient(private val baseUrl: String, private val token: String) {

    fun poll(state: PrinterState): Job? {
        val body = JSONObject().put(
            "printer",
            JSONObject()
                .put("online", state.online)
                .put("paper", state.paper)
                .put("model", "Ciontek Z100C - ${state.detail}".take(64))
                .put("width", 32),
        )
        val json = post("/api/v1/print-agent/poll", body) ?: return null
        val job = json.optJSONObject("job") ?: return null
        return Job(job.getString("id"), job.optString("type"), job.optString("content"))
    }

    fun result(jobId: String, printed: Boolean, error: String?) {
        val body = JSONObject().put("printed", printed)
        if (error != null) body.put("error", error.take(500))
        post("/api/v1/print-agent/jobs/$jobId/result", body)
    }

    private fun post(path: String, body: JSONObject): JSONObject? {
        val conn = URL(baseUrl + path).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 8_000
            conn.readTimeout = 10_000
            conn.doOutput = true
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("X-Device-Id", "agent-z100c")
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val code = conn.responseCode
            if (code == 401) throw AuthRejected()
            if (code == 204) return null
            if (code == 409) return null // résultat déjà pris en compte ou travail relayé au comptoir
            if (code !in 200..299) throw IOException("HTTP $code sur $path")
            val text = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            return if (text.isBlank()) null else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }
}
