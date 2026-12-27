package com.handwritestudio.app.data.db

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

@Database(
    entities = [
        ProjectEntity::class,
        DocumentEntity::class,
        HandwritingProfileEntity::class,
        HandwritingSampleEntity::class,
        MachineProfileEntity::class,
        CalibrationRecordEntity::class,
        AppSettingEntity::class,
    ],
    version = 1,
    exportSchema = true,
)
abstract class HandWriteDatabase : RoomDatabase() {
    abstract fun projectDao(): ProjectDao
    abstract fun documentDao(): DocumentDao
    abstract fun handwritingProfileDao(): HandwritingProfileDao
    abstract fun machineProfileDao(): MachineProfileDao
    abstract fun appSettingDao(): AppSettingDao

    companion object {
        const val DB_NAME = "handwrite_studio_android.db"

        fun create(context: Context): HandWriteDatabase =
            Room.databaseBuilder(
                context.applicationContext,
                HandWriteDatabase::class.java,
                DB_NAME,
            ).build()
    }
}
