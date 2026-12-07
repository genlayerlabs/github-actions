import contextlib
import io
import os
import subprocess
import unittest
from pathlib import Path
from typing import ClassVar

from helpers import GitTestCase, load, run_script

rm = load('resolve-main.py')


class LatestLineTest(unittest.TestCase):
	# Node's resolve-source.sh cases
	CASES: ClassVar[list[tuple[str | None, list[str]]]] = [
		('v0.6-dev', ['main', 'v0.5', 'v0.6', 'v0.6-dev']),
		('v0.6.2-dev', ['main', 'v0.6', 'v0.6.2-dev', 'v0.6-hotfix']),
		('v0.6', ['main', 'v0.5', 'v0.6']),
		('v0.7-dev', ['v0.6', 'v0.7-dev']),
		('v0.7', ['v0.6', 'v0.6-dev', 'v0.7']),
		('v0.7-dev', ['v0.6', 'v0.6-dev', 'v0.7', 'v0.7-dev']),
		('v0.10', ['v0.9', 'v0.9-dev', 'v0.10']),
		('v1.0-dev', ['v0.12', 'v0.12-dev', 'v1.0-dev']),
		('v0.6.1-dev', ['v0.6', 'v0.6-dev', 'v0.6.1-dev']),
		('v0.6.1', ['v0.6', 'v0.6-dev', 'v0.6.1']),
		('v0.6.0', ['v0.6-dev', 'v0.6.0']),
		('v0.6', ['main', 'release/v0.7.0', 'feat/v0.9', 'v0.6', 'v0.8-rc', 'v0.9-development', 'xv0.9', 'v0.9x']),
		(None, ['main', 'feat/x', 'release/v0.7.0']),
	]

	def test_cases(self):
		for expected, branches in self.CASES:
			with self.subTest(branches):
				self.assertEqual(rm.latest_line(branches), expected)


class LatestDevTest(unittest.TestCase):
	def test_cases(self):
		for expected, branches in [
			('v0.10-dev', ['v0.9-dev', 'v0.10-dev', 'v0.11']),
			('v0.6.1-dev', ['v0.6-dev', 'v0.6.1-dev']),
			('v1.0-dev', ['v0.20-dev', 'v1.0-dev']),
			(None, ['main', 'v0.6', 'v0.7-development']),
		]:
			with self.subTest(branches):
				self.assertEqual(rm.latest_dev(branches), expected)


class ActiveBranchTest(unittest.TestCase):
	def test_valid(self):
		self.assertEqual(rm.active_branch(' v0.20-dev\n', 'F'), 'v0.20-dev')

	def test_invalid(self):
		for content in ['main', '', 'feat/x', 'v0.6-dev\nv0.7-dev', 'vx']:
			with self.subTest(content), self.assertRaises(rm.ResolveError):
				rm.active_branch(content, 'F')


class ForwardTest(GitTestCase):
	def setUp(self):
		super().setUp()
		self.remote = self.tmp / 'remote.git'
		self.git('init', '-q', '--bare', str(self.remote))
		self.clone = self.init(self.tmp / 'clone')
		self.git('remote', 'add', 'origin', str(self.remote), cwd=self.clone)

	def commit_on(self, branch: str, message: str, start: str | None = None) -> str:
		if self.head_of(branch, self.clone):
			self.git('checkout', '-q', branch, cwd=self.clone)
		elif start:
			self.git('checkout', '-q', '-b', branch, start, cwd=self.clone)
		else:
			self.git('checkout', '-q', '--orphan', branch, cwd=self.clone)
		sha = self.commit(message, cwd=self.clone)
		self.git('push', '-q', 'origin', branch, cwd=self.clone)
		return sha

	@staticmethod
	def head_of(branch: str, repo: Path) -> str | None:
		r = subprocess.run(
			['git', 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}'],
			check=False,
			cwd=repo,
			capture_output=True,
			text=True,
		)
		return r.stdout.strip() or None

	def remote_head(self, branch: str) -> str | None:
		return self.head_of(branch, self.remote)

	def run_forward(self, strategy='latest-line', *flags):
		return run_script('resolve-main.py', '--strategy', strategy, '--forward', *flags, cwd=self.clone)

	def test_sequence(self):
		self.commit_on('v0.6', 'release 1')
		r = self.run_forward()
		self.assertEqual((r.returncode, r.stdout.strip()), (0, 'v0.6'), r.stderr)
		self.assertIn('does not exist: plain push', r.stderr)
		self.assertEqual(self.remote_head('main'), self.remote_head('v0.6'))

		self.commit_on('v0.6-dev', 'work 1', 'v0.6')
		r = self.run_forward()
		self.assertIn('fast-forward', r.stderr)
		self.assertEqual(self.remote_head('main'), self.remote_head('v0.6-dev'))

		r = self.run_forward()
		self.assertIn('nothing to do', r.stderr)

		self.commit_on('v0.6', 'squash of work 1')
		r = self.run_forward()
		self.assertIn('nothing to do', r.stderr)

		self.git('push', '-q', 'origin', '--delete', 'v0.6-dev', cwd=self.clone)
		r = self.run_forward()
		self.assertEqual(r.returncode, 1)
		self.assertIn('refusing a forced update', r.stderr)
		self.assertNotEqual(self.remote_head('main'), self.remote_head('v0.6'))

		r = self.run_forward('latest-line', '--allow-force', '--dry-run')
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn('dry run', r.stderr)
		self.assertNotEqual(self.remote_head('main'), self.remote_head('v0.6'))

		r = self.run_forward('latest-line', '--allow-force')
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertIn('FORCED push', r.stderr)
		self.assertEqual(self.remote_head('main'), self.remote_head('v0.6'))

	def test_lease_protects_a_concurrent_writer(self):
		self.commit_on('v0.6', 'release 1')
		self.commit_on('v0.6-dev', 'work 1', 'v0.6')
		self.run_forward()
		self.commit_on('v0.6', 'squash')
		self.git('push', '-q', 'origin', '--delete', 'v0.6-dev', cwd=self.clone)
		stale = {'v0.6': self.remote_head('v0.6'), 'main': self.remote_head('main')}
		other = self.commit_on('other', 'another writer')
		self.git('update-ref', 'refs/heads/main', other, cwd=self.remote)
		os.chdir(self.clone)
		with self.assertRaises(rm.ResolveError), contextlib.redirect_stderr(io.StringIO()):
			rm.forward('origin', 'v0.6', stale, allow_force=True, dry_run=False)
		self.assertEqual(self.remote_head('main'), other)

	def test_active_file(self):
		self.commit_on('v0.20-dev', 'work')
		self.git('checkout', '-q', '--orphan', 'main', cwd=self.clone)
		(self.clone / 'support/ci').mkdir(parents=True)
		(self.clone / 'support/ci/ACTIVE_DEV_BRANCH').write_text('v0.20-dev\n')
		self.git('add', '.', cwd=self.clone)
		self.commit('chore: main', cwd=self.clone)
		self.git('push', '-q', 'origin', 'main', cwd=self.clone)
		r = run_script('resolve-main.py', '--strategy', 'active-file', cwd=self.clone)
		self.assertEqual((r.returncode, r.stdout.strip()), (0, 'v0.20-dev'), r.stderr)

		(self.clone / 'support/ci/ACTIVE_DEV_BRANCH').write_text('v0.21-dev\n')
		self.git('commit', '-q', '-am', 'chore: next', cwd=self.clone)
		self.git('push', '-q', 'origin', 'main', cwd=self.clone)
		r = run_script('resolve-main.py', '--strategy', 'active-file', cwd=self.clone)
		self.assertEqual(r.returncode, 1)
		self.assertIn("'v0.21-dev'", r.stderr)

	def test_nothing_resolves(self):
		self.commit_on('feat/x', 'x')
		r = run_script('resolve-main.py', '--strategy', 'latest-dev', cwd=self.clone)
		self.assertEqual(r.returncode, 1)
		self.assertIn('no branch matches', r.stderr)


if __name__ == '__main__':
	unittest.main()
