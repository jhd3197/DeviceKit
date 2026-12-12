"""Lifecycle hooks for devicekit-whatsapp (best-effort; failures are logged and swallowed)."""
import devicekit_sdk

SLUG = "devicekit-whatsapp"
log = devicekit_sdk.logger(SLUG)


def on_install(client):
    log.info(
        "WhatsApp sender installed, in dry run with daily sending off. Next: set WhatsApp Business "
        "up on the phone, fill feed_url/feed_token and recipients, set max_app_version to the "
        "installed build, check GET /ext/devicekit-whatsapp/status and /preview, try "
        "POST /ext/devicekit-whatsapp/send with dry_run, then switch dry_run off and daily_enabled on.")


def on_uninstall(client, purge=False):
    log.info(f"WhatsApp sender uninstalled (purge={purge}).")
