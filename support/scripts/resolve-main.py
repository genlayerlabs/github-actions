#!/usr/bin/env python3

import argparse
import os
import re
import subprocess
import sys
import urllib.parse

STRATEGIES = ('active-file', 'latest-dev', 'latest-line')
MAIN = 'main'
DEFAULT_ACTIVE_FILE = 'support/ci/ACTIVE_DEV_BRANCH'

_VERSION_RE = re.compile(r'^v(\d+)\.(\d+)(?:\.(\d+))?(-dev)?$')
_DEV_RE = re.compile(r'^v\d+\.\d+(?:\.\d+)?-dev$')
_ACTIVE_RE = re.compile(r'^v[0-9][\w./-]*$')


class ResolveError(Exception):
	pass


def version_key(name: str) -> tuple[tuple[int, int, int], bool] | None:
	"""
	Return (version, is_dev) for `vX.Y[.Z][-dev]`, else `None`; a missing patch sorts first (v0.6 < v0.6.0)
	"""
	m = _VERSION_RE.match(name)
	if m is None:
		return None
	major, minor, patch, dev = m.groups()
	return (int(major), int(minor), int(patch) if patch is not None else -1), dev is not None


def latest_dev(branches: list[str]) -> str | None:
	"""
	The highest `vX.Y[.Z]-dev` branch
	"""
	devs = [b for b in branches if _DEV_RE.match(b)]
	return max(devs, key=lambda b: version_key(b)[0], default=None)


def latest_line(branches: list[str]) -> str | None:
	"""
	The highest version among `vX.Y[.Z]` and `vX.Y[.Z]-dev`: its `-dev` branch if it exists, else its release branch
	"""
	versions: dict[tuple[int, int, int], set[bool]] = {}
	for b in branches:
		if (key := version_key(b)) is not None:
			versions.setdefault(key[0], set()).add(key[1])
	if not versions:
		return None
	best = max(versions)
	name = f'v{best[0]}.{best[1]}' + (f'.{best[2]}' if best[2] >= 0 else '')
	return f'{name}-dev' if True in versions[best] else name


def active_branch(content: str, path: str) -> str:
	branch = content.strip()
	if not _ACTIVE_RE.match(branch):
		raise ResolveError(f"{MAIN}'s {path} must name a v[0-9]* branch, got {branch!r}")
	return branch


def _run(*args: str) -> str:
	try:
		return subprocess.run(args, check=True, capture_output=True, text=True).stdout
	except subprocess.CalledProcessError as e:
		raise ResolveError(f'{" ".join(args)} failed: {e.stderr.strip()}') from None


class GitRemote:
	def __init__(self, remote: str) -> None:
		self.remote = remote

	def heads(self) -> dict[str, str]:
		out = {}
		for line in _run('git', 'ls-remote', '--heads', self.remote).splitlines():
			sha, ref = line.split()
			out[ref.removeprefix('refs/heads/')] = sha
		return out

	def main_file(self, path: str) -> str:
		_run('git', 'fetch', '--quiet', self.remote, f'refs/heads/{MAIN}')
		return _run('git', 'show', f'FETCH_HEAD:{path}')


class GitHubRepo:
	def __init__(self, repo: str) -> None:
		self.repo = repo

	def heads(self) -> dict[str, str]:
		out = {}
		listing = _run(
			'gh',
			'api',
			'--paginate',
			f'repos/{self.repo}/git/matching-refs/heads/',
			'--jq',
			'.[] | "\\(.object.sha) \\(.ref)"',
		)
		for line in listing.splitlines():
			sha, ref = line.split()
			out[ref.removeprefix('refs/heads/')] = sha
		return out

	def main_file(self, path: str) -> str:
		return _run(
			'gh',
			'api',
			'-H',
			'Accept: application/vnd.github.raw+json',
			f'repos/{self.repo}/contents/{urllib.parse.quote(path)}?ref={MAIN}',
		)


def resolve(strategy: str, source: GitRemote | GitHubRepo, heads: dict[str, str], active_file: str) -> str:
	match strategy:
		case 'active-file':
			branch = active_branch(source.main_file(active_file), active_file)
		case 'latest-dev':
			branch = latest_dev(list(heads))
		case 'latest-line':
			branch = latest_line(list(heads))
		case _:
			raise ResolveError(f'unknown strategy {strategy!r}; known: {", ".join(STRATEGIES)}')
	if branch is None:
		raise ResolveError(f'no branch matches strategy {strategy}')
	if branch == MAIN or branch not in heads:
		raise ResolveError(f'{strategy} resolved to {branch!r}, which is not a branch to follow')
	return branch


def _log(message: str) -> None:
	print(message, file=sys.stderr)


def forward(remote: str, source: str, heads: dict[str, str], *, allow_force: bool, dry_run: bool) -> None:
	"""
	Make `main` on `remote` equal the head of `source` as listed in `heads`.

	A plain push when `main` is missing or an ancestor; otherwise a push forced
	with a lease on the listed `main`, only with `allow_force`.
	"""
	source_sha = heads[source]
	main_sha = heads.get(MAIN)
	_log(f'{MAIN} follows {source} @ {source_sha}')
	if main_sha == source_sha:
		_log(f'{MAIN} is already at that head: nothing to do')
		return

	# The ancestry test needs both commits locally
	_run('git', 'fetch', '--quiet', remote, f'refs/heads/{source}', *([f'refs/heads/{MAIN}'] if main_sha else []))
	push = ['git', 'push', remote, f'{source_sha}:refs/heads/{MAIN}']
	if main_sha is None:
		_log(f'{MAIN} does not exist: plain push')
	elif _is_ancestor(main_sha, source_sha):
		_log('fast-forward: plain push')
	elif allow_force:
		_log(f'FORCED push: {source} is not a descendant of {MAIN} @ {main_sha}')
		push.insert(2, f'--force-with-lease=refs/heads/{MAIN}:{main_sha}')
	else:
		raise ResolveError(
			f'{MAIN} @ {main_sha} is not an ancestor of {source} @ {source_sha}; '
			f'refusing a forced update (allow_force is off)'
		)
	if dry_run:
		_log(f'dry run, not running: {" ".join(push)}')
		return
	_run(*push)


def _is_ancestor(ancestor: str, descendant: str) -> bool:
	rc = subprocess.run(['git', 'merge-base', '--is-ancestor', ancestor, descendant], check=False).returncode
	if rc not in (0, 1):
		raise ResolveError(f'git merge-base --is-ancestor {ancestor} {descendant} failed')
	return rc == 0


def main() -> int:
	parser = argparse.ArgumentParser(
		description='Print the branch `main` follows; with --forward, also move `main` to its head.'
	)
	parser.add_argument('--strategy', required=True, choices=STRATEGIES)
	parser.add_argument(
		'--active-file',
		default=DEFAULT_ACTIVE_FILE,
		help=f'for active-file: the file on {MAIN} naming the branch (default: %(default)s)',
	)
	where = parser.add_mutually_exclusive_group()
	where.add_argument('--remote', default='origin', help='git remote or URL to read (default: %(default)s)')
	where.add_argument('--github-repo', metavar='OWNER/NAME', help='read through `gh api` instead of git')
	parser.add_argument('--forward', action='store_true', help=f'push {MAIN} to the resolved head')
	parser.add_argument(
		'--allow-force', action='store_true', help=f'force-push (with a lease) when {MAIN} is not an ancestor'
	)
	parser.add_argument('--dry-run', action='store_true', help='print the push instead of running it')
	args = parser.parse_args()

	if args.forward and args.github_repo:
		parser.error('--forward pushes with git; use --remote')
	source = GitHubRepo(args.github_repo) if args.github_repo else GitRemote(args.remote)
	try:
		heads = source.heads()
		branch = resolve(args.strategy, source, heads, args.active_file)
		if args.forward:
			forward(args.remote, branch, heads, allow_force=args.allow_force, dry_run=args.dry_run)
	except ResolveError as e:
		# stderr: the runner reads workflow commands there too, and stdout is the result
		prefix = '::error::' if os.environ.get('GITHUB_ACTIONS') == 'true' else 'error: '
		print(f'{prefix}{e}', file=sys.stderr)
		return 1
	print(branch)
	return 0


if __name__ == '__main__':
	sys.exit(main())
