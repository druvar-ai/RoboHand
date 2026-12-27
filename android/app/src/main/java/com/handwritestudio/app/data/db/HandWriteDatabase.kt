package com.handwritestudio.app.data.db

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase

@Database(
    entities = [
        ProjectEntity::class,
        DocumentEntity::class,
        HandwritingProfileEntity::class,
        HandwritingSampleEntity::class,
        MachineProfileEntity::class,
        CalibrationRecordEntity::class,
        AppSettingEntity::class,
        ScanSessionEntity::class,
        ScanPageEntity::class,
    ],
    version = 2,
    exportSchema = true,
)
abstract class HandWriteDatabase : RoomDatabase() {
    abstract fun projectDao(): ProjectDao
    abstract fun documentDao(): DocumentDao
    abstract fun handwritingProfileDao(): HandwritingProfileDao
    abstract fun machineProfileDao(): MachineProfileDao
    abstract fun appSettingDao(): AppSettingDao
    abstract fun scanSessionDao(): ScanSessionDao

    companion object {
        const val DB_NAME = "handwrite_studio_android.db"

        val MIGRATION_1_2 = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS `scan_sessions` (
                        `sessionId` TEXT NOT NULL,
                        `name` TEXT NOT NULL,
                        `status` TEXT NOT NULL,
                        `created_at_ms` INTEGER NOT NULL,
                        `updated_at_ms` INTEGER NOT NULL,
                        PRIMARY KEY(`sessionId`)
                    )
                    """.trimIndent()
                )
                db.execSQL(
                    """
                    CREATE TABLE IF NOT EXISTS `scan_pages` (
                        `id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                        `session_id` TEXT NOT NULL,
                        `order_index` INTEGER NOT NULL,
                        `original_path` TEXT NOT NULL,
                        `processed_path` TEXT NOT NULL,
                        `thumbnail_path` TEXT NOT NULL,
                        `rotation_deg` INTEGER NOT NULL,
                        `crop_quad_compact` TEXT NOT NULL,
                        `filter_name` TEXT NOT NULL,
                        `brightness` REAL NOT NULL,
                        `contrast` REAL NOT NULL,
                        `threshold` INTEGER NOT NULL,
                        `ocr_text` TEXT NOT NULL,
                        `ocr_status` TEXT NOT NULL,
                        `ocr_error` TEXT,
                        FOREIGN KEY(`session_id`) REFERENCES `scan_sessions`(`sessionId`) ON UPDATE NO ACTION ON DELETE CASCADE
                    )
                    """.trimIndent()
                )
                db.execSQL("CREATE INDEX IF NOT EXISTS `index_scan_pages_session_id` ON `scan_pages` (`session_id`)")
            }
        }

        fun create(context: Context): HandWriteDatabase =
            Room.databaseBuilder(
                context.applicationContext,
                HandWriteDatabase::class.java,
                DB_NAME,
            )
                .addMigrations(MIGRATION_1_2)
                .build()
    }
}
