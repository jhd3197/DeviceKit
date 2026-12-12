package com.devicekit.agent

import android.Manifest
import android.app.Application
import android.os.Environment
import android.content.ActivityNotFoundException
import android.content.ContextWrapper
import android.content.Intent
import android.provider.Settings
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.Implements
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Resetter
import org.robolectric.shadows.ShadowEnvironment

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [28], shadows = [StoragePermissionTest.AllFilesEnvironment::class])
class StoragePermissionTest {
    @Test
    fun legacyStorageRequiresReadAndWriteGrants() {
        val app = RuntimeEnvironment.getApplication()
        val shadow = shadowOf(app)
        shadow.denyPermissions(Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.WRITE_EXTERNAL_STORAGE)
        assertFalse(StoragePermission.isGranted(app))
        shadow.grantPermissions(Manifest.permission.READ_EXTERNAL_STORAGE)
        assertFalse(StoragePermission.isGranted(app))
        shadow.grantPermissions(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        assertTrue(StoragePermission.isGranted(app))
        shadow.denyPermissions(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        assertFalse(StoragePermission.isGranted(app))
    }

    @Test
    @Config(sdk = [30])
    fun android11RequiresAllFilesAccessEvenWithLegacyGrants() {
        val app = RuntimeEnvironment.getApplication()
        shadowOf(app).grantPermissions(Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.WRITE_EXTERNAL_STORAGE)
        AllFilesEnvironment.granted = false
        assertFalse(StoragePermission.isGranted(app))
        AllFilesEnvironment.granted = true
        assertTrue(StoragePermission.isGranted(app))
    }

    @Test
    @Config(sdk = [30])
    fun missingOemAllFilesScreensFallBackToAppSettings() {
        val context = SettingsContext(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
        assertTrue(StoragePermission.openSettings(context))
        assertEquals(listOf(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
            Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION,
            Settings.ACTION_APPLICATION_DETAILS_SETTINGS), context.attempts.map { it.action })
        assertEquals("package:${context.packageName}", context.attempts.last().data.toString())
    }

    @Test
    @Config(sdk = [30])
    fun deniedOemScreensFallBackToGeneralSettings() {
        val context = SettingsContext(Settings.ACTION_SETTINGS, securityDenied = true)
        assertTrue(StoragePermission.openSettings(context))
        assertEquals(Settings.ACTION_SETTINGS, context.attempts.last().action)
        assertEquals(4, context.attempts.size)
    }

    @Test
    @Config(sdk = [30])
    fun noSettingsActivityDoesNotCrashOrClaimPermission() {
        val context = SettingsContext(null)
        AllFilesEnvironment.granted = false
        assertFalse(StoragePermission.openSettings(context))
        assertFalse(StoragePermission.isGranted(context))
        assertEquals(4, context.attempts.size)
    }

    @Test
    fun legacySettingsNeverLaunchAndroid11Actions() {
        val context = SettingsContext(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
        assertTrue(StoragePermission.openSettings(context))
        assertEquals(listOf(Settings.ACTION_APPLICATION_DETAILS_SETTINGS), context.attempts.map { it.action })
    }

    // Robolectric 4.13 does not shadow this API; model the OS special-access
    // result while testing that our app selects it instead of legacy grants.
    @Implements(Environment::class)
    class AllFilesEnvironment : ShadowEnvironment() {
        companion object {
            var granted = false
            @JvmStatic @Implementation(minSdk = 30)
            fun isExternalStorageManager(): Boolean = granted
            @JvmStatic @Resetter
            fun resetAllFilesAccess() { granted = false }
        }
    }
    private class SettingsContext(val availableAction: String?, val securityDenied: Boolean = false) :
        ContextWrapper(RuntimeEnvironment.getApplication()) {
        val attempts = mutableListOf<Intent>()
        override fun startActivity(intent: Intent) {
            attempts += intent
            if (intent.action != availableAction) {
                if (securityDenied) throw SecurityException("OEM settings restricted")
                throw ActivityNotFoundException("OEM settings unavailable")
            }
        }
    }
}
