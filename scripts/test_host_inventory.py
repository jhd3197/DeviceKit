"""Verify exact host release inventories and upgrade compatibility with previous Python caches."""
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from build_client_kit import export
from host_bundle import MANIFEST, canonical, digest, validate_manifest, verify_installed


class InstalledInventoryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.root = self.home / "release"
        names = ["backend/config.py", "backend/managed_host.py", "backend/requirements.txt", "frontend/dist/index.html",
                 "devicekit_host.py", "host_bundle.py", "DeviceKit.cmd", "runtime/Lib/enum.py"]
        files = {}
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = name.encode()
            path.write_bytes(data)
            files[name] = digest(data)
        self.manifest = {"format":1, "version":"1.1.0-test", "files":files}
        self.release = digest(canonical(self.manifest))
        self.manifest["release"] = self.release
        (self.root / MANIFEST).write_bytes(canonical(self.manifest))

    def verify(self):
        verify_installed(self.root, self.release, self.home / "old-bytecode")

    def test_preserves_old_interpreter_cache_outside_the_release(self):
        cache = self.root / "runtime/Lib/__pycache__/enum.cpython-311.pyc"
        cache.parent.mkdir()
        cache.write_bytes(b"old cache")
        self.verify()
        self.assertFalse(cache.parent.exists())
        kept, = (self.home / "old-bytecode").rglob("*.pyc")
        self.assertEqual(kept.read_bytes(), b"old cache")
        self.verify()

    def test_refuses_an_unknown_file_even_when_known_files_match(self):
        extra = self.root / "backend/extra.txt"
        extra.write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "unlisted"):
            self.verify()
        self.assertTrue(extra.exists())

    def test_rejects_changed_manifest_pin_missing_bytes_and_modified_bytes(self):
        with self.assertRaisesRegex(ValueError, "reviewed version"):
            verify_installed(self.root, "0"*64, self.home/"old-bytecode")
        path = self.root/"backend/config.py"
        path.write_text("modified")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.verify()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            self.verify()

    def test_rejects_conflicting_windows_directory_names(self):
        for name in ("BACKEND", "Backend/example.txt", "devicekit_host.py/extra.txt", "HOST-RELEASE.JSON"):
            data = json.loads(canonical(self.manifest))
            data["files"][name] = digest(b"")
            del data["release"]
            data["release"] = digest(canonical(data))
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "conflict"):
                validate_manifest(data)


class ClientExportTests(unittest.TestCase):
    def test_rejects_ambiguous_gateway_profile_before_examining_the_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with zipfile.ZipFile(root / "public.zip", "w") as archive:
                archive.writestr("server.json", '{"host":"127.0.0.1","host":"192.168.1.2","port":7320,"certificate":""}')
            with self.assertRaisesRegex(ValueError, "duplicate field"):
                export(root, root / "public.zip", root / "client.zip")
            self.assertFalse((root / "client.zip").exists())

    def test_refuses_private_material_or_a_public_route_before_writing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "client.zip"
            profile = {"host":"127.0.0.1", "port":7320, "certificate":"-----BEGIN PRIVATE KEY-----"}
            for supplied in (profile, {**profile, "host":"203.0.113.45"}, {**profile, "client_secret":"test-only"}):
                with zipfile.ZipFile(root / "public.zip", "w") as z:
                    z.writestr("server.json", json.dumps(supplied))
                with self.subTest(fields=sorted(supplied)), self.assertRaises(ValueError):
                    export(root, root / "public.zip", output)
                self.assertFalse(output.exists())

    def test_keeps_an_existing_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "client.zip"
            output.write_bytes(b"existing export")
            with self.assertRaisesRegex(ValueError, "new output"):
                export(root, root / "public.zip", output)
            self.assertEqual(output.read_bytes(), b"existing export")


if __name__ == "__main__":
    unittest.main()
