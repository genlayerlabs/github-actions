import contextlib
import io
import json
import os
import unittest
from textwrap import dedent
from unittest import mock

from helpers import GitTestCase, load, run_script

# isort: split
from commit_message import Policy

pr_lint = load('pr-lint.py')


def delivery(text: str) -> list[str]:
	return pr_lint.delivery_context_errors(dedent(text).splitlines())


class DeliveryContextTest(unittest.TestCase):
	def test_valid(self):
		self.assertEqual(
			delivery("""\
				Hub: genlayerlabs/node#12

				Depends-On: genlayerlabs/genvm#3
				Depends-On: https://github.com/genlayerlabs/node/pull/5
				Depends-On: genlayerlabs/consensus@v0.6-dev

				Closes GVM-1
				Closes NOD-2
				Fixes #3

				Related to GVM-4 NOD-5

				Landing cut of the NOD-6 stack, on top of #7.
				Fixed a flaky test while at it.
				Fixed: the race in the scheduler.
				Fixes UTF-8 decoding of long names.
			"""),
			[],
		)

	def test_invalid(self):
		for line, expected in [
			('Depends-On: genlayerlabs/a#1, genlayerlabs/b#2', 'one ref per'),
			('Depends-On: genlayerlabs/a#1 genlayerlabs/b#2', 'one ref per'),
			('Depends-On: other/a#1', 'must be in genlayerlabs'),
			('Hub: https://github.com/other/a/pull/1', 'must be in genlayerlabs'),
			('Depends-On: #12', 'not a ref'),
			('Depends-On: GVM-12', 'not a ref'),
			('Depends-On:', 'has no ref'),
			('Hub:  ', 'has no ref'),
			('- Depends-On: genlayerlabs/a#1', 'decorated'),
			('* Hub: genlayerlabs/a#1', 'decorated'),
			('1. Depends-On: genlayerlabs/a#1', 'decorated'),
			('> Depends-On: genlayerlabs/a#1', 'decorated'),
			('**Depends-On:** genlayerlabs/a#1', 'decorated'),
			('Closes: GVM-1', 'without a colon'),
			('Fixes: GVM-1', 'without a colon'),
			('Closes GVM-1, GVM-2', 'one issue per'),
			('Closes GVM-1 NOD-2', 'one issue per'),
			('GVM-123', 'bare ref'),
			('#12', 'bare ref'),
			('- GVM-1, NOD-2', 'bare ref'),
		]:
			with self.subTest(line):
				errors = delivery(line)
				self.assertEqual(len(errors), 1, errors)
				self.assertIn(expected, errors[0])

	def test_bulleted_list_under_depends_on_is_one_error(self):
		errors = delivery("""\
			Depends-On:
			- genlayerlabs/a#1
			- genlayerlabs/b#2

			GVM-3
		""")
		self.assertEqual(len(errors), 2, errors)
		self.assertIn('bulleted list', errors[0])
		self.assertIn('bare ref', errors[1])


class BodyTest(unittest.TestCase):
	BODY = dedent("""\
		## Delivery Context
		Closes GVM-1

		## Problem and Outcome
		Why.

		## Implementation and Validation
		<!-- template hint -->
	""")

	def test_required_sections(self):
		config = pr_lint.BodyConfig(
			required_sections=('Delivery Context', 'Problem and Outcome', 'Implementation and Validation', 'Risks')
		)
		errors = pr_lint.check_body(self.BODY, config)
		self.assertEqual(
			errors,
			["section '## Implementation and Validation' is empty", "missing section '## Risks'"],
		)

	def test_defaults_require_nothing(self):
		self.assertEqual(pr_lint.check_body('free-form text from a contributor', pr_lint.BodyConfig()), [])

	def test_delivery_context_only_when_present(self):
		config = pr_lint.BodyConfig()
		self.assertEqual(pr_lint.check_body('GVM-1\n', config), [])
		self.assertTrue(pr_lint.check_body('## Delivery Context\nGVM-1\n', config))
		self.assertEqual(pr_lint.check_body('## Delivery Context\nGVM-1\n', pr_lint.BodyConfig(delivery_context=False)), [])

	def test_headings_in_code_are_ignored(self):
		body = '```\n## Delivery Context\nGVM-1\n```\n'
		self.assertEqual(pr_lint.check_body(body, pr_lint.BodyConfig(required_sections=())), [])

	def test_title_case(self):
		self.assertEqual(pr_lint.title_case_errors('Problem and Outcome'), [])
		self.assertEqual(pr_lint.title_case_errors('Notes on the `api` for v0.6'), [])
		self.assertEqual(len(pr_lint.title_case_errors('problem and outcome')), 2)
		self.assertEqual(len(pr_lint.title_case_errors('The Plan')), 0)
		self.assertEqual(len(pr_lint.title_case_errors('the Plan')), 1)
		self.assertEqual(pr_lint.title_case_errors('Support gRPC on iOS'), [])

	def test_duplicate_section_titles_merge(self):
		body = '## Problem and Outcome\nWhy.\n\n## Problem and Outcome\n'
		config = pr_lint.BodyConfig(required_sections=('Problem and Outcome',))
		self.assertEqual(pr_lint.check_body(body, config), [])

	def test_ai_attribution_always(self):
		errors = pr_lint.check_body(
			'Generated with [Claude Code](https://claude.ai/code)', pr_lint.BodyConfig(delivery_context=False)
		)
		self.assertTrue(errors)
		self.assertEqual(pr_lint.check_body('Co-authored-by: Jane <jane@x>', pr_lint.BodyConfig()), [])


class ConfigTest(unittest.TestCase):
	def test_full(self):
		config = pr_lint.parse_config(
			{
				'commit': {
					'gitmoji': 'forbid',
					'gitmoji-position': 'any',
					'gitmoji-max': 1,
					'types': ['feat', 'fix'],
					'subject-max': 100,
					'allow-ticket-refs': True,
					'check-range': False,
				},
				'body': {
					'required-sections': ['Delivery Context'],
					'delivery-context': False,
					'title-case-headings': True,
				},
			}
		)
		self.assertEqual(
			config.commit,
			Policy(
				gitmoji='forbid',
				gitmoji_position='any',
				gitmoji_max=1,
				types=('feat', 'fix'),
				subject_max=100,
				allow_ticket_refs=True,
			),
		)
		self.assertFalse(config.check_range)
		self.assertEqual(config.body, pr_lint.BodyConfig(('Delivery Context',), False, True))

	def test_unknown_keys(self):
		for data in [
			{'commit': {'gitmoji-pos': 'end'}},
			{'body': {'required_sections': []}},
			{'bdy': {}},
		]:
			with self.subTest(data), self.assertRaises(pr_lint.ConfigError):
				pr_lint.parse_config(data)

	def test_bad_values(self):
		for data in [
			{'commit': {'check-range': 'yes'}},
			{'commit': {'subject-max': '80'}},
			{'body': {'required-sections': 'Delivery Context'}},
			{'body': {'title-case-headings': 1}},
			{'commit': 'x'},
			{'body': []},
		]:
			with self.subTest(data), self.assertRaises(pr_lint.ConfigError):
				pr_lint.parse_config(data)

	def test_missing_file(self):
		path = pr_lint.Path('/nonexistent/pr-lint.toml')
		self.assertEqual(pr_lint.load_config(path, may_be_missing=True), pr_lint.Config())
		with self.assertRaises(pr_lint.ConfigError):
			pr_lint.load_config(path, may_be_missing=False)


class LintTest(GitTestCase):
	def setUp(self):
		super().setUp()
		self.init(self.tmp)
		self.base = self.commit('chore: base')

	def lint(self, event_name: str, event: dict, config=None) -> tuple[bool, str]:
		report = pr_lint.Report()
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			pr_lint.lint_github_event(report, config or pr_lint.Config(), event_name, event)
		return report.failed, out.getvalue()

	def pr_event(self, title: str, body: str | None, head: str) -> dict:
		return {
			'pull_request': {
				'title': title,
				'number': 9,
				'body': body,
				'base': {'sha': self.base},
				'head': {'sha': head},
			}
		}

	def test_pull_request_checks_title_body_and_commits(self):
		self.commit('feat: fine')
		head = self.commit('wrong commit')
		failed, out = self.lint('pull_request', self.pr_event('bad title', 'Generated by Claude', head))
		self.assertTrue(failed)
		self.assertIn('PR title', out)
		self.assertIn("'bad title (#9)'", out)
		self.assertIn('PR body: AI attribution', out)
		self.assertIn('wrong commit', out)
		self.assertNotIn('feat: fine', out)

	def test_pull_request_clean(self):
		head = self.commit('feat: fine')
		failed, out = self.lint('pull_request', self.pr_event('feat: fine', None, head))
		self.assertFalse(failed, out)

	def test_title_length_counts_the_pr_ref(self):
		head = self.commit('feat: fine')
		title = 'feat: ' + 'x' * 110
		failed, out = self.lint('pull_request', self.pr_event(title, '', head))
		self.assertTrue(failed)
		self.assertIn('subject too long', out)

	def test_check_range_off(self):
		head = self.commit('wrong commit')
		config = pr_lint.Config(check_range=False)
		failed, out = self.lint('pull_request', self.pr_event('feat: x', '', head), config)
		self.assertFalse(failed, out)

	def test_missing_sha_fails_clearly(self):
		failed, out = self.lint('pull_request', self.pr_event('feat: x', '', 'f' * 40))
		self.assertTrue(failed)
		self.assertIn('fetch-depth: 0', out)

	def test_pull_request_target_is_unsupported(self):
		head = self.commit('feat: fine')
		failed, out = self.lint('pull_request_target', self.pr_event('feat: fine', '', head))
		self.assertTrue(failed)
		self.assertIn('unsupported event', out)

	def test_push_new_branch_checks_nothing(self):
		head = self.commit('wrong commit')
		failed, out = self.lint('push', {'before': '0' * 40, 'after': head})
		self.assertFalse(failed, out)

	def test_push_force_pushed_base_warns(self):
		head = self.commit('wrong commit')
		failed, out = self.lint('push', {'before': 'e' * 40, 'after': head})
		self.assertFalse(failed, out)
		self.assertIn('warning', out)

	def test_push_checks_commits(self):
		head = self.commit('wrong commit')
		failed, out = self.lint('push', {'before': self.base, 'after': head})
		self.assertTrue(failed)
		self.assertIn('wrong commit', out)

	def test_annotations_in_actions(self):
		head = self.commit('wrong\ncommit')
		with mock.patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}):
			failed, out = self.lint('push', {'before': self.base, 'after': head})
		self.assertTrue(failed)
		self.assertIn('\n::error::commit ', out)

	def test_cli_from_event_file(self):
		head = self.commit('feat: fine')
		event = self.tmp / 'event.json'
		event.write_text(json.dumps(self.pr_event('feat: fine', '## Delivery Context\nGVM-1\n', head)))
		config = self.tmp / 'pr-lint.toml'
		config.write_text('[commit]\ngitmoji = "require"\n')
		env = os.environ | {'GITHUB_EVENT_PATH': str(event), 'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_ACTIONS': 'true'}
		result = run_script('pr-lint.py', '--github', '--config', str(config), cwd=self.tmp, env=env)
		self.assertEqual(result.returncode, 1)
		errors = [line for line in result.stdout.splitlines() if line.startswith('::error::')]
		# title and commit lack a gitmoji, the body has a bare ref
		self.assertEqual(len(errors), 3, result.stdout)

	def test_cli_local(self):
		body = self.tmp / 'body.md'
		body.write_text('## Delivery Context\nCloses GVM-1\n')
		result = run_script(
			'pr-lint.py', '--title', 'feat: x', '--body-file', str(body), '--range', self.base, 'HEAD', cwd=self.tmp
		)
		self.assertEqual(result.returncode, 0, result.stdout)
		self.assertIn('all checks passed', result.stdout)


class ApiTest(GitTestCase):
	"""
	`--pr`: the pull request comes from `gh api`, whatever the event
	"""

	def setUp(self):
		super().setUp()
		self.init(self.tmp)
		self.base = self.commit('chore: base')

	def pull(self, title: str, body: str | None, head: str) -> dict:
		return {'title': title, 'number': 9, 'body': body, 'base': {'sha': self.base}, 'head': {'sha': head}}

	def fake_gh(self, response: str, rc: int = 0) -> dict[str, str]:
		"""
		A `gh` on PATH that records its arguments and prints `response`
		"""
		bin_dir = self.tmp / 'bin'
		bin_dir.mkdir()
		(self.tmp / 'response.json').write_text(response)
		gh = bin_dir / 'gh'
		gh.write_text(
			f'#!/bin/sh\nprintf "%s\\n" "$@" > {self.tmp}/gh-args\n'
			f'cat {self.tmp}/response.json\necho "gh failed" >&2\nexit {rc}\n'
		)
		gh.chmod(0o755)
		return os.environ | {'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'GITHUB_REPOSITORY': 'genlayerlabs/x'}

	def test_lint_pull_request(self):
		head = self.commit('wrong commit')
		report = pr_lint.Report()
		out = io.StringIO()
		with (
			mock.patch.object(pr_lint, 'fetch_pull_request', return_value=self.pull('bad title', 'GVM-1', head)),
			contextlib.redirect_stdout(out),
		):
			pr_lint.lint_pull_request(report, pr_lint.Config(), pr_lint.fetch_pull_request('genlayerlabs/x', 9))
		self.assertTrue(report.failed)
		self.assertIn("'bad title (#9)'", out.getvalue())
		self.assertIn('wrong commit', out.getvalue())

	def test_cli_reads_the_api_under_any_event(self):
		head = self.commit('feat: fine')
		env = self.fake_gh(json.dumps(self.pull('feat: fine', '## Delivery Context\nCloses GVM-1\n', head)))
		env |= {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_EVENT_PATH': '/nonexistent'}
		result = run_script('pr-lint.py', '--pr', '9', cwd=self.tmp, env=env)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual((self.tmp / 'gh-args').read_text().split(), ['api', 'repos/genlayerlabs/x/pulls/9'])

	def test_cli_head_missing_from_the_clone(self):
		env = self.fake_gh(json.dumps(self.pull('feat: fine', '', 'f' * 40)))
		result = run_script('pr-lint.py', '--pr', '9', cwd=self.tmp, env=env)
		self.assertEqual(result.returncode, 1)
		self.assertIn('fetch-depth: 0', result.stdout)

	def test_cli_api_failure(self):
		env = self.fake_gh('', rc=1)
		result = run_script('pr-lint.py', '--pr', '9', cwd=self.tmp, env=env)
		self.assertEqual(result.returncode, 1)
		self.assertIn('cannot read pull request genlayerlabs/x#9: gh failed', result.stdout)

	def test_cli_pr_excludes_the_event_and_local_inputs(self):
		for extra in (['--github'], ['--title', 'feat: x']):
			with self.subTest(extra):
				result = run_script('pr-lint.py', '--pr', '9', *extra, cwd=self.tmp)
				self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
	unittest.main()
