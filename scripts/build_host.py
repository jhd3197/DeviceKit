"""Build a portable DeviceKit host release from reviewed source and a compiled dashboard."""
import argparse
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from host_bundle import MANIFEST, canonical, digest, file_digest, safe_name, verify_archive

ROOT = Path(__file__).resolve().parents[1]
BACKEND_FILES = {"config.py", "managed_host.py", "serve.py", "template_host.py", "template_policy.py",
                 "alembic.ini", "requirements.txt"}
BACKEND_PACKAGES = {"devicekit", "devicekit_sdk", "alembic"}
LAUNCHER = {"devicekit_host.py", "host_bundle.py", "host_driver_check.py", "host_autostart.py", "host_templates.py",
            "usb_pair.py", "DeviceKit.cmd"}


def source_paths():
    paths = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT)
    for name in sorted(set(paths.decode("utf-8").split("\0")) - {""}):
        path = ROOT / name
        if not path.is_file():
            continue
        parts = Path(name).parts
        if parts[0] == "scripts" and len(parts) == 2 and parts[1] in LAUNCHER:
            yield parts[1], path
        elif name in {"LICENSE", "scripts/devicekit_remote.py", "scripts/DeviceKitClient.cmd"}:
            yield name, path
        elif name in {"docs/windows-host.md","docs/phone-tasks.md","docs/remote-templates.md"}:
            yield name, path
        elif parts[0] == "backend":
            if parts[1] in BACKEND_FILES and len(parts) == 2:
                yield name, path
            elif (parts[1] in BACKEND_PACKAGES and path.suffix in {".py", ".json", ".ini", ".mako"}
                  and (not name.startswith("backend/devicekit/extensions/") or name.endswith("extensions/__init__.py"))):
                yield name, path
        elif parts[0] == "builtin-extensions" and path.suffix in {".py", ".json", ".md", ".js", ".jsx", ".css"}:
            yield name, path
        elif parts[0] == "examples" and parts[1] in {"automations", "sources", "template-packages"} and path.suffix == ".json":
            yield name, path


def version_from_source():
    tree = ast.parse((ROOT / "backend/devicekit/__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "__version__":
            return ast.literal_eval(node.value)
    raise ValueError("DeviceKit version is missing.")


def runtime_files(runtime):
    allowed = {"python.exe", "pythonw.exe", "python311.dll", "python3.dll", "LICENSE.txt"}
    if not all((runtime / name).is_file() for name in allowed):
        raise ValueError("Select a complete Windows CPython 3.11 installation with its license.")
    for path in sorted(runtime.iterdir()):
        if path.name in allowed or (path.name.startswith("vcruntime") and path.suffix == ".dll"):
            yield "runtime/" + path.name, path
    for path in (runtime / "DLLs").iterdir():
        if path.suffix in {".dll", ".pyd", ".txt"}:
            yield "runtime/DLLs/" + path.name, path
    lib = runtime / "Lib"
    for root in lib.iterdir():
        if root.stem not in sys.stdlib_module_names or root.stem in {"idlelib", "tkinter", "turtle", "turtledemo"}:
            continue
        for path in root.rglob("*") if root.is_dir() else [root]:
            relative = path.relative_to(lib)
            if any(part in {"__pycache__", "test", "tests"} for part in relative.parts):
                continue
            include = path.suffix.lower() in {".py", ".txt", ".cfg", ".pickle", ".pem"}
            if relative.parts[:2] == ("venv", "scripts"):
                include = path.suffix.lower() in {".bat", ".ps1", ".exe", ""}
            if relative.parts[:2] == ("ensurepip", "_bundled"):
                include = path.suffix.lower() == ".whl"
            if path.is_file() and include:
                yield "runtime/Lib/" + relative.as_posix(), path


def build_windows_launcher(target):
    """Compile a deterministic GUI executable against Windows' built-in .NET Framework."""
    if target.exists():
        raise FileExistsError(target)
    sdks = subprocess.check_output(["dotnet", "--list-sdks"], text=True).splitlines()
    if not sdks:
        raise ValueError("Install the .NET SDK to package the Windows launcher.")
    version, folder = sdks[-1].split(" [", 1)
    compiler = Path(folder.rstrip("]")) / version / "Roslyn/bincore/csc.dll"
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework/v4.0.30319"
    references = ["mscorlib", "System", "System.Windows.Forms", "System.Drawing"]
    subprocess.run(["dotnet", str(compiler), "/nologo", "/noconfig", "/nostdlib", "/deterministic",
                    "/target:winexe", "/optimize+", "/out:" + str(target),
                    *["/reference:" + str(framework / (name + ".dll")) for name in references],
                    str(ROOT / "scripts/DeviceKit.cs")], check=True)


def build(output, dashboard, version, wheels=None, agent_apk=None, runtime=None, reader_apk=None):
    paths = dict(source_paths())
    if runtime:
        if not wheels:
            raise ValueError("A self-contained release needs the Windows Python wheelhouse.")
        paths.update(runtime_files(runtime.resolve(strict=True)))
        launcher = output.with_name("DeviceKit.exe")
        build_windows_launcher(launcher)
        paths["DeviceKit.exe"] = launcher
    if agent_apk:
        paths["android/devicekit-agent.apk"] = agent_apk.resolve(strict=True)
    if reader_apk:
        paths["android/devicekit-reader.apk"] = reader_apk.resolve(strict=True)
    for path in dashboard.rglob("*"):
        if path.is_file() and (path.name == "manifest.json" or path.suffix.lower() in {
                ".html", ".js", ".css", ".png", ".svg", ".ico", ".woff2", ".jpg", ".webp"}):
            paths["frontend/dist/" + path.relative_to(dashboard).as_posix()] = path
    if wheels:
        wheel_files = sorted(wheels.glob("*.whl"))
        if not wheel_files:
            raise ValueError("No Python wheels were found in the selected wheelhouse.")
        paths.update({"wheels/" + p.name: p for p in wheel_files})
    for name, path in paths.items():
        safe_name(name)
        if path.is_symlink() or path.resolve() != path.absolute():
            raise ValueError(f"Release input must be a regular file: {name}")
    data = {"format": 1, "version": version, "files": {name: file_digest(p) for name, p in paths.items()}}
    data["release"] = digest(canonical(data))
    with zipfile.ZipFile(output, "x") as archive:
        for name in sorted({*paths, MANIFEST}):
            content = canonical(data) if name == MANIFEST else paths[name].read_bytes()
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=zipfile.ZIP_STORED if name.endswith(".whl") else zipfile.ZIP_DEFLATED)
    verify_archive(output)
    return data


def transfer_zip(folder, target):
    """Package the complete extracted launcher and verified host bundle for one Windows download."""
    with zipfile.ZipFile(target, "x") as archive:
        for source in sorted(path for path in folder.rglob("*") if path.is_file()):
            name = source.relative_to(folder).as_posix()
            safe_name(name)
            member = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            member.external_attr = 0o100644 << 16
            member.compress_type = zipfile.ZIP_STORED if name.endswith(".zip") else zipfile.ZIP_DEFLATED
            with archive.open(member, "w") as packed, source.open("rb") as raw:
                shutil.copyfileobj(raw, packed, length=1024 * 1024)
    with zipfile.ZipFile(target) as archive:
        damaged = archive.testzip()
        if damaged:
            raise ValueError(f"Could not verify {damaged} in the Windows distribution.")
    return file_digest(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New distribution directory")
    parser.add_argument("--zip", action="store_true", help="Also create a transferable ZIP and SHA-256 beside the directory")
    parser.add_argument("--dashboard", type=Path, default=ROOT / "frontend/dist")
    parser.add_argument("--wheelhouse", type=Path, help="Include tested Windows Python 3.11 wheels for offline installation")
    parser.add_argument("--version", default=version_from_source())
    parser.add_argument("--agent-apk", type=Path, help="Include the full Android agent for optional USB pairing")
    parser.add_argument("--reader-apk", type=Path, help="Include the owned Reader sample for an optional phone trial")
    parser.add_argument("--runtime", type=Path, help="Include the standard library and interpreter from a trusted Windows CPython 3.11 distribution")
    args = parser.parse_args()
    output = args.output.resolve()
    download = output.with_name(output.name + ".zip")
    checksum_file = download.with_name(download.name + ".sha256")
    if output.exists() or (args.zip and (download.exists() or checksum_file.exists())):
        parser.error("Choose a new output name for the distribution and its downloads.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        staging = Path(tmp) / "distribution"
        staging.mkdir()
        archive = staging / "DeviceKitHost.zip"
        data = build(archive, args.dashboard.resolve(), args.version, args.wheelhouse, args.agent_apk, args.runtime, args.reader_apk)
        if args.runtime:
            # Bootstrap without asking the operator to install Python. The same bytes in
            # the verified archive become the installed runtime and create its private venv.
            with zipfile.ZipFile(archive) as release:
                for name in data["files"]:
                    if name.startswith("runtime/"):
                        release.extract(name, staging)
        for name in LAUNCHER:
            shutil.copyfile(ROOT / "scripts" / name, staging / name)
        shutil.copyfile(ROOT / "docs/windows-quickstart.txt", staging / "Start here.txt")
        shutil.copyfile(ROOT / "LICENSE", staging / "LICENSE")
        (staging / "docs").mkdir()
        for name in ("windows-host.md","phone-tasks.md","remote-templates.md"):
            shutil.copyfile(ROOT / "docs" / name, staging / "docs" / name)
        checksum = file_digest(archive)
        (staging / "DeviceKitHost.sha256").write_text(checksum + "\n", encoding="ascii")
        result = {"version":data["version"], "release":data["release"], "archive_sha256":checksum,
                  "files":len(data["files"])}
        if args.zip:
            packed = Path(tmp)/"download.zip"
            fingerprint = transfer_zip(staging, packed)
            sums = Path(tmp)/"download.sha256"
            # Some sha256sum implementations treat a trailing CR as part of the filename.
            sums.write_text(f"{fingerprint}  {download.name}\n", encoding="utf-8", newline="\n")
            packed.rename(download)
            sums.rename(checksum_file)
            result.update(distribution=str(download), distribution_sha256=fingerprint)
        staging.rename(output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
