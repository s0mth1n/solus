package dev.stick.core

import kotlinx.serialization.Serializable

/**
 * The settings screen's two groups (milestone 5.7), from GET /v1/settings:
 * limits first (what it may spend, run or let in), then preferences (how he
 * likes it to behave). VISION rule 49: those are the only two reasons a
 * setting exists. A row whose kind is missing or unknown is shown under
 * preferences rather than dropped, so nothing he can change goes missing.
 */
@Serializable
data class SettingRow(
    val key: String,
    val what: String = "",
    val kind: String? = null,
    val value: String = "",
    val takes: String = "",
)

@Serializable
data class SettingsReply(val ok: Boolean = false, val settings: List<SettingRow> = emptyList())

object SettingsList {
    data class Groups(val limits: List<SettingRow>, val preferences: List<SettingRow>)

    fun group(rows: List<SettingRow>): Groups {
        val (limits, rest) = rows.partition { it.kind == "limit" }
        return Groups(limits.sortedBy { it.what }, rest.sortedBy { it.what })
    }

    fun parse(json: String): Groups? =
        TolerantJson.decode(SettingsReply.serializer(), json)?.let { group(it.settings) }
}
