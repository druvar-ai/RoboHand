package com.handwritestudio.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.lifecycle.viewmodel.compose.viewModel
import com.handwritestudio.app.ui.navigation.HandWriteNavHost
import com.handwritestudio.app.ui.theme.HandWriteDarkTheme
import com.handwritestudio.app.ui.viewmodel.MainViewModel
import com.handwritestudio.app.ui.viewmodel.ScannerViewModel

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val app = application as HandWriteApp
        setContent {
            HandWriteDarkTheme {
                val vm: MainViewModel = viewModel(
                    factory = MainViewModel.factory(app.repository, app.handwritingEngine, app.fileStore)
                )
                val scannerVm: ScannerViewModel = viewModel(
                    factory = ScannerViewModel.factory(app.scannerRepository)
                )
                HandWriteNavHost(viewModel = vm, scannerViewModel = scannerVm)
            }
        }
    }
}
