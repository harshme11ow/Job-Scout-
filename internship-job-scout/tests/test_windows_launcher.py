import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows batch launcher")
class WindowsLauncherTests(unittest.TestCase):
    def run_launcher(self, python_on_path):
        system_dir = Path(os.environ["SystemRoot"]) / "System32"
        search_path = [system_dir]
        if python_on_path:
            search_path.append(Path(sys.executable).parent)
        env = {**os.environ, "PATH": os.pathsep.join(map(str, search_path))}

        with tempfile.TemporaryDirectory(prefix="scout launcher ") as temp:
            project = Path(temp) / "project folder"
            project.mkdir()
            launcher = Path(__file__).resolve().parents[1] / "START_SCOUT_WINDOWS.bat"
            shutil.copy(launcher, project)
            (project / "job_scout.py").write_text(
                "import sys\nprint('Job Scout arguments:', *sys.argv[1:])\n",
                encoding="utf-8",
            )
            return subprocess.run(
                [str(system_dir / "cmd.exe"), "/d", "/c", "START_SCOUT_WINDOWS.bat"],
                cwd=project,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )

    def test_launches_dashboard_with_python_on_path(self):
        result = self.run_launcher(python_on_path=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Job Scout arguments: dashboard --live --open", result.stdout)

    def test_explains_missing_python(self):
        result = self.run_launcher(python_on_path=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not find a working Python 3.11 or newer", result.stdout)
