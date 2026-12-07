import unittest
from pathlib import Path

from helpers import GitTestCase, load, run_script

md = load('md-local-links.py')


class SlugTest(unittest.TestCase):
	def test_github_slugs(self):
		for heading, slug in [
			('Hello World', 'hello-world'),
			('Consuming the shared nix cache (`--from-nix`)', 'consuming-the-shared-nix-cache---from-nix'),
			('A & B', 'a--b'),
			('snake_case [link](x.md)', 'snake_case-link'),
			('Émigré **bold**', 'émigré-bold'),
			('An _emphasised_ snake_case word', 'an-emphasised-snake_case-word'),
		]:
			with self.subTest(heading):
				self.assertEqual(md.slug(heading), slug)


class BrokenLinksTest(GitTestCase):
	def write(self, name: str, text: str) -> Path:
		path = self.tmp / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text)
		return path

	def broken(self, path: Path, **kwargs) -> list[str]:
		md.anchors.cache_clear()
		return md.broken_links(path, self.tmp, **kwargs)

	def test_paths(self):
		self.write('docs/other.md', '# Other\n')
		self.write('docs/file(1).md', '')
		path = self.write(
			'docs/a.md',
			'\n'.join(
				[
					'[ok](other.md)',
					'[ok root](/docs/other.md)',
					'[ok angle](<other.md>)',
					'[ok title](other.md "Title")',
					'[ok query](other.md?plain=1)',
					'[ok parens](file(1).md)',
					'[ext](https://example.com/missing.md)',
					'[mail](mailto:x@y.z)',
					'[proto](//example.com/x)',
					'[![badge](https://img)](missing-badge-target)',
					'[gone](gone.md)',
					'[ref]: also-gone.md',
					'[prose]: `code` is not a definition',
					'`[code](span.md)`',
					'```',
					'[fenced](fenced.md)',
					'```',
					'<!-- [commented](commented.md) -->',
				]
			),
		)
		problems = self.broken(path)
		self.assertEqual(len(problems), 3, problems)
		for target in ['missing-badge-target', 'gone.md', 'also-gone.md']:
			self.assertTrue(any(target in p for p in problems), target)

	def test_anchors(self):
		self.write(
			'other.md',
			'# Title\n\n## Dup\n\n## Dup\n\nSetext Heading\n--------------\n\n<a id="custom"></a>\n\n```\n# not a heading\n```\n',
		)
		path = self.write(
			'a.md',
			'\n'.join(
				[
					'# Local Heading',
					'[ok](#local-heading)',
					'[ok](other.md#title)',
					'[ok](other.md#dup-1)',
					'[ok](other.md#setext-heading)',
					'[ok](other.md#custom)',
					'[ok case](other.md#Title)',
					'[line](other.md#L10-L12)',
					'[bad](#nowhere)',
					'[bad](other.md#dup-2)',
					'[bad](other.md#not-a-heading)',
				]
			),
		)
		problems = self.broken(path)
		self.assertEqual(len(problems), 3, problems)
		self.assertEqual(self.broken(path, check_anchors=False), [])

	def test_anchor_in_a_non_markdown_file_is_not_checked(self):
		self.write('x.py', '')
		path = self.write('a.md', '[code](x.py#anything)\n')
		self.assertEqual(self.broken(path), [])

	def test_cli(self):
		self.write('a.md', '[gone](gone.md)\n')
		self.write('b.md', '[gone](#nowhere)\n')
		result = run_script('md-local-links.py', 'a.md', 'b.md', cwd=self.tmp)
		self.assertEqual(result.returncode, 1)
		self.assertIn('gone.md', result.stderr)
		result = run_script('md-local-links.py', '--no-anchors', 'b.md', cwd=self.tmp)
		self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
	unittest.main()
