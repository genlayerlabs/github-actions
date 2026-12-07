import unittest
from textwrap import dedent
from typing import ClassVar

from helpers import GitTestCase, run_script

# isort: split
from commit_message import Policy, check_message, parse_commit, strip_git_comments, validate

CHECK = 'check-commit-message.py'


class FormatTest(unittest.TestCase):
	def test_plain_subject_passes(self):
		self.assertEqual(check_message('feat: add a thing'), [])

	def test_scope_breaking_and_pr_ref(self):
		for subject in [
			'fix(a/b,c.d): x',
			'feat!: x',
			'feat(x)!: x (#12)',
			'feat: x ✨ (genlayerlabs/genvm-manager#42)',
		]:
			with self.subTest(subject):
				self.assertEqual(check_message(subject), [])

	def test_unknown_type_fails(self):
		[error] = check_message('feature: x')
		self.assertIn('invalid format', error)

	def test_custom_types(self):
		policy = Policy.from_mapping({'types': ['feat', 'deps']})
		self.assertEqual(check_message('deps: bump', policy), [])
		self.assertTrue(check_message('fix: x', policy))

	def test_subject_max(self):
		subject = 'feat: ' + 'x' * 115
		self.assertTrue(check_message(subject))
		self.assertEqual(check_message(subject, Policy(subject_max=200)), [])

	def test_long_subject_warns_above_72(self):
		errors, warnings = validate('feat: ' + 'x' * 70)
		self.assertEqual(errors, [])
		self.assertIn('exceeds 72', warnings[0])

	def test_git_generated_messages_are_skipped(self):
		for message in [
			"Merge branch 'x'",
			'Merge pull request #12 from a/b',
			"Merge remote-tracking branch 'origin/x'",
			'Revert "feat: x"',
			'fixup! feat: x',
			'squash! x',
			'amend! x',
		]:
			with self.subTest(message):
				self.assertEqual(validate(message), ([], []))

	def test_merge_prefix_alone_is_not_git_generated(self):
		self.assertTrue(check_message('Merge stuff'))

	def test_git_generated_messages_still_reject_ai_attribution(self):
		errors = check_message('Revert "x"\n\nCo-authored-by: Claude <noreply@anthropic.com>')
		self.assertTrue(any('AI attribution' in e for e in errors), errors)

	def test_bold_and_nested_bullets_are_body(self):
		message = 'feat: x\n\n**Note**: this is body text, not a bullet.\n  * nested item in the body\n'
		self.assertEqual(check_message(message), [])

	def test_text_symbols_are_not_emoji(self):
		self.assertEqual(check_message('feat: support Foo™ api'), [])
		self.assertEqual(check_message('feat: x\n\nThe tree now reads:\n├── a\n└── b\n'), [])

	def test_emoji_sequences_count_once(self):
		policy = Policy(gitmoji_max=1)
		for subject in ['feat: x 👨‍👩‍👧', 'feat: x 👍🏽', 'feat: x 🇺🇦', 'feat: x ✨️']:
			with self.subTest(subject):
				self.assertEqual(check_message(subject, policy), [])
		self.assertTrue(check_message('feat: x 🇺🇦🇺🇦', policy))

	def test_a_control_character_is_rejected(self):
		errors = check_message('fix(a): before\x01after\n\nA body long enough to pass the length rule.\n')
		self.assertTrue(any('control character' in e for e in errors))

	def test_an_emoji_sequence_is_not_a_control_character(self):
		self.assertEqual(check_message('feat(a): one 👨‍💻\n'), [])

	def test_emoji_in_body_fails(self):
		self.assertIn('emoji in the commit body are not allowed', check_message('feat: x\n\nbody with emoji ✨ inside'))

	def test_ticket_refs_warn_unless_allowed(self):
		message = 'feat: x\n\nThis change closes #12 for good.'
		self.assertTrue(any('ticket reference' in w for w in validate(message)[1]))
		self.assertFalse(any('ticket reference' in w for w in validate(message, Policy(allow_ticket_refs=True))[1]))

	def test_ai_attribution_fails(self):
		message = 'feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>'
		self.assertTrue(any('AI attribution' in e for e in check_message(message)))

	def test_human_co_author_passes(self):
		self.assertEqual(check_message('feat: x\n\nCo-authored-by: Jane <jane@x.org>'), [])


class GitmojiPolicyTest(unittest.TestCase):
	CASES: ClassVar[dict[str, str]] = {
		'none': 'feat: add x',
		'end': 'feat: add x ✨',
		'start': '✨ feat: add x',
		'middle': 'feat: ✨ add x',
		'many': 'feat: add x ✨🐛🔥💥',
	}
	# (gitmoji, position) -> the cases that pass
	EXPECTED: ClassVar[dict[tuple[str, str], set[str]]] = {
		('allow', 'end'): {'none', 'end'},
		('allow', 'start'): {'none', 'start'},
		('allow', 'any'): {'none', 'end', 'start', 'middle'},
		('require', 'end'): {'end'},
		('require', 'start'): {'start'},
		('require', 'any'): {'end', 'start', 'middle'},
		('forbid', 'end'): {'none'},
		('forbid', 'start'): {'none'},
		('forbid', 'any'): {'none'},
	}

	def test_matrix(self):
		for (gitmoji, position), passing in self.EXPECTED.items():
			policy = Policy(gitmoji=gitmoji, gitmoji_position=position)
			for name, subject in self.CASES.items():
				with self.subTest(gitmoji=gitmoji, position=position, case=name):
					errors = check_message(subject, policy)
					self.assertEqual(errors == [], name in passing, errors)

	def test_gitmoji_max(self):
		subject = 'feat: x ✨🐛🔥💥'
		self.assertTrue(any('too many emoji' in e for e in check_message(subject)))
		self.assertEqual(check_message(subject, Policy(gitmoji_max=5)), [])

	def test_arrows_are_not_emoji(self):
		self.assertEqual(check_message('feat: map a → b', Policy(gitmoji='forbid')), [])


class PolicyTest(unittest.TestCase):
	def test_from_mapping_uses_flag_spelling(self):
		policy = Policy.from_mapping({'gitmoji': 'forbid', 'gitmoji-position': 'any', 'types': 'a,b', 'subject-max': 80})
		self.assertEqual(policy, Policy(gitmoji='forbid', gitmoji_position='any', types=('a', 'b'), subject_max=80))

	def test_bad_values(self):
		for values in [
			{'gitmoji': 'maybe'},
			{'gitmoji-position': 'middle'},
			{'gitmoji-max': -1},
			{'subject-max': True},
			{'types': []},
			{'types': ['Feat']},
			{'allow-ticket-refs': 'yes'},
			{'gitmoji_position': 'end'},
		]:
			with self.subTest(values), self.assertRaises(ValueError):
				Policy.from_mapping(values)


class SquashTest(unittest.TestCase):
	def test_bullets_are_parts(self):
		parts = parse_commit('chore(ci): umbrella (#7)\n\n* feat(a): one\n\n  body of one\n* fix: two\n')
		self.assertEqual([p.title for p in parts], ['chore(ci): umbrella (#7)', 'feat(a): one', 'fix: two'])
		self.assertEqual(parts[1].body, 'body of one')

	def test_git_generated_bullets_are_skipped(self):
		message = dedent("""\
			feat: umbrella (#7)

			* feat(a): one

			* Merge branch 'main' into feat

			* fixup! feat(a): one

			* Revert "feat(a): one"

			* Merge pull request #3 from a/b
		""")
		self.assertEqual(check_message(message), [])

	def test_git_generated_bullets_still_reject_ai_attribution(self):
		message = "feat: x (#7)\n\n* Merge branch 'main'\n\nCo-authored-by: Claude <noreply@anthropic.com>\n"
		self.assertTrue(any('AI attribution' in e for e in check_message(message)))

	def test_a_malformed_bullet_is_an_error_not_body(self):
		message = dedent("""\
			chore(ci): umbrella (#7)

			* feat(a): one
			* just a note
		""")
		errors = check_message(message)
		self.assertTrue(any('just a note' in e for e in errors), errors)


class GitCommentsTest(unittest.TestCase):
	def test_comments_and_scissors_are_dropped(self):
		message = 'feat: x\n\n# Please enter\nbody\n# ------------------------ >8 ------------------------\ndiff ✨'
		self.assertEqual(strip_git_comments(message), 'feat: x\n\nbody')

	def test_custom_comment_char(self):
		message = 'feat: x\n\n# kept\n; dropped\n; ------------------------ >8 ------------------------\ndiff'
		self.assertEqual(strip_git_comments(message, ';'), 'feat: x\n\n# kept')


class CliTest(GitTestCase):
	def test_message_file_then_args_then_file(self):
		path = self.tmp / 'MSG'
		path.write_text('feat: x ✨\n')
		ok = run_script(CHECK, '--message-file', str(path))
		self.assertEqual(ok.returncode, 0, ok.stdout)
		# pre-commit appends `args:` after the entry, then the file
		forbid = run_script(CHECK, '--message-file', '--gitmoji=forbid', str(path))
		self.assertEqual(forbid.returncode, 1, forbid.stdout + forbid.stderr)
		self.assertIn('emoji are not allowed', forbid.stdout)

	def test_message_text(self):
		result = run_script(CHECK, '--message-text', 'chore(ci): umbrella (#7)\n\n* feat(a): one\n* just a note\n')
		self.assertEqual(result.returncode, 1)
		self.assertIn('just a note', result.stdout)

	def test_range_checks_first_parent_commits(self):
		self.init(self.tmp)
		base = self.commit('chore: base')
		self.commit('feat: good one')
		self.commit('bad subject')
		result = run_script(CHECK, '--range', base, 'HEAD')
		self.assertEqual(result.returncode, 1)
		self.assertIn('good one: valid', result.stdout)
		self.assertIn('bad subject', result.stdout)

	def test_range_with_zero_base_checks_nothing(self):
		self.init(self.tmp)
		self.commit('bad subject')
		result = run_script(CHECK, '--range', '0' * 40, 'HEAD')
		self.assertEqual(result.returncode, 0)
		self.assertIn('No commits to check', result.stdout)

	def test_range_with_missing_base_says_so(self):
		self.init(self.tmp)
		self.commit('bad subject')
		result = run_script(CHECK, '--range', 'e' * 40, 'HEAD')
		self.assertEqual(result.returncode, 0)
		self.assertIn('not in the clone', result.stdout)

	def test_range_with_missing_head_fails(self):
		self.init(self.tmp)
		self.commit('chore: x')
		result = run_script(CHECK, '--range', 'HEAD', 'e' * 40)
		self.assertEqual(result.returncode, 1)

	def test_bad_policy_is_a_usage_error(self):
		result = run_script(CHECK, '--types', 'Feat', '--message-text', 'x')
		self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
	unittest.main()
