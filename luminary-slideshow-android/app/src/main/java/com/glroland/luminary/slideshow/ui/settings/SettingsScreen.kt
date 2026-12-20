package com.glroland.luminary.slideshow.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material3.Surface
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Slider
import androidx.compose.foundation.layout.Box
import com.glroland.luminary.slideshow.data.MAX_TRANSITION_MS
import com.glroland.luminary.slideshow.data.MIN_TRANSITION_MS
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.activity.compose.BackHandler
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.glroland.luminary.slideshow.data.ScreenOrientation
import com.glroland.luminary.slideshow.ui.HomeApp

/**
 * [onDone] is called after a successful Save and on Back/Cancel (which discards edits). While setup is
 * required (first launch, damaged or unusable settings) there is no Cancel and Back does nothing:
 * the only way out is a valid Save.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onDone: () -> Unit,
    viewModel: SettingsViewModel = viewModel(factory = SettingsViewModel.Factory),
) {
    LaunchedEffect(viewModel.saved) { if (viewModel.saved) onDone() }

    val form = viewModel.form
    val errors = viewModel.errors
    val show = viewModel.showErrors
    var tokenVisible by remember { mutableStateOf(false) }
    BackHandler(enabled = viewModel.setupRequired) { /* stay until saved */ }

    Scaffold(
        topBar = { TopAppBar(title = { Text("Settings") }) },
        // Save stays on screen (above the keyboard too) while the fields scroll behind it.
        bottomBar = {
            Surface(tonalElevation = 3.dp, shadowElevation = 3.dp) {
                Column(
                    Modifier
                        .fillMaxWidth()
                        .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                        .padding(horizontal = 24.dp, vertical = 12.dp)
                        .widthIn(max = 640.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                        Button(onClick = viewModel::save, enabled = viewModel.canSave) { Text("Save") }
                        if (!viewModel.setupRequired) TextButton(onClick = onDone) { Text("Cancel") }
                        if (viewModel.loaded && errors.any) {
                            Text(
                                "Fill in every field correctly to save.",
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                    viewModel.saveError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            }
        },
    ) { padding ->
        Column(
            Modifier
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp, vertical = 8.dp)
                .widthIn(max = 640.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            val notice = viewModel.notice
            if (notice != null || (viewModel.setupRequired && viewModel.loaded)) {
                Text(
                    notice ?: "Welcome. Enter the server address and display token, then save.",
                    color = if (notice != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                )
            }
            OutlinedTextField(
                value = form.url,
                onValueChange = { v -> viewModel.update { it.copy(url = v) } },
                label = { Text("Server URL") },
                placeholder = { Text("https://luminary.example.com") },
                singleLine = true,
                enabled = viewModel.loaded,
                isError = (show || form.url.isNotEmpty()) && errors.url != null,
                supportingText = {
                    val text = when {
                        (show || form.url.isNotEmpty()) && errors.url != null -> errors.url
                        viewModel.urlIsInsecure ->
                            "Plain http: the token is sent unencrypted. Use https if you can."
                        else -> null
                    }
                    Text(text ?: "A copied display link fills in the token too.")
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth(),
            )

            OutlinedTextField(
                value = form.token,
                onValueChange = { v -> viewModel.update { it.copy(token = v) } },
                label = { Text("Display token") },
                singleLine = true,
                enabled = viewModel.loaded,
                isError = (show || form.token.isNotEmpty()) && errors.token != null,
                supportingText = {
                    if ((show || form.token.isNotEmpty()) && errors.token != null) Text(errors.token)
                },
                visualTransformation =
                    if (tokenVisible) VisualTransformation.None else PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false),
                trailingIcon = {
                    TextButton(onClick = { tokenVisible = !tokenVisible }) {
                        Text(if (tokenVisible) "Hide" else "Show")
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            )

            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(onClick = viewModel::testConnection, enabled = viewModel.loaded && !viewModel.testing) {
                    Text("Test connection")
                }
                if (viewModel.testing) CircularProgressIndicator(Modifier.padding(4.dp))
                viewModel.testOutcome?.let {
                    Text(
                        it.text,
                        color = if (it.ok) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    )
                }
            }
            // The underlying reason for a failed test (DNS, refused, certificate, server's message...).
            viewModel.testOutcome?.detail?.let {
                Text(
                    "Reason: $it",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }

            SwitchRow("Max image size: auto (screen size)", form.autoDimension) { on ->
                viewModel.update { it.copy(autoDimension = on) }
            }
            if (!form.autoDimension) {
                OutlinedTextField(
                    value = form.dimension,
                    onValueChange = { v -> viewModel.update { it.copy(dimension = v.filter(Char::isDigit)) } },
                    label = { Text("Max image dimension (px)") },
                    singleLine = true,
                    isError = (show || form.dimension.isNotEmpty()) && errors.dimension != null,
                    supportingText = { if ((show || form.dimension.isNotEmpty()) && errors.dimension != null) Text(errors.dimension) },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            OutlinedTextField(
                value = form.interval,
                onValueChange = { v -> viewModel.update { it.copy(interval = v.filter(Char::isDigit)) } },
                label = { Text("Default interval (seconds)") },
                singleLine = true,
                isError = errors.interval != null,
                supportingText = {
                    Text(errors.interval ?: "Used only when the server sends no interval.")
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )

            OutlinedTextField(
                value = form.retry,
                onValueChange = { v -> viewModel.update { it.copy(retry = v.filter(Char::isDigit)) } },
                label = { Text("Retry when offline (seconds)") },
                singleLine = true,
                isError = errors.retry != null,
                supportingText = {
                    Text(errors.retry ?: "Wait this long before trying the server again. The current photo stays up.")
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )

            SwitchRow("Keep screen on", form.keepScreenOn) { on ->
                viewModel.update { it.copy(keepScreenOn = on) }
            }

            OrientationRow(form.orientation) { o -> viewModel.update { it.copy(orientation = o) } }

            HomeScreenRow()

            AndroidSettingsRow()

            Column {
                Text("Transition length: %.1f s".format(form.transitionMillis / 1000f))
                Slider(
                    value = form.transitionMillis.toFloat(),
                    onValueChange = { v -> viewModel.update { it.copy(transitionMillis = (v / 100).toInt() * 100) } },
                    valueRange = MIN_TRANSITION_MS.toFloat()..MAX_TRANSITION_MS.toFloat(),
                )
            }
            SwitchRow("Ken Burns (slow pan and zoom)", form.kenBurns) { on ->
                viewModel.update { it.copy(kenBurns = on) }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun OrientationRow(selected: ScreenOrientation, onChange: (ScreenOrientation) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("Orientation")
        val options = ScreenOrientation.entries
        SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
            options.forEachIndexed { i, o ->
                SegmentedButton(
                    selected = o == selected,
                    onClick = { onChange(o) },
                    shape = SegmentedButtonDefaults.itemShape(index = i, count = options.size),
                ) { Text(o.label) }
            }
        }
        Text(
            when (selected) {
                ScreenOrientation.Landscape -> "Always landscape, either way up."
                ScreenOrientation.Portrait -> "Always portrait, either way up."
                ScreenOrientation.Auto -> "Follows how the device is held (needs Android's auto-rotate on)."
            },
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

@Composable
private fun SwitchRow(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label)
        Switch(checked = checked, onCheckedChange = onChange)
    }
}

/**
 * Whether the slideshow is the tablet's home screen, and a button to Android's chooser. Applies at once
 * (it's Android's setting, not one of ours), so Save/Cancel don't affect it. Re-checked on return.
 */
@Composable
private fun HomeScreenRow() {
    val context = LocalContext.current
    var isHome by remember { mutableStateOf(HomeApp.isDefault(context)) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { isHome = HomeApp.isDefault(context) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(if (isHome) "Home screen: this slideshow" else "Home screen: another app")
            OutlinedButton(onClick = { HomeApp.openChooser(context) }) { Text("Change") }
        }
        Text(
            if (isHome) {
                "Starts after a reboot or power cut and comes back after a crash. To use the tablet's " +
                    "normal launcher again, choose it under Change."
            } else {
                "Choose this slideshow as the home app so it starts by itself after a reboot or power cut " +
                    "and comes back after a crash."
            },
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

/** A way into Android's own settings, which matters when the slideshow is the home screen. */
@Composable
private fun AndroidSettingsRow() {
    val context = LocalContext.current
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("Android settings")
        OutlinedButton(onClick = { HomeApp.openAndroidSettings(context) }) { Text("Open") }
    }
}
