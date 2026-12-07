package dev.agentmonitor

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SourceContractTest {
    private val sources = listOf(Source.DSH, Source.ZCODE, Source.WORKBUDDY)

    @Test fun newSourcesRoundTripThroughSnapshotsEventsAndCacheWithoutInventingStateOrUsage() {
        for (source in sources) {
            val raw = Raw.snapshot(7, 3).replace("\"source\":\"codex_cli\"", "\"source\":\"${source.wireName}\"")
            val snapshot = WireProtocol.snapshot(raw)
            assertEquals(source, snapshot.runs.single().source)
            assertEquals(WorkState.RUNNING, snapshot.runs.single().workState)
            assertNull(snapshot.usageSummary)
            val roundTrip = WireProtocol.snapshot(WireProtocol.encodeSnapshot(snapshot))
            assertEquals(snapshot, roundTrip)
            val store = SnapshotStore()
            assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(WireProtocol.encodeSnapshot(snapshot), Raw.time))
            assertEquals(source, store.current.value?.snapshot?.runs?.single()?.source)
            val page = WireProtocol.page(Raw.page(1..1, 1)
                .replace("\"source\":\"codex_cli\"", "\"source\":\"${source.wireName}\""))
            assertEquals(source, (page.events.single().event.payload as RunPayload).source)
        }
        assertEquals(listOf("dsh", "zcode", "workbuddy"), sources.map { it.wireName })
        assertEquals(listOf("DSH", "ZCode", "WorkBuddy"), sources.map(DisplayMapper::source))
        assertEquals(listOf("DSH", "ZC", "WB"), sources.map(::sourceMark))
        assertEquals("Antigravity", DisplayMapper.source(Source.ANTIGRAVITY))
        assertEquals("AG", sourceMark(Source.ANTIGRAVITY))
        assertEquals("Codex CLI", DisplayMapper.source(Source.CODEX_CLI))
        assertEquals("Claude Code", DisplayMapper.source(Source.CLAUDE_CODE))
    }

    @Test fun sourcesAreFilteredIndependentlyWithStableReadingKeysAndTitles() {
        val base = WireProtocol.snapshot(Raw.snapshot(7, 3))
        val runs = Source.entries.filter { it != Source.UNKNOWN }.mapIndexed { index, source ->
            base.runs.single().copy(runId = "r$index", source = source)
        }
        val snapshot = base.copy(runs = runs)
        assertEquals(runs.size, RunFilter.ALL.visibleRuns(snapshot).size)
        for (filter in listOf(SourceFilter.DSH, SourceFilter.ZCODE, SourceFilter.WORKBUDDY,
            SourceFilter.ANTIGRAVITY, SourceFilter.CLAUDE_CODE)) {
            val selected = RunFilter.RUNNING.visibleRuns(snapshot, filter).values.single()
            assertTrue(filter.accepts(selected.source))
            assertEquals(runs.single { it.source == selected.source }.runId, selected.runId)
            assertEquals(runPrimaryTitle(selected), runPrimaryTitle(selected.copy(source = Source.CODEX_CLI)))
            assertEquals(0, RunFilter.FAILED.visibleRuns(snapshot, filter).size)
        }
        assertEquals(2, RunFilter.ALL.visibleRuns(snapshot, SourceFilter.CODEX).size)
        val all = ReadingContext("A", SampleScenario.NONE)
        val dsh = all.copy(sourceFilter = SourceFilter.DSH)
        val wb = all.copy(sourceFilter = SourceFilter.WORKBUDDY)
        assertEquals("A|NONE|ALL|", all.saveKey())
        assertFalse(dsh.saveKey() == wb.saveKey())
        val restored = restoreReadingList(listOf("obsolete"), dsh.saveKey(), listOf("fresh"), wb,
            anchored = true, key = { it })
        assertEquals(listOf("fresh"), restored.items)
        assertNull(restored.pending)
    }

    @Test fun focusCapsuleUsesTheActualSourceInsteadOfFallingBackToCodex() {
        val base = WireProtocol.snapshot(Raw.snapshot(7, 3))
        for (source in sources) {
            val run = base.runs.single().copy(source = source, workState = WorkState.RUNNING)
            val snapshot = base.copy(runs = listOf(run), summary = MonitorSummary(0, 1, 0, 0, 1),
                pendingItems = emptyList(), linkHealth = LinkHealth.ONLINE)
            assertEquals(listOf("${sourceMark(source)} 运行"), buildLiveUpdateChips(snapshot,
                TransportState.CONNECTED, LiveUpdateTextMode.FOCUS_LABEL))
        }
    }
}
