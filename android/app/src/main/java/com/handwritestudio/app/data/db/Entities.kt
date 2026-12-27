package com.handwritestudio.app.data.db

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.ForeignKey
import androidx.room.Index
import androidx.room.PrimaryKey

@Entity(
    tableName = "projects",
    indices = [
        Index(value = ["active_profile_id"]),
        Index(value = ["active_machine_id"]),
    ],
    foreignKeys = [
        ForeignKey(
            entity = HandwritingProfileEntity::class,
            parentColumns = ["id"],
            childColumns = ["active_profile_id"],
            onDelete = ForeignKey.SET_NULL,
        ),
        ForeignKey(
            entity = MachineProfileEntity::class,
            parentColumns = ["id"],
            childColumns = ["active_machine_id"],
            onDelete = ForeignKey.SET_NULL,
        ),
    ],
)
data class ProjectEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val name: String,
    val description: String = "",
    @ColumnInfo(name = "project_dir") val projectDir: String,
    @ColumnInfo(name = "active_profile_id") val activeProfileId: Long? = null,
    @ColumnInfo(name = "active_machine_id") val activeMachineId: Long? = null,
    @ColumnInfo(name = "settings_json") val settingsJson: String = "{}",
    @ColumnInfo(name = "page_config_json") val pageConfigJson: String = "{}",
    @ColumnInfo(name = "created_at_ms") val createdAtMs: Long = System.currentTimeMillis(),
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "documents",
    indices = [Index(value = ["project_id"])],
    foreignKeys = [
        ForeignKey(
            entity = ProjectEntity::class,
            parentColumns = ["id"],
            childColumns = ["project_id"],
            onDelete = ForeignKey.CASCADE,
        ),
    ],
)
data class DocumentEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "project_id") val projectId: Long,
    val title: String,
    @ColumnInfo(name = "source_type") val sourceType: String,
    @ColumnInfo(name = "text_file_path") val textFilePath: String,
    @ColumnInfo(name = "geometry_file_path") val geometryFilePath: String? = null,
    @ColumnInfo(name = "char_count") val charCount: Int = 0,
    @ColumnInfo(name = "page_count") val pageCount: Int = 1,
    @ColumnInfo(name = "text_revision") val textRevision: Int = 0,
    @ColumnInfo(name = "metadata_json") val metadataJson: String = "{}",
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "handwriting_profiles",
    indices = [Index(value = ["name"], unique = true)],
)
data class HandwritingProfileEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val name: String,
    val description: String = "",
    @ColumnInfo(name = "profile_version") val profileVersion: Int = 1,
    @ColumnInfo(name = "profile_json_path") val profileJsonPath: String,
    @ColumnInfo(name = "features_json") val featuresJson: String = "{}",
    @ColumnInfo(name = "template_count") val templateCount: Int = 0,
    @ColumnInfo(name = "overall_confidence") val overallConfidence: Float = 0f,
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "handwriting_samples",
    indices = [
        Index(value = ["profile_id"]),
        Index(value = ["profile_id", "sample_id"], unique = true),
    ],
    foreignKeys = [
        ForeignKey(
            entity = HandwritingProfileEntity::class,
            parentColumns = ["id"],
            childColumns = ["profile_id"],
            onDelete = ForeignKey.CASCADE,
        ),
    ],
)
data class HandwritingSampleEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "profile_id") val profileId: Long,
    @ColumnInfo(name = "sample_id") val sampleId: String,
    @ColumnInfo(name = "original_path") val originalPath: String,
    @ColumnInfo(name = "processed_path") val processedPath: String? = null,
    val transcript: String = "",
    @ColumnInfo(name = "include_in_aggregation") val includeInAggregation: Boolean = true,
    @ColumnInfo(name = "quality_score") val qualityScore: Float = 0f,
    @ColumnInfo(name = "order_index") val orderIndex: Int = 0,
)

@Entity(
    tableName = "machine_profiles",
    indices = [Index(value = ["name"], unique = true)],
)
data class MachineProfileEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val name: String,
    @ColumnInfo(name = "model_name") val modelName: String = "Anycubic Kobra 2 Neo",
    @ColumnInfo(name = "is_calibrated") val isCalibrated: Boolean = false,
    @ColumnInfo(name = "config_json") val configJson: String,
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "calibration_records",
    indices = [Index(value = ["machine_id"])],
    foreignKeys = [
        ForeignKey(
            entity = MachineProfileEntity::class,
            parentColumns = ["id"],
            childColumns = ["machine_id"],
            onDelete = ForeignKey.CASCADE,
        ),
    ],
)
data class CalibrationRecordEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "machine_id") val machineId: Long,
    @ColumnInfo(name = "operation_name") val operationName: String,
    @ColumnInfo(name = "origin_x_mm") val originXMm: Double,
    @ColumnInfo(name = "origin_y_mm") val originYMm: Double,
    @ColumnInfo(name = "z_pen_up_mm") val zPenUpMm: Double,
    @ColumnInfo(name = "z_pen_down_mm") val zPenDownMm: Double,
    @ColumnInfo(name = "paper_thickness_mm") val paperThicknessMm: Double = 0.1,
    @ColumnInfo(name = "verified_by_user") val verifiedByUser: Boolean = false,
    val notes: String = "",
    @ColumnInfo(name = "created_at_ms") val createdAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "app_settings",
)
data class AppSettingEntity(
    @PrimaryKey val key: String,
    @ColumnInfo(name = "value_json") val valueJson: String,
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(tableName = "scan_sessions")
data class ScanSessionEntity(
    @PrimaryKey val sessionId: String,
    val name: String,
    val status: String = "active",
    @ColumnInfo(name = "created_at_ms") val createdAtMs: Long = System.currentTimeMillis(),
    @ColumnInfo(name = "updated_at_ms") val updatedAtMs: Long = System.currentTimeMillis(),
)

@Entity(
    tableName = "scan_pages",
    indices = [Index(value = ["session_id"])],
    foreignKeys = [
        ForeignKey(
            entity = ScanSessionEntity::class,
            parentColumns = ["sessionId"],
            childColumns = ["session_id"],
            onDelete = ForeignKey.CASCADE,
        ),
    ],
)
data class ScanPageEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    @ColumnInfo(name = "session_id") val sessionId: String,
    @ColumnInfo(name = "order_index") val orderIndex: Int,
    @ColumnInfo(name = "original_path") val originalPath: String,
    @ColumnInfo(name = "processed_path") val processedPath: String,
    @ColumnInfo(name = "thumbnail_path") val thumbnailPath: String,
    @ColumnInfo(name = "rotation_deg") val rotationDeg: Int = 0,
    @ColumnInfo(name = "crop_quad_compact") val cropQuadCompact: String = "0,0;1,0;1,1;0,1",
    @ColumnInfo(name = "filter_name") val filterName: String = "ENHANCED_COLOR",
    val brightness: Float = 0f,
    val contrast: Float = 1.0f,
    val threshold: Int = 155,
    @ColumnInfo(name = "ocr_text") val ocrText: String = "",
    @ColumnInfo(name = "ocr_status") val ocrStatus: String = "pending",
    @ColumnInfo(name = "ocr_error") val ocrError: String? = null,
)
