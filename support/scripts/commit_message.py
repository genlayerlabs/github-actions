import argparse
import dataclasses
import re
import subprocess
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

from ai_attribution import find_ai_attribution

DEFAULT_TYPES = (
	'feat',
	'fix',
	'docs',
	'style',
	'refactor',
	'perf',
	'test',
	'build',
	'ci',
	'chore',
	'revert',
)
GITMOJI_MODES = ('require', 'allow', 'forbid')
GITMOJI_POSITIONS = ('end', 'start', 'any')

# Subjects git writes itself: local merges and reverts in the release flow, autosquash
GIT_GENERATED_RE = re.compile(
	r"""^(Merge (branch(es)? '|remote-tracking branch '|tag '|commit '|pull request #)|Revert "|(fixup|squash|amend)! )"""
)
TYPE_RE = re.compile(r'^[a-z][a-z0-9-]*$')

TICKET_PATTERNS = [
	re.compile(p, re.IGNORECASE)
	for p in [
		r'fixes #\d+',
		r'closes #\d+',
		r'resolves #\d+',
		r'part of [A-Z]+-\d+',
		r'related to [A-Z]+-\d+',
		r'fixes [A-Z]+-\d+',
	]
]

SUBJECT_LEN_SUGGESTED = 72

BODY_MIN_WORDS = 3
BODY_MIN_CHARS = 20

# Matches git trailer lines: "Token: value" (Co-authored-by:, Signed-off-by:, etc.)
GIT_TRAILER_RE = re.compile(r'^[A-Za-z][A-Za-z0-9-]*:\s*.+$')

# A trailing PR reference, bare (`(#42)`) or repo-qualified
# (`(genlayerlabs/genvm-manager#42)`); unstripped, it reads as emoji mid-subject
PR_REF_RE = re.compile(r'\s*\((?:[\w.-]+/[\w.-]+)?#\d+\)\s*$')
# Column 0 only: `**bold**` and nested list items are body text
SQUASH_BULLET_RE = re.compile(r'^\*[ \t]+')

_ZWJ = 0x200D
# Joiners, variation selectors, keycap and skin tones: part of the emoji before them
_EMOJI_MODIFIERS = frozenset([0xFE0F, 0xFE0E, _ZWJ, 0x20E3, *range(0x1F3FB, 0x1F400)])
_REGIONAL_INDICATORS = range(0x1F1E6, 0x1F200)
_EMOJI_RANGES = (
	(0x1F000, 0x1FAFF),
	(0x2600, 0x27BF),
	(0x2B00, 0x2BFF),
	(0x231A, 0x23FF),
	(0x2934, 0x2935),
	(0x3030, 0x3030),
	(0x303D, 0x303D),
	(0x3297, 0x3299),
)


@dataclass(frozen=True)
class Policy:
	gitmoji: str = 'allow'
	gitmoji_position: str = 'end'
	gitmoji_max: int = 3
	types: tuple[str, ...] = DEFAULT_TYPES
	subject_max: int = 120
	allow_ticket_refs: bool = False

	@classmethod
	def flag_keys(cls) -> list[str]:
		"""
		Policy keys as spelled in flags and config files: `gitmoji-position`
		"""
		return [f.name.replace('_', '-') for f in dataclasses.fields(cls)]

	@classmethod
	def from_mapping(cls, values: Mapping[str, object]) -> 'Policy':
		"""
		Build a policy from flag-spelled keys; raise `ValueError` on an unknown key or a bad value
		"""
		known = set(cls.flag_keys())
		unknown = sorted(set(values) - known)
		if unknown:
			raise ValueError(f'unknown key(s): {", ".join(unknown)}; known: {", ".join(cls.flag_keys())}')
		fields = {}
		for key, value in values.items():
			fields[key.replace('-', '_')] = _coerce(key, value)
		return cls(**fields)

	@classmethod
	def from_args(cls, args: argparse.Namespace) -> 'Policy':
		return cls.from_mapping({k: getattr(args, k.replace('-', '_')) for k in cls.flag_keys()})

	@property
	def type_alternation(self) -> str:
		return '|'.join(re.escape(t) for t in self.types)


DEFAULT_POLICY = Policy()


def _coerce(key: str, value: object) -> object:
	def fail(expected: str) -> ValueError:
		return ValueError(f'{key}: expected {expected}, got {value!r}')

	match key:
		case 'gitmoji' | 'gitmoji-position':
			choices = GITMOJI_MODES if key == 'gitmoji' else GITMOJI_POSITIONS
			if value not in choices:
				raise fail(' | '.join(choices))
			return value
		case 'gitmoji-max' | 'subject-max':
			minimum = 0 if key == 'gitmoji-max' else 1
			if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
				raise fail(f'an integer >= {minimum}')
			return value
		case 'types':
			if isinstance(value, str):
				value = [t.strip() for t in value.split(',') if t.strip()]
			if (
				not isinstance(value, (list, tuple))
				or not value
				or not all(isinstance(t, str) and TYPE_RE.match(t) for t in value)
			):
				raise fail('a non-empty list of lowercase type names')
			return tuple(value)
		case 'allow-ticket-refs':
			if not isinstance(value, bool):
				raise fail('true or false')
			return value
	raise ValueError(f'unknown key: {key}')


def add_policy_arguments(parser: argparse.ArgumentParser) -> None:
	defaults = DEFAULT_POLICY
	group = parser.add_argument_group('policy')
	group.add_argument(
		'--gitmoji',
		choices=GITMOJI_MODES,
		default=defaults.gitmoji,
		help='whether a subject must, may or must not carry an emoji (default: %(default)s)',
	)
	group.add_argument(
		'--gitmoji-position',
		choices=GITMOJI_POSITIONS,
		default=defaults.gitmoji_position,
		help='where in the subject an emoji may stand (default: %(default)s)',
	)
	group.add_argument(
		'--gitmoji-max',
		type=int,
		default=defaults.gitmoji_max,
		metavar='N',
		help='most emoji a subject may carry (default: %(default)s)',
	)
	group.add_argument(
		'--types',
		default=','.join(defaults.types),
		metavar='A,B,C',
		help='allowed commit types (default: %(default)s)',
	)
	group.add_argument(
		'--subject-max',
		type=int,
		default=defaults.subject_max,
		metavar='N',
		help='longest subject, in characters (default: %(default)s)',
	)
	group.add_argument(
		'--allow-ticket-refs',
		action='store_true',
		help='do not warn about ticket references such as `Closes #12` in the body',
	)


def _is_emoji_char(ch: str) -> bool:
	cp = ord(ch)
	if cp in _EMOJI_MODIFIERS:
		return True
	# Explicit ranges: generic symbols such as ├── ™ → are text
	return any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES)


def _split_trailing_emojis(text: str) -> tuple[str, str]:
	i = len(text)
	while i > 0 and (text[i - 1] == ' ' or _is_emoji_char(text[i - 1])):
		i -= 1
	return text[:i], text[i:]


def _split_leading_emojis(text: str) -> tuple[str, str]:
	i = 0
	while i < len(text) and (text[i] == ' ' or _is_emoji_char(text[i])):
		i += 1
	return text[:i], text[i:]


def _count_emojis(text: str) -> int:
	"""
	Count visible emoji: a ZWJ sequence, a flag and a skin-toned emoji are one each
	"""
	count = 0
	prev = None
	pending_flag = False
	for ch in text:
		cp = ord(ch)
		if cp in _REGIONAL_INDICATORS:
			if not pending_flag:
				count += 1
			pending_flag = not pending_flag
		else:
			pending_flag = False
			if _is_emoji_char(ch) and cp not in _EMOJI_MODIFIERS and prev != _ZWJ:
				count += 1
		prev = cp
	return count


def _body_without_trailers(body: str) -> str:
	lines = [line for line in body.splitlines() if not GIT_TRAILER_RE.match(line.strip())]
	return '\n'.join(lines).strip()


def _first_match(patterns: list[re.Pattern], text: str) -> str | None:
	for pat in patterns:
		if m := pat.search(text):
			return m.group()
	return None


@dataclass
class CommitPart:
	title: str
	body: str = ''
	bullet: bool = False


def parse_commit(message: str) -> list[CommitPart]:
	"""
	Split a commit message into parts to validate independently.

	A squash carries a bullet per collapsed commit, each its own subject and
	body; the umbrella takes what precedes the first bullet.

	A `*` line is a bullet, full stop -- that is what lets squashing a squash
	flatten rather than nest -- so one that is not a conventional subject is a
	malformed bullet, not body text.
	"""
	lines = message.splitlines()
	title = lines[0] if lines else ''

	parts = [CommitPart(title=title)]
	bodies: list[list[str]] = [[]]

	for line in lines[1:]:
		stripped = line.strip()
		if not stripped:
			continue
		if m := SQUASH_BULLET_RE.match(line):
			parts.append(CommitPart(title=line[m.end() :].strip(), bullet=True))
			bodies.append([])
		else:
			bodies[-1].append(line)

	for part, body in zip(parts, bodies, strict=True):
		part.body = '\n'.join(body).strip()
	return parts


def _check_subject(subject: str, policy: Policy, errors: list[str], warnings: list[str]) -> None:
	lead, rest = _split_leading_emojis(PR_REF_RE.sub('', subject))
	core, trail = _split_trailing_emojis(rest)
	n_lead, n_mid, n_trail = _count_emojis(lead), _count_emojis(core), _count_emojis(trail)
	total = n_lead + n_mid + n_trail

	if policy.gitmoji_position == 'any':
		core = ''.join(ch for ch in core if not _is_emoji_char(ch))
	format_re = re.compile(rf'^({policy.type_alternation})(\([\w./,-]+\))?!?: .+$')
	if not format_re.match(core):
		errors.append(
			f"invalid format, expected <type>(<scope>): <subject>; got '{subject}'; valid types: {', '.join(policy.types)}"
		)

	if policy.gitmoji == 'forbid':
		if total:
			errors.append(f"emoji are not allowed in the subject: '{subject}'")
	else:
		misplaced = {
			'end': n_lead + n_mid,
			'start': n_mid + n_trail,
			'any': 0,
		}[policy.gitmoji_position]
		if misplaced:
			where = 'end' if policy.gitmoji_position == 'end' else 'start'
			errors.append(f"emoji must only appear at the {where} of the subject line: '{subject}'")
		if total > policy.gitmoji_max:
			errors.append(f'too many emoji in the subject ({total}), max {policy.gitmoji_max}')
		if policy.gitmoji == 'require' and not total:
			where = {'end': 'at the end of', 'start': 'at the start of', 'any': 'in'}[policy.gitmoji_position]
			errors.append(f"a gitmoji is required {where} the subject: '{subject}'")

	length = len(subject)
	if length > policy.subject_max:
		errors.append(f'subject too long ({length} chars), max {policy.subject_max}')
	elif length > SUBJECT_LEN_SUGGESTED and policy.subject_max > SUBJECT_LEN_SUGGESTED:
		warnings.append(f'subject exceeds {SUBJECT_LEN_SUGGESTED} chars ({length} chars), consider shortening')


def _check_part(part: CommitPart, policy: Policy) -> tuple[list[str], list[str]]:
	errors: list[str] = []
	warnings: list[str] = []

	# GitHub's squash body lists every commit, merges and fixups included
	if not (part.bullet and GIT_GENERATED_RE.match(part.title)):
		_check_subject(part.title, policy, errors, warnings)
	if errors and part.bullet:
		errors.append(
			f"'* {part.title}': a body line starting with `*` is a squash bullet, so it must be a conventional commit subject"
		)

	real_body = _body_without_trailers(part.body)
	if real_body:
		words = len(real_body.split())
		chars = len(real_body)
		if words < BODY_MIN_WORDS or chars < BODY_MIN_CHARS:
			warnings.append(f'commit body is very short ({words} word(s), {chars} char(s)), are you sure you need a body?')

	if _count_emojis(part.body) > 0:
		errors.append('emoji in the commit body are not allowed')

	if not policy.allow_ticket_refs and (hit := _first_match(TICKET_PATTERNS, part.body)):
		warnings.append(f"ticket reference in commit body ('{hit}'), move it to the PR description")

	return errors, warnings


def _check_control_chars(message: str, errors: list[str]) -> None:
	"""
	Reject control characters: a message is text, newlines and tabs.

	Anything else is invisible where the message is written and meaningful to
	something downstream that reads it.
	"""
	for index, char in enumerate(message):
		# `Cc` alone: emoji sequences are joined with `Cf`.
		if char in '\n\t' or unicodedata.category(char) != 'Cc':
			continue
		errors.append(f'control character {char!r} at offset {index}; a commit message is text, newlines and tabs')


def comment_char() -> str:
	"""
	git's `core.commentChar`; `auto` and an unset value mean `#`
	"""
	r = subprocess.run(['git', 'config', 'core.commentChar'], check=False, capture_output=True, text=True)
	char = r.stdout.strip() if r.returncode == 0 else ''
	return '#' if char in ('', 'auto') else char


def strip_git_comments(message: str, comment: str = '#') -> str:
	"""
	Drop what git strips after `commit-msg` runs: comment lines and the `-v` diff
	"""
	scissors = re.compile(rf'^{re.escape(comment)} -+ >8 -+$', re.MULTILINE)
	if m := scissors.search(message):
		message = message[: m.start()]
	return '\n'.join(line for line in message.splitlines() if not line.startswith(comment)).strip()


def validate(message: str, policy: Policy = DEFAULT_POLICY) -> tuple[list[str], list[str]]:
	"""
	Return the errors and warnings for `message`.

	A message git writes itself (a merge, a revert, autosquash) is checked only
	for control characters and AI attribution.
	"""
	errors: list[str] = []
	warnings: list[str] = []
	_check_control_chars(message, errors)
	if not GIT_GENERATED_RE.match(message):
		for part in parse_commit(message):
			part_errors, part_warnings = _check_part(part, policy)
			errors.extend(part_errors)
			warnings.extend(part_warnings)
	errors.extend(
		f"AI attribution detected: '{hit}'; commits must not reference AI tools" for hit in find_ai_attribution(message)
	)
	return errors, warnings


def check_message(text: str, policy: Policy = DEFAULT_POLICY) -> list[str]:
	return validate(text, policy)[0]


def git(*args: str) -> str:
	return subprocess.run(['git', *args], check=True, capture_output=True, text=True).stdout


def has_commit(rev: str) -> bool:
	return (
		subprocess.run(['git', 'cat-file', '-e', f'{rev}^{{commit}}'], check=False, capture_output=True).returncode == 0
	)


def commits_in_range(base: str, head: str) -> list[str]:
	"""
	First-parent commits in `base..head`, oldest first; none when `base` is unknown.

	A merged branch brings commits that were checked where they landed, so only
	first parents are walked. GitHub sends an all-zero base for a new ref.
	"""
	if not base.strip('0') or not has_commit(base):
		return []
	return git('rev-list', '--first-parent', '--reverse', f'{base}..{head}').split()


def commit_message(sha: str) -> str:
	return git('log', '-1', '--format=%B', sha)


def commit_label(sha: str) -> str:
	return git('log', '-1', '--format=%h %s', sha).strip()
