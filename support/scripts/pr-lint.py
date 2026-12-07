#!/usr/bin/env python3

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ai_attribution import find_ai_attribution
from commit_message import Policy, commit_label, commit_message, git, has_commit, validate

ORG = 'genlayerlabs'
DEFAULT_CONFIG = Path('.github/pr-lint.toml')
DELIVERY_CONTEXT = 'Delivery Context'
SECTION_LEVEL = 2  # `## Section`
SMALL_WORDS = frozenset(['a', 'an', 'the', 'and', 'or', 'of', 'to', 'in', 'on', 'for', 'with', 'by', 'at', 'as'])

_FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
_HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.DOTALL)
_HEADING_RE = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$')
_BULLET_RE = re.compile(r'^(?:[-*+]|\d+[.)])[ \t]+')
# Any decoration (bullet, number, quote, bold) hides the line from the dispatcher
_DEPENDENCY_RE = re.compile(
	r'^(?P<prefix>(?:[-*+>]|\d+[.)])[ \t]*)?(?P<bold>\*\*|__)?(?P<key>hub|depends-on)[ \t]*:(?:\*\*|__)?(?P<value>.*)$',
	re.IGNORECASE,
)
_CLOSING_RE = re.compile(
	r'^(?:(?:[-*+]|\d+[.)])[ \t]+)?(?P<keyword>close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b(?P<colon>[ \t]*:)?[ \t]*(?P<value>.*)$',
	re.IGNORECASE,
)
_REPO_REF_RE = re.compile(
	r'^(?:(?P<org>[\w.-]+)/[\w.-]+(?:#\d+|@[^\s,]+)'
	r'|https://github\.com/(?P<url_org>[\w.-]+)/[\w.-]+/pull/\d+)$'
)
_ISSUE_REF = (
	r'(?:[A-Z][A-Z0-9]+-\d+|#\d+|[\w.-]+/[\w.-]+#\d+'
	r'|https://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+'
	r'|https://linear\.app/\S+/issue/[A-Z][A-Z0-9]+-\d+\S*)'
)
_ISSUE_REF_RE = re.compile(rf'^{_ISSUE_REF}$')
_BARE_REFS_RE = re.compile(rf'^{_ISSUE_REF}(?:[\s,]+{_ISSUE_REF})*\.?$')
_SEPARATOR_RE = re.compile(r'[\s,]+')

REF_FORMS = f'{ORG}/<repo>#<n>, https://github.com/{ORG}/<repo>/pull/<n> or {ORG}/<repo>@<branch>'


class ConfigError(Exception):
	pass


class FetchError(Exception):
	pass


@dataclass(frozen=True)
class BodyConfig:
	required_sections: tuple[str, ...] = ()
	delivery_context: bool = True
	title_case_headings: bool = False


@dataclass(frozen=True)
class Config:
	commit: Policy = field(default_factory=Policy)
	check_range: bool = True
	body: BodyConfig = field(default_factory=BodyConfig)


def _bool(table: str, key: str, value: object) -> bool:
	if not isinstance(value, bool):
		raise ConfigError(f'[{table}] {key}: expected true or false, got {value!r}')
	return value


def parse_config(data: dict) -> Config:
	unknown = sorted(set(data) - {'commit', 'body'})
	if unknown:
		raise ConfigError(f'unknown table(s): {", ".join(unknown)}; known: commit, body')

	for table in ('commit', 'body'):
		if not isinstance(data.get(table, {}), dict):
			raise ConfigError(f'{table}: expected a [{table}] table, got {data[table]!r}')

	commit = dict(data.get('commit', {}))
	check_range = _bool('commit', 'check-range', commit.pop('check-range', True))
	try:
		policy = Policy.from_mapping(commit)
	except ValueError as e:
		raise ConfigError(f'[commit] {e}') from None

	body = dict(data.get('body', {}))
	known = {'required-sections', 'delivery-context', 'title-case-headings'}
	unknown = sorted(set(body) - known)
	if unknown:
		raise ConfigError(f'[body] unknown key(s): {", ".join(unknown)}; known: {", ".join(sorted(known))}')
	sections = body.get('required-sections', [])
	if not isinstance(sections, list) or not all(isinstance(s, str) and s.strip() for s in sections):
		raise ConfigError(f'[body] required-sections: expected a list of section titles, got {sections!r}')
	return Config(
		commit=policy,
		check_range=check_range,
		body=BodyConfig(
			required_sections=tuple(s.strip() for s in sections),
			delivery_context=_bool('body', 'delivery-context', body.get('delivery-context', True)),
			title_case_headings=_bool('body', 'title-case-headings', body.get('title-case-headings', False)),
		),
	)


def load_config(path: Path, *, may_be_missing: bool) -> Config:
	"""
	Read the config at `path`; a missing file gives the defaults only when `may_be_missing`
	"""
	try:
		with path.open('rb') as f:
			data = tomllib.load(f)
	except FileNotFoundError:
		if may_be_missing:
			return Config()
		raise ConfigError(f'{path}: no such file') from None
	except tomllib.TOMLDecodeError as e:
		raise ConfigError(f'{path}: {e}') from None
	try:
		return parse_config(data)
	except ConfigError as e:
		raise ConfigError(f'{path}: {e}') from None


def _prose_lines(body: str) -> list[str]:
	"""
	Lines of `body` with fenced blocks and HTML comments blanked
	"""
	body = _HTML_COMMENT_RE.sub(lambda m: '\n' * m.group().count('\n'), body.replace('\r\n', '\n'))
	out = []
	fence = None
	for line in body.split('\n'):
		m = _FENCE_RE.match(line)
		if fence is None and m:
			fence = m.group(1)
			out.append('')
		elif fence is not None:
			if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
				fence = None
			out.append('')
		else:
			out.append(line)
	return out


def sections(body: str) -> list[tuple[str, list[str]]]:
	"""
	Each `## ` section of `body` as (title, lines); a `#` or `##` heading ends it
	"""
	out: list[tuple[str, list[str]]] = []
	current: list[str] | None = None
	for line in _prose_lines(body):
		if m := _HEADING_RE.match(line):
			level = len(m.group(1))
			if level == SECTION_LEVEL:
				current = []
				out.append((m.group(2), current))
				continue
			if level < SECTION_LEVEL:
				current = None
				continue
		if current is not None:
			current.append(line)
	return out


def title_case_errors(title: str) -> list[str]:
	errors = []
	for i, word in enumerate(title.split()):
		bare = word.lstrip('(["\'')
		# `code`, versions, numbers and mixed-case names (gRPC, iOS) keep their own spelling
		if not bare or not bare[0].isalpha() or any(ch.isdigit() for ch in bare) or any(ch.isupper() for ch in bare[1:]):
			continue
		if i > 0 and bare.lower().rstrip(':,.') in SMALL_WORDS:
			continue
		if bare[0].islower():
			errors.append(f"heading '## {title}' is not in Title Case: '{word}'")
	return errors


def _check_dependency(m: re.Match, following: list[str]) -> str | None:
	key = 'Hub' if m.group('key').lower() == 'hub' else 'Depends-On'
	if m.group('prefix') or m.group('bold'):
		return f"'{m.group(0).strip()}': a decorated `{key}:` is not read; write plain `{key}: <ref>` lines"
	value = m.group('value').strip()
	if not value:
		nxt = next((line for line in following if line.strip()), '')
		if _BULLET_RE.match(nxt.strip()):
			return f'a bulleted list under `{key}:` is not read; write one `{key}: <ref>` line per ref'
		return f'`{key}:` has no ref'
	return _ref_error(key, value)


def _ref_error(key: str, value: str) -> str | None:
	refs = [r for r in _SEPARATOR_RE.split(value) if r]
	if len(refs) > 1:
		return f"'{key}: {value}': write one ref per `{key}:` line"
	ref = _REPO_REF_RE.match(value)
	if ref is None:
		return f"'{key}: {value}': not a ref, expected {REF_FORMS}"
	org = ref.group('org') or ref.group('url_org')
	if org.lower() != ORG:
		return f"'{key}: {value}': refs must be in {ORG}, not {org}"
	return None


def delivery_context_errors(lines: list[str]) -> list[str]:
	errors = []
	# The bullets under an empty `Depends-On:` are reported with it
	in_list = False
	for i, raw in enumerate(lines):
		line = raw.strip()
		if not line:
			continue
		if in_list and _BULLET_RE.match(line) and not _DEPENDENCY_RE.match(line):
			continue
		in_list = False
		if m := _DEPENDENCY_RE.match(line):
			if error := _check_dependency(m, lines[i + 1 :]):
				errors.append(error)
			in_list = not m.group('value').strip()
			continue
		if m := _CLOSING_RE.match(line):
			# Only a list of refs is a closing line; `Fixes UTF-8 decoding` is prose
			refs = [r for r in _SEPARATOR_RE.split(m.group('value').strip().rstrip('.')) if r]
			if refs and all(_ISSUE_REF_RE.match(r) for r in refs):
				keyword = m.group('keyword')
				if m.group('colon'):
					errors.append(f"'{line}': write `{keyword} <ref>` without a colon")
				elif len(refs) > 1:
					errors.append(f"'{line}': write one issue per `{keyword}` line")
				continue
		if _BARE_REFS_RE.match(_BULLET_RE.sub('', line)):
			errors.append(f"'{line}': a bare ref; say `Closes`, `Related to` or why it is here")
	return errors


def check_body(body: str, config: BodyConfig) -> list[str]:
	errors = [f"AI attribution detected: '{hit}'" for hit in find_ai_attribution(body)]
	found = sections(body)
	# A title used twice is one section
	by_title: dict[str, list[str]] = {}
	for title, lines in found:
		by_title.setdefault(title.strip().lower(), []).extend(lines)

	for required in config.required_sections:
		lines = by_title.get(required.lower())
		if lines is None:
			errors.append(f"missing section '## {required}'")
		elif not any(line.strip() for line in lines):
			errors.append(f"section '## {required}' is empty")

	if config.title_case_headings:
		for title, _ in found:
			errors.extend(title_case_errors(title))

	if config.delivery_context:
		lines = by_title.get(DELIVERY_CONTEXT.lower())
		if lines is not None:
			errors.extend(f'{DELIVERY_CONTEXT}: {e}' for e in delivery_context_errors(lines))
	return errors


class Report:
	def __init__(self) -> None:
		self.failed = False
		self._annotate = os.environ.get('GITHUB_ACTIONS') == 'true'

	def _emit(self, level: str, message: str) -> None:
		if self._annotate:
			message = message.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
			print(f'::{level}::{message}')
		else:
			print(f'{level}: {message}')

	def error(self, message: str) -> None:
		self.failed = True
		self._emit('error', message)

	def warning(self, message: str) -> None:
		self._emit('warning', message)


def lint_message(report: Report, label: str, message: str, policy: Policy) -> None:
	errors, warnings = validate(message, policy)
	for w in warnings:
		report.warning(f'{label}: {w}')
	for e in errors:
		report.error(f'{label}: {e}')


def lint_title(report: Report, config: Config, title: str, number: int | None) -> None:
	# What lands on a squash merge
	subject = f'{title} (#{number})' if number is not None else title
	lint_message(report, 'PR title', subject, config.commit)


def lint_body(report: Report, config: Config, body: str) -> None:
	for e in check_body(body, config.body):
		report.error(f'PR body: {e}')


def lint_commits(report: Report, config: Config, base: str, head: str, *, base_may_be_gone: bool = False) -> None:
	"""
	Check every first-parent commit in `base..head`; an all-zero `base` checks nothing
	"""
	if not config.check_range or not base.strip('0') or not head.strip('0'):
		return
	shallow = subprocess.run(['git', 'rev-parse', '--is-shallow-repository'], check=False, capture_output=True, text=True)
	if shallow.returncode != 0:
		report.error('not in a git checkout; check out the repository with `fetch-depth: 0`')
		return
	if shallow.stdout.strip() == 'true':
		report.error('the clone is shallow; check out with `fetch-depth: 0` so every commit can be read')
		return
	if not has_commit(head):
		report.error(f'commit {head} is not in the clone; check out with `fetch-depth: 0`')
		return
	if not has_commit(base):
		if base_may_be_gone:
			report.warning(f'commit {base} is not in the clone (force-pushed away?); commits are not checked')
		else:
			report.error(f'commit {base} is not in the clone; check out with `fetch-depth: 0`')
		return
	for sha in git('rev-list', '--first-parent', '--reverse', f'{base}..{head}').split():
		lint_message(report, f'commit {commit_label(sha)}', commit_message(sha), config.commit)


def lint_pull_request(report: Report, config: Config, pr: dict) -> None:
	"""
	Check a pull request as the REST API and the `pull_request` event describe it
	"""
	lint_title(report, config, pr['title'], pr['number'])
	lint_body(report, config, pr.get('body') or '')
	lint_commits(report, config, pr['base']['sha'], pr['head']['sha'])


def fetch_pull_request(repo: str, number: int) -> dict:
	"""
	The pull request's current state; a re-run event replays a stale one
	"""
	r = subprocess.run(['gh', 'api', f'repos/{repo}/pulls/{number}'], check=False, capture_output=True, text=True)
	if r.returncode != 0:
		raise FetchError(f'cannot read pull request {repo}#{number}: {r.stderr.strip()}')
	return json.loads(r.stdout)


def lint_github_event(report: Report, config: Config, name: str, event: dict) -> None:
	if name == 'pull_request':
		lint_pull_request(report, config, event['pull_request'])
	elif name == 'push':
		lint_commits(report, config, event['before'], event['after'], base_may_be_gone=True)
	elif name == 'merge_group':
		group = event['merge_group']
		lint_commits(report, config, group['base_sha'], group['head_sha'])
	else:
		# pull_request_target checks out the base, which lacks a fork's head commits
		report.error(f'unsupported event {name!r}; run on pull_request, push or merge_group')


def lint_local(report: Report, config: Config, args: argparse.Namespace) -> None:
	"""
	Check what `--title`, `--body-file` and `--range` give
	"""
	if args.title is not None:
		lint_title(report, config, args.title, args.number)
	if args.body_file is not None:
		body = sys.stdin.read() if str(args.body_file) == '-' else args.body_file.read_text(encoding='utf-8')
		lint_body(report, config, body)
	if args.range:
		lint_commits(report, config, *args.range)


def main() -> int:
	parser = argparse.ArgumentParser(
		description='Check a pull request title, body and commits against the repository policy.'
	)
	parser.add_argument(
		'--config',
		type=Path,
		help=f'policy file; when not given, {DEFAULT_CONFIG} if it exists, else the defaults',
	)
	source = parser.add_mutually_exclusive_group()
	source.add_argument(
		'--github', action='store_true', help='read the event from GITHUB_EVENT_NAME and GITHUB_EVENT_PATH'
	)
	source.add_argument(
		'--pr', type=int, metavar='N', help='read pull request N of --repo through `gh api`, under any event'
	)
	parser.add_argument(
		'--repo',
		default=os.environ.get('GITHUB_REPOSITORY'),
		metavar='OWNER/NAME',
		help='repository of --pr (default: $GITHUB_REPOSITORY)',
	)
	parser.add_argument('--title', help='PR title')
	parser.add_argument('--number', type=int, help='PR number, appended to the title as on a squash merge')
	parser.add_argument('--body-file', type=Path, help='file holding the PR body, `-` for stdin')
	parser.add_argument(
		'--range', nargs=2, metavar=('BASE', 'HEAD'), help='check every first-parent commit in BASE..HEAD'
	)
	args = parser.parse_args()

	report = Report()
	try:
		if args.config is None:
			config = load_config(DEFAULT_CONFIG, may_be_missing=True)
		else:
			config = load_config(args.config, may_be_missing=False)
	except ConfigError as e:
		report.error(str(e))
		return 1

	if (args.github or args.pr is not None) and (args.title or args.number or args.body_file or args.range):
		parser.error('--github and --pr read the title, body and range themselves')
	if args.github:
		with open(os.environ['GITHUB_EVENT_PATH'], encoding='utf-8') as f:
			event = json.load(f)
		lint_github_event(report, config, os.environ['GITHUB_EVENT_NAME'], event)
	elif args.pr is not None:
		if not args.repo:
			parser.error('--pr needs --repo or $GITHUB_REPOSITORY')
		try:
			pr = fetch_pull_request(args.repo, args.pr)
		except FetchError as e:
			report.error(str(e))
			return 1
		lint_pull_request(report, config, pr)
	else:
		lint_local(report, config, args)

	if not report.failed:
		print('pr-lint: all checks passed')
	return 1 if report.failed else 0


if __name__ == '__main__':
	sys.exit(main())
