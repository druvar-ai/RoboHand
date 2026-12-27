package com.handwritestudio.app.data.db

import androidx.room.Dao
import androidx.room.Delete
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Update
import kotlinx.coroutines.flow.Flow

@Dao
interface ProjectDao {
    @Query("SELECT * FROM projects ORDER BY updated_at_ms DESC")
    fun observeAll(): Flow<List<ProjectEntity>>

    @Query("SELECT * FROM projects WHERE id = :id")
    suspend fun getById(id: Long): ProjectEntity?

    @Insert(onConflict = OnConflictStrategy.ABORT)
    suspend fun insert(project: ProjectEntity): Long

    @Update
    suspend fun update(project: ProjectEntity)

    @Delete
    suspend fun delete(project: ProjectEntity)
}

@Dao
interface DocumentDao {
    @Query("SELECT * FROM documents WHERE project_id = :projectId ORDER BY updated_at_ms DESC")
    fun observeForProject(projectId: Long): Flow<List<DocumentEntity>>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsert(document: DocumentEntity): Long
}

@Dao
interface HandwritingProfileDao {
    @Query("SELECT * FROM handwriting_profiles ORDER BY name ASC")
    fun observeAll(): Flow<List<HandwritingProfileEntity>>

    @Query("SELECT * FROM handwriting_profiles WHERE id = :id")
    suspend fun getById(id: Long): HandwritingProfileEntity?

    @Insert(onConflict = OnConflictStrategy.ABORT)
    suspend fun insert(profile: HandwritingProfileEntity): Long

    @Update
    suspend fun update(profile: HandwritingProfileEntity)

    @Delete
    suspend fun delete(profile: HandwritingProfileEntity)
}

@Dao
interface MachineProfileDao {
    @Query("SELECT * FROM machine_profiles ORDER BY id ASC")
    fun observeAll(): Flow<List<MachineProfileEntity>>

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insertIgnore(machine: MachineProfileEntity): Long
}

@Dao
interface AppSettingDao {
    @Query("SELECT value_json FROM app_settings WHERE key = :key")
    suspend fun get(key: String): String?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun put(setting: AppSettingEntity)
}

@Dao
interface ScanSessionDao {
    @Query("SELECT * FROM scan_sessions ORDER BY updated_at_ms DESC")
    fun observeSessions(): Flow<List<ScanSessionEntity>>

    @Query("SELECT * FROM scan_pages WHERE session_id = :sessionId ORDER BY order_index ASC")
    fun observePages(sessionId: String): Flow<List<ScanPageEntity>>

    @Query("SELECT * FROM scan_pages WHERE session_id = :sessionId ORDER BY order_index ASC")
    suspend fun getPages(sessionId: String): List<ScanPageEntity>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertSession(session: ScanSessionEntity)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertPage(page: ScanPageEntity): Long

    @Update
    suspend fun updatePage(page: ScanPageEntity)

    @Delete
    suspend fun deletePage(page: ScanPageEntity)

    @Delete
    suspend fun deleteSession(session: ScanSessionEntity)
}
