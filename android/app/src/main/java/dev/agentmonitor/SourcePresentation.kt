package dev.agentmonitor

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

internal fun sourceMark(source: Source): String = when (source) {
    Source.CODEX_CLI, Source.CODEX_DESKTOP -> "CX"
    Source.ANTIGRAVITY -> "AG"
    Source.CLAUDE_CODE -> "CC"
    Source.DSH -> "DSH"
    Source.ZCODE -> "ZC"
    Source.WORKBUDDY -> "WB"
    Source.UNKNOWN -> "?"
}

internal enum class SourceFilter(val label: String, private val sources: Set<Source>) {
    ALL("全部来源", emptySet()),
    CODEX("Codex", setOf(Source.CODEX_CLI, Source.CODEX_DESKTOP)),
    ANTIGRAVITY("Antigravity", setOf(Source.ANTIGRAVITY)),
    CLAUDE_CODE("Claude Code", setOf(Source.CLAUDE_CODE)),
    DSH("DSH", setOf(Source.DSH)),
    ZCODE("ZCode", setOf(Source.ZCODE)),
    WORKBUDDY("WorkBuddy", setOf(Source.WORKBUDDY)),
    OTHER("其他来源", setOf(Source.UNKNOWN));

    fun accepts(source: Source): Boolean = this == ALL || source in sources
}

@Composable
internal fun SourceFilterRow(snapshot: MonitorSnapshot, selected: SourceFilter, onSelect: (SourceFilter) -> Unit) {
    val choices = SourceFilter.entries.filter { filter ->
        filter == SourceFilter.ALL || filter == selected || snapshot.runs.any { filter.accepts(it.source) }
    }
    if (choices.size <= 2 && selected == SourceFilter.ALL) return
    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for (choice in choices) {
            FilterChip(selected == choice, onClick = { onSelect(choice) }, label = { Text(choice.label) })
        }
    }
}
