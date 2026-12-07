package dev.agentmonitor

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

/** Always reachable, including builds that deliberately declare no camera permission. */
@Composable
internal fun PastePairingCard(state: ConnectSheetState) {
    val context = LocalContext.current
    val colors = LocalSoftGlassColors.current
    val busy = state.busy || state.discovering
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(15.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("粘贴或输入配对链接", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            Text(
                "在电脑端复制配对链接，可导入 v1 中继凭据或 v2 一次性 TLS 配对码。请核对目标后确认连接。",
                color = colors.textSecondary, style = MaterialTheme.typography.bodySmall,
            )
            SoftFilledField(
                value = state.pairingInput,
                onValueChange = { state.pairingInput = it; state.error = null; state.draft = null },
                label = "配对链接",
                placeholder = "${BuildConfig.PAIRING_SCHEME}://pair?...",
                keyboardType = KeyboardType.Uri,
                password = true,
                enabled = !busy,
            )
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                MonitorActionButton(
                    "粘贴配对链接", { state.stage(clipboardPairingText(context)) }, Modifier.weight(1f),
                    primary = false, enabled = !busy,
                )
                MonitorActionButton(
                    "解析链接", { state.stage(state.pairingInput) }, Modifier.weight(1f),
                    enabled = !busy && state.pairingInput.isNotBlank(),
                )
            }
        }
    }
}
