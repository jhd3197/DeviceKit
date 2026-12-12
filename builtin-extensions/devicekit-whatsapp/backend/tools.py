"""AI tools for devicekit-whatsapp, bound namespaced ``devicekit_whatsapp__*``. ``send`` is a write
tool, so the confirmation gate (plan 13) asks a human before every message; ``preview`` and
``status`` only read.

Also registers the catalog event the daily job raises when a send fails or cannot be confirmed.
Registration happens during activation, so it is torn down on disable/uninstall.
"""
import devicekit_sdk

from . import daily, driver

SLUG = "devicekit-whatsapp"


def register(ai):
    devicekit_sdk.notify.register_event(
        daily.FAILED_EVENT,
        "WhatsApp {status}: {target}",
        severity="error", category="automation",
        body="{detail}", deep_link="")

    @ai.tool
    def send(to: str, text: str, device_id: str = "") -> str:
        """Send a WhatsApp message from this device to a phone number (country code first).
        Follows the extension's dry-run setting."""
        r = driver.send_direct(device_id, to, text)
        return f"{'Dry run' if r['dry_run'] else 'Sent'} to +{r['phone']} (v{r['version']})"

    @ai.tool(is_write=False)
    def preview(post_key: str = "", device_id: str = "") -> str:
        """Show the text today's daily WhatsApp message would contain, from the feed."""
        post = driver.pick_post(driver.fetch_feed(), post_key or None)
        state = "available" if post.get("available") else f"not available ({post.get('reason')})"
        return f"[{post.get('key')}: {state}]\n{post.get('text') or ''}"

    @ai.tool(is_write=False)
    def status(device_id: str = "") -> str:
        """Report this device's WhatsApp version and whether the driver can send from it."""
        return str(driver.status(device_id or None))
