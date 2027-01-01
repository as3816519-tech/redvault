package com.antigem.redditvault

import android.content.Context
import android.util.Log
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.TimeUnit

object RuntimeSetup {
    private const val TAG = "RedVaultRuntime"
    const val OUT_ROOT = "/sdcard/Download/RedditVideos"

    @Volatile
    private var ready = false

    @Synchronized
    fun ensureInitialized(context: Context) {
        if (ready) return
        val appCtx = context.applicationContext

        try {
            YoutubeDL.getInstance().init(appCtx)
        } catch (e: Throwable) {
            Log.e(TAG, "YoutubeDL init failed", e)
        }
        try {
            FFmpeg.getInstance().init(appCtx)
        } catch (e: Throwable) {
            Log.e(TAG, "FFmpeg init failed", e)
        }

        extractScripts(appCtx)
        writeBootShim(appCtx)
        ready = true
    }

    private fun extractScripts(context: Context) {
        val targetDir = File(context.filesDir, "mini-apps/reddit-vault")
        targetDir.mkdirs()
        val scripts = listOf("engine.py", "publisher.py", "studio.py")
        for (name in scripts) {
            val outFile = File(targetDir, name)
            try {
                context.assets.open("www/$name").use { input ->
                    FileOutputStream(outFile).use { output ->
                        input.copyTo(output)
                    }
                }
            } catch (e: Throwable) {
                Log.e(TAG, "Failed extracting $name", e)
            }
        }
    }

    private fun writeBootShim(context: Context) {
        val targetDir = File(context.filesDir, "mini-apps/reddit-vault").apply { mkdirs() }
        val bootFile = File(targetDir, "_rv_boot.py")
        val code = """
            import os
            import runpy
            import shutil
            import subprocess
            import sys

            RV_PYTHON = os.environ.get("RV_PYTHON", "") or sys.executable
            RV_YTDLP = os.environ.get("RV_YTDLP", "")
            RV_FFMPEG = os.environ.get("RV_FFMPEG", "")
            RV_BOOT = os.path.abspath(__file__)

            _orig_which = shutil.which
            def _patched_which(cmd, mode=os.F_OK | os.X_OK, path=None):
                name = os.path.basename(str(cmd or ""))
                if name == "yt-dlp" and RV_YTDLP:
                    return RV_YTDLP
                if name == "ffmpeg" and RV_FFMPEG:
                    return RV_FFMPEG
                if name in ("python3", "python") and RV_PYTHON:
                    return RV_PYTHON
                return _orig_which(cmd, mode=mode, path=path)
            shutil.which = _patched_which

            def _rewrite_cmd(args):
                if not isinstance(args, (list, tuple)) or not args:
                    return args
                cmd = [str(x) for x in args]
                s0 = cmd[0]
                b0 = os.path.basename(s0)
                if (b0 in ("yt-dlp", "libytdlp.so") or (RV_YTDLP and s0 == RV_YTDLP)) and RV_PYTHON and RV_YTDLP:
                    rest = cmd[1:]
                    if RV_FFMPEG:
                        ff_dir = os.path.dirname(RV_FFMPEG)
                        i = 0
                        while i < len(rest) - 1:
                            if rest[i] == "--ffmpeg-location" and (rest[i + 1] == ff_dir or os.path.isdir(rest[i + 1])):
                                rest[i + 1] = RV_FFMPEG
                            i += 1
                    return [RV_PYTHON, RV_YTDLP, *rest]
                if (b0 in ("ffmpeg", "libffmpeg.so") or (RV_FFMPEG and s0 == RV_FFMPEG)) and RV_FFMPEG:
                    return [RV_FFMPEG, *cmd[1:]]
                if (b0 in ("python3", "python", "libpython.so") or s0 in (RV_PYTHON, sys.executable)) and RV_PYTHON:
                    rest = cmd[1:]
                    if not (rest and os.path.basename(rest[0]) == "_rv_boot.py"):
                        return [RV_PYTHON, RV_BOOT, *rest]
                return cmd

            _OrigPopen = subprocess.Popen
            class _PatchedPopen(_OrigPopen):
                def __init__(self, args, *popenargs, **kwargs):
                    if not kwargs.get("shell", False):
                        args = _rewrite_cmd(args)
                    super().__init__(args, *popenargs, **kwargs)
            subprocess.Popen = _PatchedPopen

            argv = sys.argv[1:]
            unbuffered = False
            while argv and argv[0] in ("-u", "-B", "-E", "-s"):
                flag = argv.pop(0)
                if flag == "-u":
                    unbuffered = True
            if unbuffered:
                try:
                    sys.stdout.reconfigure(line_buffering=True)
                    sys.stderr.reconfigure(line_buffering=True)
                except Exception:
                    pass
            if not argv:
                sys.exit(0)
            if argv[0] == "-c":
                code_str = argv[1] if len(argv) > 1 else ""
                sys.argv = ["-c", *argv[2:]]
                exec(compile(code_str, "<string>", "exec"), {"__name__": "__main__"})
            else:
                script = os.path.abspath(argv[0])
                script_dir = os.path.dirname(script)
                if script_dir not in sys.path:
                    sys.path.insert(0, script_dir)
                sys.argv = [script, *argv[1:]]
                runpy.run_path(script, run_name="__main__")
        """.trimIndent() + "\n"
        bootFile.writeText(code, Charsets.UTF_8)
    }

    private fun findFirstFile(roots: List<File>, predicate: (File) -> Boolean): File? {
        for (root in roots) {
            if (!root.exists()) continue
            if (root.isFile && predicate(root)) return root
            if (root.isDirectory) {
                root.walkTopDown().maxDepth(6).firstOrNull { it.isFile && predicate(it) }?.let { return it }
            }
        }
        return null
    }

    private fun findPythonAndDeps(context: Context): RuntimePaths {
        val nativeDir = File(context.applicationInfo.nativeLibraryDir)
        val noBackupRoot = File(context.noBackupFilesDir, "youtubedl-android")
        val filesRoot = File(context.filesDir, "youtubedl-android")

        // Prefer nativeLibraryDir for executables (required on Android 10+ W^X / SELinux targetSdk >= 29)
        val execRoots = listOf(nativeDir, noBackupRoot, filesRoot)
        val dataRoots = listOf(noBackupRoot, filesRoot, nativeDir)

        val pythonBin = findFirstFile(execRoots) { it.name == "libpython.so" }
            ?: findFirstFile(execRoots) { it.name == "python3" || it.name == "python" }
        val ytdlpBin = findFirstFile(dataRoots) { it.name == "yt-dlp" || it.name == "libytdlp.so" }
        val ffmpegBin = findFirstFile(execRoots) { it.name == "libffmpeg.so" }
            ?: findFirstFile(execRoots) { it.name == "ffmpeg" }

        val pyPkgDir = listOf(
            File(noBackupRoot, "packages/python/usr"),
            File(filesRoot, "packages/python/usr")
        ).firstOrNull { it.exists() }

        val ffPkgLibDir = listOf(
            File(noBackupRoot, "packages/ffmpeg/usr/lib"),
            File(filesRoot, "packages/ffmpeg/usr/lib")
        ).firstOrNull { it.exists() }

        val certFile = listOf(
            File(noBackupRoot, "packages/python/usr/etc/tls/cert.pem"),
            File(filesRoot, "packages/python/usr/etc/tls/cert.pem")
        ).firstOrNull { it.isFile }

        val ldParts = mutableListOf(nativeDir.absolutePath)
        pyPkgDir?.resolve("lib")?.takeIf { it.exists() }?.let { ldParts.add(it.absolutePath) }
        ffPkgLibDir?.let { ldParts.add(it.absolutePath) }

        return RuntimePaths(
            pythonBin = pythonBin,
            pythonHome = pyPkgDir,
            ytdlpBin = ytdlpBin,
            ffmpegBin = ffmpegBin,
            ldLibraryPath = ldParts.distinct().joinToString(":"),
            certFile = certFile
        )
    }

    private fun shQuote(value: String): String = "'" + value.replace("'", "'\\''") + "'"

    fun buildEnv(context: Context): Map<String, String> {
        val paths = findPythonAndDeps(context)
        val tmpDir = File(context.cacheDir, "tmp").apply { mkdirs() }
        val bootFile = File(context.filesDir, "mini-apps/reddit-vault/_rv_boot.py")
        val env = mutableMapOf<String, String>()
        env["HOME"] = context.filesDir.absolutePath
        env["TMPDIR"] = tmpDir.absolutePath
        env["LD_LIBRARY_PATH"] = paths.ldLibraryPath
        env["LANG"] = "C.UTF-8"
        env["PYTHONUTF8"] = "1"
        env["RV_BOOT"] = bootFile.absolutePath
        paths.pythonBin?.let { env["RV_PYTHON"] = it.absolutePath }
        paths.ytdlpBin?.let { env["RV_YTDLP"] = it.absolutePath }
        paths.ffmpegBin?.let { env["RV_FFMPEG"] = it.absolutePath }
        paths.pythonHome?.let { env["PYTHONHOME"] = it.absolutePath }
        paths.certFile?.let { env["SSL_CERT_FILE"] = it.absolutePath }
        env["SSL_CERT_DIR"] = "/system/etc/security/cacerts"
        return env
    }

    fun runShellCommand(context: Context, command: String, timeoutSec: Long = 180): Pair<Int, String> {
        ensureInitialized(context)
        return try {
            // Intercept update-ytdlp to use native youtubedl-android updater
            if (command.contains("engine.py") && command.contains("update-ytdlp")) {
                val status = YoutubeDL.getInstance().updateYoutubeDL(
                    context.applicationContext,
                    YoutubeDL.UpdateChannel.STABLE
                )
                return 0 to """{"ok":true,"ytdlp_version":"${status?.name ?: "updated"}","output":"Updated via embedded engine"}"""
            }

            val env = buildEnv(context)
            val pyExec = env["RV_PYTHON"]
            val bootPath = env["RV_BOOT"]
            val preamble = if (!pyExec.isNullOrEmpty() && !bootPath.isNullOrEmpty()) {
                "python3() { ${shQuote(pyExec)} ${shQuote(bootPath)} \"\$@\"; }; " +
                    "python() { ${shQuote(pyExec)} ${shQuote(bootPath)} \"\$@\"; }; "
            } else {
                ""
            }

            val pb = ProcessBuilder("/system/bin/sh", "-c", preamble + command)
            pb.directory(context.filesDir)
            pb.redirectErrorStream(true)
            pb.environment().putAll(env)
            val proc = pb.start()
            val outBuf = StringBuilder()
            val reader = Thread {
                proc.inputStream.bufferedReader().useLines { lines ->
                    lines.forEach { outBuf.append(it).append('\n') }
                }
            }
            reader.start()
            val finished = proc.waitFor(timeoutSec, TimeUnit.SECONDS)
            if (!finished) {
                proc.destroyForcibly()
                return 124 to (outBuf.toString() + "\nCommand timed out")
            }
            reader.join(3000)
            proc.exitValue() to outBuf.toString()
        } catch (e: Throwable) {
            1 to (e.message ?: e.javaClass.simpleName)
        }
    }

    private data class RuntimePaths(
        val pythonBin: File?,
        val pythonHome: File?,
        val ytdlpBin: File?,
        val ffmpegBin: File?,
        val ldLibraryPath: String,
        val certFile: File?
    )
}
