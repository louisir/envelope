"""Run the private portable-backup decoder in an unmounted Flutter test."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def run():
    cli = argparse.ArgumentParser()
    cli.add_argument("exchange", type=Path, help="Exchange directory printed by --verify-portable")
    cli.add_argument("ffi", type=Path)
    args = cli.parse_args()
    exchange = args.exchange.resolve(strict=True)
    ffi = args.ffi.resolve(strict=True)
    if not (exchange.name == "exchange" and exchange.parent.name.startswith("Envelope-Portable-")
            and ffi.is_file() and ffi.name == "envelope_ffi.dll"):
        raise ValueError("lab artifacts required")
    src = ROOT / "apps/envelope_app"
    flutter = ROOT / ".build/toolchains/flutter/bin/flutter.bat"
    env = dict(os.environ, ENVELOPE_PORTABLE_TEST_DIR=str(exchange),
               ENVELOPE_HA_FFI_LIBRARY=str(ffi), FLUTTER_SUPPRESS_ANALYTICS="true")
    for name in ("v1", "v2", "unknown-1", "unknown-2", "expected"):
        print(name, hashlib.sha256((exchange / (name + ".json")).read_bytes()).hexdigest(), flush=True)
    with tempfile.TemporaryDirectory(prefix="Envelope-Portable-Read-") as scratch:
        work = Path(scratch)
        for directory in ("assets", "lib"):
            shutil.copytree(src / directory, work / directory)
        for name in ("pubspec.lock", "pubspec.yaml"):
            shutil.copyfile(src / name, work / name)
        with (work / "lib/main.dart").open("ab") as out:
            out.write(b"\n" + (HERE / "portable_probe.dart").read_bytes())
        (work / "test").mkdir()
        shutil.copyfile(HERE / "portable_read.dart", work / "test/portable_read_test.dart")
        for command in (["pub", "get", "--offline"], ["test", "--no-pub", "-r", "expanded",
                                                     "test/portable_read_test.dart"]):
            result = subprocess.run([str(flutter), "--no-version-check", *command], cwd=work,
                                    env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output = result.stdout.decode("utf-8", errors="replace")
            print(output, flush=True)
            result.check_returncode()
            if command[0] == "test" and "+2: All tests passed!" not in output:
                raise RuntimeError("missing decoder assertions")


if __name__ == "__main__":
    run()
