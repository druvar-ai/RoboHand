package com.handwritestudio.app.domain.model

enum class PaperPreset(
    val displayName: String,
    val widthMm: Double,
    val heightMm: Double,
    val defaultPaperType: String = "unruled",
    val defaultRuleSpacingMm: Double = 8.0,
) {
    A5("A5", 148.0, 210.0),
    RECORD_NOTEBOOK("Record Notebook", 173.0, 210.0, "ruled", 7.5),
    ASSIGNMENT_NOTEBOOK("Assignment Notebook", 185.0, 310.0),
    A4("A4", 210.0, 297.0),
    CUSTOM("Custom", 148.0, 210.0),
}

data class PageConfig(
    val preset: PaperPreset = PaperPreset.A5,
    val widthMm: Double = 148.0,
    val heightMm: Double = 210.0,
    val orientation: String = "portrait",
    val marginLeftMm: Double = 0.0,
    val marginRightMm: Double = 12.0,
    val marginTopMm: Double = 14.0,
    val marginBottomMm: Double = 14.0,
    val paperType: String = "unruled",
    val ruleSpacingMm: Double = 8.0,
    val unruledLineSpacingMm: Double = 10.0,
    val handwritingScalePct: Int = 100,
    val charSpacingFactor: Double = 1.0,
    val wordSpacingFactor: Double = 1.0,
    val slantDeg: Double = 0.0,
    val baselineVariationMm: Double = 0.18,
    val strokeVariationMm: Double = 0.0,
    val humanization: Double = 0.2,
    val omitSecondaryStrokes: Boolean = true,
    val continuousWordPaths: Boolean = true,
) {
    fun effectiveWidthMm(): Double = if (orientation == "landscape") heightMm else widthMm
    fun effectiveHeightMm(): Double = if (orientation == "landscape") widthMm else heightMm
    fun effectiveLineSpacingMm(): Double = if (paperType == "ruled") ruleSpacingMm else unruledLineSpacingMm
    fun scaledWritingSizeMm(baseMm: Double = 5.8): Double =
        (baseMm * handwritingScalePct.coerceIn(50, 200) / 100.0)
}
