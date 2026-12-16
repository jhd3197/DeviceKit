"""Install only the sample APK shipped inside this managed host's reviewed release."""
import hashlib
import json
from pathlib import Path
import re

from devicekit.services import phone_readiness, workflow_screen

PACKAGE = "org.devicekit.reader"
APK = "android/devicekit-reader.apk"


def install(client, release_dir, release_id, data):
    if (not isinstance(data, dict) or set(data) != {"device"} or not isinstance(data["device"], str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", data["device"])):
        raise ValueError("Select an authorized phone with --device SERIAL.")
    root = Path(release_dir)
    manifest = json.loads((root / "host-release.json").read_text(encoding="utf-8"))
    artifact = root / APK
    identity = manifest.pop("release", None)
    pinned = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if identity != release_id or pinned != release_id or not artifact.is_file() or artifact.is_symlink():
        raise ValueError("This verified host release does not include a Reader sample APK.")
    with artifact.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != manifest["files"].get(APK):
            raise ValueError("The bundled Reader APK changed. Restore the reviewed release.")
    device = data["device"]
    if device not in client.get_connected_devices():
        raise ValueError("Connect and authorize the selected Android phone.")
    try:
        with workflow_screen.external_screen(client, device) as verify:
            connection = client.screen_connection(device)
            ready = phone_readiness.inspect(client, device, connection)
            if not ready["ready"]:
                raise ValueError(" ".join(ready["blockers"]))
            verify()
            user = ready["android_user"]
            result = client.run_adb_command(["-t", str(connection[1]), "install", "--user", str(user), "-r", str(artifact)])
            verify()
            if "Success" not in result.splitlines():
                raise ValueError("Android did not confirm installation. Check the selected phone and installed Reader signing key.")
            after = phone_readiness.inspect(client, device, connection, [PACKAGE])
            if ((after["android_user"], after["user_serial"]) != (user, ready["user_serial"]) or
                    not after["ready"] or after["packages"].get(PACKAGE) is None):
                raise ValueError("Reader installation could not be verified on the selected Android profile.")
            return {"device": device, "package": PACKAGE, "version_code": after["packages"][PACKAGE],
                    "android_user": user, "user_serial": ready["user_serial"]}
    except workflow_screen.ScreenUnavailable as exc:
        raise ValueError(str(exc)) from None
