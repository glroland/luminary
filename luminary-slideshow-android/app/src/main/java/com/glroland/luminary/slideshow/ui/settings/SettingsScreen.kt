package com.glroland.luminary.slideshow.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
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
import com.glroland.luminary.slideshow.data.TransitionStyle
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
import androidx.lifecycle.viewmodel.compose.viewModel

/** [onDone] is called after a successful Save and on Back/Cancel (which discards edits). */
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

    Scaffold(topBar = { TopAppBar(title = { Text("Settings") }) }) { padding ->
        Column(
            Modifier
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp, vertical = 8.dp)
                .widthIn(max = 640.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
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
                    if (text != null) Text(text)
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

            SwitchRow("Max image size: auto (screen size)", form.autoDimension) { on ->
                viewModel.update { it.copy(autoDimension = on) }
            }
            if (!form.autoDimension) {
                OutlinedTextField(
                    value = form.dimension,
                    onValueChange = { v -> viewModel.update { it.copy(dimension = v.filter(Char::isDigit)) } },
                    label = { Text("Max image dimension (px)") },
                    singleLine = true,
                    isError = show && errors.dimension != null,
                    supportingText = { if (show && errors.dimension != null) Text(errors.dimension) },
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

            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("Transition")
                var menuOpen by remember { mutableStateOf(false) }
                Box {
                    OutlinedButton(onClick = { menuOpen = true }) { Text(form.transitionStyle.label) }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        TransitionStyle.entries.forEach { style ->
                            DropdownMenuItem(
                                text = { Text(style.label) },
                                onClick = {
                                    menuOpen = false
                                    viewModel.update { it.copy(transitionStyle = style) }
                                },
                            )
                        }
                    }
                }
            }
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

            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = viewModel::save, enabled = viewModel.loaded) { Text("Save") }
                TextButton(onClick = onDone) { Text("Cancel") }
            }
        }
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
