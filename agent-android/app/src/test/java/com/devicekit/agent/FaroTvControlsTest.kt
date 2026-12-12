package com.devicekit.agent

import android.app.Application
import android.view.KeyEvent
import android.view.View
import android.widget.Button
import androidx.appcompat.widget.SwitchCompat
import androidx.fragment.app.FragmentActivity
import com.devicekit.agent.ui.FaroFragment
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [28], qualifiers = "television")
class FaroTvControlsTest {
    @Test
    fun remoteControlsRemainClickableAndFocusableAfterTvStyling() {
        // Stay at STARTED: UI construction is independent of native daemon startup.
        val controller = Robolectric.buildActivity(FragmentActivity::class.java).create().start()
        val activity = controller.get()
        activity.setTheme(R.style.Theme_DeviceKitAgent)
        val fragment = FaroFragment()
        activity.supportFragmentManager.beginTransaction()
            .add(android.R.id.content, fragment).commitNow()
        val root = fragment.requireView()
        listOf(R.id.faroEnableToggle, R.id.faroAllowWriteToggle, R.id.faroAllowExecToggle,
            R.id.faroGrantStorageButton, R.id.faroCancelPairingButton, R.id.faroPairButton).forEach {
            val control = root.findViewById<View>(it)
            assertTrue("Control $it must accept remote focus", control.isFocusable)
            assertTrue("Control $it must accept remote selection", control.isClickable)
            assertNotNull(control.foreground)
            assertTrue(control.minimumHeight >= 52 * activity.resources.displayMetrics.density)
        }
        val toggle = root.findViewById<SwitchCompat>(R.id.faroEnableToggle)
        toggle.setOnCheckedChangeListener(null)
        toggle.requestFocus()
        toggle.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_DPAD_CENTER))
        toggle.dispatchKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_DPAD_CENTER))
        assertTrue("Remote center toggles the switch", toggle.isChecked)
        assertTrue(root.findViewById<Button>(R.id.faroGrantStorageButton).textSize /
            activity.resources.displayMetrics.scaledDensity >= 18f)
        controller.destroy()
    }
}
