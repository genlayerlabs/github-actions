import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
# Test modules import helpers first, above an `isort: split`, so the scripts' modules resolve
sys.path.insert(0, str(SCRIPTS))


def load(name: str):
	"""
	Import a script whose file name is not a module name, such as `pr-lint.py`
	"""
	spec = importlib.util.spec_from_file_location(name.replace('-', '_'), SCRIPTS / name)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def run_script(name: str, *args: str, cwd: Path | None = None, env: dict | None = None):
	return subprocess.run(
		[sys.executable, str(SCRIPTS / name), *args],
		check=False,
		capture_output=True,
		text=True,
		cwd=cwd,
		env=env,
	)


def _clean_env() -> dict[str, str]:
	# A hook exports GIT_DIR and friends; with them set, fixtures would write the real repository
	env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
	return env | {
		'GIT_AUTHOR_NAME': 'Test Author',
		'GIT_AUTHOR_EMAIL': 'test@example.com',
		'GIT_COMMITTER_NAME': 'Test Author',
		'GIT_COMMITTER_EMAIL': 'test@example.com',
		'GIT_CONFIG_GLOBAL': '/dev/null',
		'GIT_CONFIG_NOSYSTEM': '1',
	}


class GitTestCase(unittest.TestCase):
	"""
	Each test runs inside a fresh temporary directory with an isolated git environment
	"""

	def setUp(self) -> None:
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.tmp = Path(tmp.name)
		env = mock.patch.dict(os.environ, _clean_env(), clear=True)
		env.start()
		self.addCleanup(env.stop)
		cwd = os.getcwd()
		self.addCleanup(os.chdir, cwd)
		os.chdir(self.tmp)

	def git(self, *args: str, cwd: Path | None = None, input: str | None = None) -> str:
		return subprocess.run(
			['git', '-c', 'commit.gpgsign=false', *args],
			cwd=cwd,
			input=input,
			capture_output=True,
			text=True,
			check=True,
		).stdout.strip()

	def init(self, path: Path) -> Path:
		path.mkdir(parents=True, exist_ok=True)
		self.git('init', '-q', '-b', 'main', cwd=path)
		return path

	def commit(self, message: str, cwd: Path | None = None) -> str:
		self.git('commit', '-q', '--allow-empty', '--cleanup=verbatim', '-F', '-', cwd=cwd, input=message)
		return self.git('rev-parse', 'HEAD', cwd=cwd)
