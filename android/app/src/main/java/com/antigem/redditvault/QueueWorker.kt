package com.antigem.redditvault

import android.content.Context
import android.util.Log
import androidx.work.Worker
import androidx.work.WorkerParameters
import java.io.File

class QueueWorker(
    appContext: Context,
    params: WorkerParameters
) : Worker(appContext, params) {

    override fun doWork(): Result {
        return try {
            val pubScript = File(applicationContext.filesDir, "mini-apps/reddit-vault/publisher.py")
            if (!pubScript.exists()) {
                RuntimeSetup.ensureInitialized(applicationContext)
            }
            val cmd = "python3 '${pubScript.absolutePath}' queue-run-due --out '${RuntimeSetup.OUT_ROOT}'"
            val (rc, output) = RuntimeSetup.runShellCommand(applicationContext, cmd, timeoutSec = 240)
            Log.i("RedVaultQueueWorker", "rc=$rc out=${output.take(240)}")
            Result.success()
        } catch (e: Throwable) {
            Log.e("RedVaultQueueWorker", "Queue worker failed", e)
            Result.retry()
        }
    }
}
