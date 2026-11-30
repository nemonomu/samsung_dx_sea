"""Exercise the actual BAT's missing-config path without starting a crawler."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == 'nt', 'BAT requires Windows cmd')
class BatConfigPreflightTests(unittest.TestCase):
    def test_missing_config_keeps_error_visible_and_never_starts_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tv = root / 'walmart' / 'tv'
            venv = tv / '.venv'
            venv.mkdir(parents=True)
            source_venv = Path(sys.executable).resolve().parent.parent
            shutil.copyfile(source_venv / 'pyvenv.cfg', venv / 'pyvenv.cfg')
            junction = subprocess.run(['cmd', '/c', 'mklink', '/J', str(venv / 'Scripts'),
                                       str(source_venv / 'Scripts')], capture_output=True)
            if junction.returncode:
                self.skipTest('cannot create temporary venv junction')
            marker = root / 'python_started'
            (tv / 'wmart_tv_launcher.py').write_text(
                'from pathlib import Path\nPath(' + repr(str(marker)) + ").write_text('started')\n",
                encoding='utf-8')
            shutil.copyfile(Path(__file__).with_name('run_walmart_tv.bat'), tv / 'run_walmart_tv.bat')
            for name in ('walmart_tv_config_check.py', 'walmart-config.example.py'):
                shutil.copyfile(Path(__file__).with_name(name), tv / name)
            env = dict(os.environ)
            env.pop('WALMART_NO_PAUSE', None)
            process = subprocess.Popen(['cmd', '/d', '/c', str(tv / 'run_walmart_tv.bat')],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       env=env)
            time.sleep(0.8)
            waiting = process.poll() is None
            output, _ = process.communicate(input=b'\r\n' if waiting else None, timeout=10)
            self.assertTrue(waiting, 'BAT exited before the user could read its error')
            self.assertEqual(process.returncode, 2)
            self.assertFalse(marker.exists(), 'Python launcher started without configuration')
            self.assertTrue((root / 'config.py').is_file())
            self.assertIn(b'config.py', output)
            self.assertIn(b'Walmart', output)

    def test_missing_example_does_not_create_an_empty_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tv = root / 'walmart' / 'tv'
            tv.mkdir(parents=True)
            shutil.copyfile(Path(__file__).with_name('walmart_tv_config_check.py'), tv / 'walmart_tv_config_check.py')
            result = subprocess.run([sys.executable, str(tv / 'walmart_tv_config_check.py')], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((root / 'config.py').exists())

    def test_existing_config_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tv = root / 'walmart' / 'tv'
            tv.mkdir(parents=True)
            shutil.copyfile(Path(__file__).with_name('walmart_tv_config_check.py'), tv / 'walmart_tv_config_check.py')
            config = root / 'config.py'
            original = b"DB_CONFIG = {'host': 'your-database-host.com'}\n"
            config.write_bytes(original)
            result = subprocess.run([sys.executable, str(tv / 'walmart_tv_config_check.py')], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(config.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
