package dev.stick.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull

class SettingsListTest {
    @Test fun limitsAndPreferencesAreTheTwoGroups() {
        val g = SettingsList.parse("""{"ok":true,"settings":[
            {"key":"cap","what":"daily spend cap","kind":"limit","value":"no cap","takes":"dollars"},
            {"key":"quiet_hours","what":"quiet hours","kind":"preference","value":"23:00 to 07:00"},
            {"key":"allowlist","what":"who can talk to it","kind":"limit","value":"424242"}]}""")
        assertNotNull(g)
        assertEquals(listOf("daily spend cap", "who can talk to it"), g.limits.map { it.what })
        assertEquals(listOf("quiet hours"), g.preferences.map { it.what })
    }

    @Test fun aRowWithNoKindIsStillShown() {
        val g = SettingsList.group(listOf(SettingRow(key = "new", what = "something new")))
        assertEquals(1, g.preferences.size)
    }

    @Test fun extraFieldsFromANewerServerDoNotBreakIt() {
        val g = SettingsList.parse("""{"ok":true,"settings":[{"key":"voice","what":"voice replies","kind":"preference","value":"on","added_later":3}]}""")
        assertEquals("on", g?.preferences?.single()?.value)
    }
}
