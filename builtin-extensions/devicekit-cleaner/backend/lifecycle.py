"""Lifecycle hooks for devicekit-cleaner (best-effort; failures are logged and swallowed)."""
import devicekit_sdk

SLUG = "devicekit-cleaner"
log = devicekit_sdk.logger(SLUG)


def on_install(client):
    log.info("Cleaner installed. Open the Cleaner page and press Keep on the apps you use before "
             "removing anything. The weekly check is off until you turn it on.")


def on_uninstall(client, purge=False):
    log.info(f"Cleaner uninstalled (purge={purge}). Apps it switched off stay off: turn one back "
             "on with 'adb shell pm enable <package>'.")
