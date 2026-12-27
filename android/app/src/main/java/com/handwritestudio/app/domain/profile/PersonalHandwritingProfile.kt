package com.handwritestudio.app.domain.profile

import com.handwritestudio.app.domain.engine.GlyphTemplate
import com.handwritestudio.app.domain.gcode.Point2D
import com.handwritestudio.app.domain.gcode.VectorStroke
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.max
import kotlin.math.min

/**
 * Pure local personal handwriting profile model.
 * Stores style features extracted from user samples + custom captured character stroke overrides.
 * Works fully offline without cloud services or fake fonts.
 */
data class PersonalStyleFeatures(
    val slantDeg: Double = 0.0,
    val charSpacingFactor: Double = 1.0,
    val wordSpacingFactor: Double = 1.0,
    val baselineVariationMm: Double = 0.18,
    val strokeVariationMm: Double = 0.05,
    val humanization: Double = 0.25,
)

data class PersonalHandwritingProfile(
    val name: String,
    val features: PersonalStyleFeatures = PersonalStyleFeatures(),
    val customGlyphs: Map<Char, GlyphTemplate> = emptyMap(),
) {
    val templateCount: Int get() = customGlyphs.size

    fun toJsonString(): String {
        val root = JSONObject()
        root.put("name", name)
        root.put("profile_version", 2)
        val feat = JSONObject().apply {
            put("slant_deg", features.slantDeg)
            put("char_spacing_factor", features.charSpacingFactor)
            put("word_spacing_factor", features.wordSpacingFactor)
            put("baseline_variation_mm", features.baselineVariationMm)
            put("stroke_variation_mm", features.strokeVariationMm)
            put("humanization", features.humanization)
        }
        root.put("features", feat)

        val templatesObj = JSONObject()
        for ((ch, tpl) in customGlyphs) {
            val gObj = JSONObject()
            gObj.put("w", tpl.widthNorm)
            gObj.put("adv", tpl.advanceWidth)
            val sArr = JSONArray()
            for (st in tpl.strokes) {
                val pArr = JSONArray()
                for (p in st.points) {
                    pArr.put(JSONArray().put(p.x).put(p.y))
                }
                sArr.put(pArr)
            }
            gObj.put("strokes", sArr)
            templatesObj.put(ch.toString(), gObj)
        }
        root.put("custom_glyphs", templatesObj)
        return root.toString(2)
    }

    fun featuresJson(): String = JSONObject().apply {
        put("slant_deg", features.slantDeg)
        put("char_spacing_factor", features.charSpacingFactor)
        put("word_spacing_factor", features.wordSpacingFactor)
        put("baseline_variation_mm", features.baselineVariationMm)
        put("stroke_variation_mm", features.strokeVariationMm)
        put("humanization", features.humanization)
    }.toString()

    companion object {
        /**
         * Normalizes raw touchscreen strokes captured in a canvas box into the canonical
         * desktop glyph coordinate convention (baseline y=0.0, cap top y=-1.0, left x=0.05).
         */
        fun normalizeCapturedStrokes(rawStrokes: List<List<Point2D>>): GlyphTemplate? {
            val allPts = rawStrokes.flatten()
            if (allPts.size < 2) return null
            var minX = Double.POSITIVE_INFINITY
            var maxX = Double.NEGATIVE_INFINITY
            var minY = Double.POSITIVE_INFINITY
            var maxY = Double.NEGATIVE_INFINITY
            for (p in allPts) {
                minX = min(minX, p.x)
                maxX = max(maxX, p.x)
                minY = min(minY, p.y)
                maxY = max(maxY, p.y)
            }
            val height = max(1.0, maxY - minY)
            val width = max(1.0, maxX - minX)
            val normW = (width / height).coerceIn(0.18, 1.4)
            val strokes = rawStrokes.mapNotNull { pts ->
                if (pts.size < 2) null
                else VectorStroke(
                    points = pts.map { p ->
                        Point2D(
                            x = 0.05 + ((p.x - minX) / height),
                            y = ((p.y - maxY) / height), // baseline=0, top=-1
                        )
                    },
                    isPenDown = true,
                )
            }
            if (strokes.isEmpty()) return null
            return GlyphTemplate(
                widthNorm = normW,
                advanceWidth = normW + 0.12,
                strokes = strokes,
            )
        }

        fun fromJsonString(jsonText: String): PersonalHandwritingProfile {
            if (jsonText.isBlank() || jsonText.trim() == "{}") {
                return PersonalHandwritingProfile(name = "Default")
            }
            val root = JSONObject(jsonText)
            val name = root.optString("name", "Imported Profile")
            val fObj = root.optJSONObject("features")
            val features = PersonalStyleFeatures(
                slantDeg = fObj?.optDouble("slant_deg", fObj.optDouble("slant_angle_deg", 0.0)) ?: 0.0,
                charSpacingFactor = fObj?.optDouble("char_spacing_factor", 1.0) ?: 1.0,
                wordSpacingFactor = fObj?.optDouble("word_spacing_factor", 1.0) ?: 1.0,
                baselineVariationMm = fObj?.optDouble("baseline_variation_mm", 0.18) ?: 0.18,
                strokeVariationMm = fObj?.optDouble("stroke_variation_mm", 0.05) ?: 0.05,
                humanization = fObj?.optDouble("humanization", 0.25) ?: 0.25,
            )
            val custom = LinkedHashMap<Char, GlyphTemplate>()

            // Native Android format: custom_glyphs
            val cg = root.optJSONObject("custom_glyphs")
            if (cg != null) {
                val keys = cg.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    if (k.length != 1) continue
                    val obj = cg.optJSONObject(k) ?: continue
                    val w = obj.optDouble("w", 0.5)
                    val adv = obj.optDouble("adv", 0.62)
                    val sArr = obj.optJSONArray("strokes") ?: continue
                    val strokes = mutableListOf<VectorStroke>()
                    for (si in 0 until sArr.length()) {
                        val pArr = sArr.optJSONArray(si) ?: continue
                        val pts = mutableListOf<Point2D>()
                        for (pi in 0 until pArr.length()) {
                            val pt = pArr.optJSONArray(pi) ?: continue
                            if (pt.length() >= 2) pts.add(Point2D(pt.getDouble(0), pt.getDouble(1)))
                        }
                        if (pts.size >= 2) strokes.add(VectorStroke(points = pts))
                    }
                    if (strokes.isNotEmpty()) custom[k[0]] = GlyphTemplate(w, adv, strokes)
                }
            }

            // Desktop HandwritingProfile.json compatibility: templates -> { "a": [ { width_norm, advance_width, strokes: [{points:[{x,y}]}] } ] }
            val dt = root.optJSONObject("templates")
            if (dt != null && custom.isEmpty()) {
                val keys = dt.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    if (k.length != 1) continue
                    val variants = dt.optJSONArray(k) ?: continue
                    if (variants.length() == 0) continue
                    val v0 = variants.optJSONObject(0) ?: continue
                    val w = v0.optDouble("width_norm", 0.5)
                    val adv = v0.optDouble("advance_width", w + 0.12)
                    val sArr = v0.optJSONArray("strokes") ?: continue
                    val strokes = mutableListOf<VectorStroke>()
                    for (si in 0 until sArr.length()) {
                        val sObj = sArr.optJSONObject(si) ?: continue
                        val pArr = sObj.optJSONArray("points") ?: continue
                        val pts = mutableListOf<Point2D>()
                        for (pi in 0 until pArr.length()) {
                            val pObj = pArr.optJSONObject(pi) ?: continue
                            pts.add(Point2D(pObj.getDouble("x"), pObj.getDouble("y")))
                        }
                        if (pts.size >= 2) strokes.add(VectorStroke(points = pts))
                    }
                    if (strokes.isNotEmpty()) custom[k[0]] = GlyphTemplate(w, adv, strokes)
                }
            }
            return PersonalHandwritingProfile(name = name, features = features, customGlyphs = custom)
        }
    }
}
