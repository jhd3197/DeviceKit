package com.devicekit.agent

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.Settings
import android.widget.Toast
import androidx.core.content.ContextCompat
import androidx.fragment.app.Fragment

/** Direct shared-storage access for the embedded daemon and local file browser. */
object StoragePermission {
    const val REQUEST_CODE = 4101
    private val legacyPermissions = arrayOf(
        Manifest.permission.READ_EXTERNAL_STORAGE,
        Manifest.permission.WRITE_EXTERNAL_STORAGE,
    )

    fun isGranted(context: Context): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            legacyPermissions.all {
                ContextCompat.checkSelfPermission(context, it) == PackageManager.PERMISSION_GRANTED
            }
        }

    @Suppress("DEPRECATION")
    fun request(fragment: Fragment) {
        val context = fragment.requireContext()
        if (isGranted(context)) return
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            val prefs = context.getSharedPreferences("storage_permission", Context.MODE_PRIVATE)
            val missing = legacyPermissions.filter {
                ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED
            }
            val permanentlyDenied = prefs.getBoolean("requested", false) &&
                missing.any { !fragment.shouldShowRequestPermissionRationale(it) }
            if (!permanentlyDenied) {
                prefs.edit().putBoolean("requested", true).apply()
                fragment.requestPermissions(missing.toTypedArray(), REQUEST_CODE)
                return
            }
        }
        openSettings(context)
    }

    /** Some Fire OS builds omit Android's dedicated all-files settings screens. */
    internal fun openSettings(context: Context): Boolean {
        val appUri = Uri.parse("package:${context.packageName}")
        val intents = mutableListOf<Intent>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            intents += Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, appUri)
            intents += Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)
        }
        intents += Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, appUri)
        intents += Intent(Settings.ACTION_SETTINGS)
        for (intent in intents) {
            try {
                context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                Toast.makeText(context, "Allow file/storage access for this app, then return to Faro.", Toast.LENGTH_LONG).show()
                return true
            } catch (_: ActivityNotFoundException) {
                // Try the next screen; never assume OEM settings activities exist.
            } catch (_: SecurityException) {
                // Some OEM settings activities are not exported.
            }
        }
        Toast.makeText(context, "Open your device Settings > Applications and allow storage access for this app.", Toast.LENGTH_LONG).show()
        return false
    }
}
