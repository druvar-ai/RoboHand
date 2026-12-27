package com.handwritestudio.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

// Mirrors desktop HandWrite Studio deep charcoal dark theme (#141416)
private val HandWriteDarkColors = darkColorScheme(
    primary = Color(0xFF3B82F6),
    onPrimary = Color(0xFFFFFFFF),
    secondary = Color(0xFF34343A),
    onSecondary = Color(0xFFECEEF1),
    background = Color(0xFF141416),
    onBackground = Color(0xFFECEEF1),
    surface = Color(0xFF202024),
    onSurface = Color(0xFFECEEF1),
    surfaceVariant = Color(0xFF1E1E22),
    onSurfaceVariant = Color(0xFFA1A6B0),
    outline = Color(0xFF34343A),
    error = Color(0xFFEF4444),
)

@Composable
fun HandWriteDarkTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = HandWriteDarkColors,
        content = content,
    )
}
