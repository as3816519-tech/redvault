package com.antigem.redditvault

import android.app.Application
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class RedVaultApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Executors.newSingleThreadExecutor().execute {
            RuntimeSetup.ensureInitialized(this)
        }
        scheduleQueueWorker()
    }

    private fun scheduleQueueWorker() {
        val constraints = Constraints.Builder()
            .setRequiredNetworkType(NetworkType.CONNECTED)
            .build()
        val request = PeriodicWorkRequestBuilder<QueueWorker>(15, TimeUnit.MINUTES)
            .setConstraints(constraints)
            .build()
        WorkManager.getInstance(this).enqueueUniquePeriodicWork(
            "redvault_publish_queue",
            ExistingPeriodicWorkPolicy.KEEP,
            request
        )
    }
}
