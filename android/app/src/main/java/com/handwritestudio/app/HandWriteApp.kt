package com.handwritestudio.app

import android.app.Application
import com.handwritestudio.app.data.db.HandWriteDatabase
import com.handwritestudio.app.data.repository.DocumentScannerRepository
import com.handwritestudio.app.data.repository.HandWriteRepository
import com.handwritestudio.app.data.storage.LocalFileStore
import com.handwritestudio.app.domain.engine.HandwritingEngine
import com.handwritestudio.app.domain.engine.NativeHandwritingEngine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

class HandWriteApp : Application() {
    val applicationScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val database: HandWriteDatabase by lazy { HandWriteDatabase.create(this) }
    val fileStore: LocalFileStore by lazy { LocalFileStore(filesDir) }
    val repository: HandWriteRepository by lazy { HandWriteRepository(database, fileStore) }
    val scannerRepository: DocumentScannerRepository by lazy { DocumentScannerRepository(database, filesDir) }

    val handwritingEngine: HandwritingEngine by lazy {
        val json = assets.open("parametric_glyphs.json").bufferedReader(Charsets.UTF_8).use { it.readText() }
        NativeHandwritingEngine.fromJsonString(json)
    }

    override fun onCreate() {
        super.onCreate()
        applicationScope.launch {
            repository.seedDefaultMachineIfMissing()
        }
    }
}
