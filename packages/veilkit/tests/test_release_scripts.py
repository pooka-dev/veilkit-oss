import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


RELEASE_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "release"


class ReleaseScriptTests(unittest.TestCase):
    def test_version_order_and_explicit_downgrade(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        script = root / "scripts" / "release" / "bump_version.py"
        script.parent.mkdir(parents=True)
        shutil.copyfile(RELEASE_SCRIPTS / script.name, script)
        targets = [
            ("packages/veilkit/pyproject.toml", "project", "veilkit"),
            ("uv.lock", "[package]", "veilkit"),
        ]
        for crate in ("formats", "xlsx"):
            name = f"veilkit-native-{crate}"
            targets.extend(
                (f"native/{crate}/{file}", table, name)
                for file, table in (
                    ("pyproject.toml", "project"),
                    ("Cargo.toml", "package"),
                    ("Cargo.lock", "[package]"),
                )
            )
        for path, table, name in targets:
            path = root / path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'[{table}]\nname = "{name}"\nversion = "1.2.3"\n', encoding="utf-8")

        def run(version, *flags):
            return subprocess.run(
                [sys.executable, script, "--dry-run", version, *flags],
                capture_output=True, check=False, text=True,
            )

        for lower in ("1.2.2", "1.2.3rc10"):
            with self.subTest(lower=lower):
                rejected = run(lower)
                self.assertEqual(rejected.returncode, 2)
                self.assertEqual(rejected.stdout, "")
                self.assertIn("--allow-downgrade", rejected.stderr)
        allowed = run("1.2.3rc10", "--allow-downgrade")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(allowed.stdout.count('+version = "1.2.3rc10"'), 4)
        self.assertEqual(allowed.stdout.count('+version = "1.2.3-rc.10"'), 4)
        same = run("1.2.3")
        self.assertEqual((same.returncode, same.stdout), (0, ""))

        project = root / "packages/veilkit/pyproject.toml"
        project.write_text('[project]\nname = "veilkit"\nversion = "1.2.3rc2"\n', encoding="utf-8")
        for higher in ("1.2.3rc10", "1.2.3", "1.10.0rc1"):
            with self.subTest(higher=higher):
                result = run(higher)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'+version = "{higher}"', result.stdout)

    def test_normalization_requires_epoch(self):
        env = os.environ.copy()
        env.pop("SOURCE_DATE_EPOCH", None)
        result = subprocess.run(
            [sys.executable, RELEASE_SCRIPTS / "normalize_sdist.py", "unused.tar.gz"],
            env=env, capture_output=True, check=False, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Set SOURCE_DATE_EPOCH to an integer timestamp", result.stderr)
