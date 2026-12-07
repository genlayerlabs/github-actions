#!/usr/bin/env python3
"""
Verify that local links in Markdown files resolve.

Checks that local link targets (inline links, images and reference
definitions) point at existing files, and that `#anchor` fragments name a
heading or an explicit `id`/`name` anchor of the target Markdown file. External
links (http(s)/mailto/other schemes) and protocol-relative `//host` links are
ignored.

Takes the markdown files as arguments; a leading `/` in a target is relative to
the current directory, which pre-commit sets to the repository root.
"""

import argparse
import os
import re
import sys
import urllib.parse
from functools import cache
from pathlib import Path

_FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
_CODE_SPAN_RE = re.compile(r'(`+)(?:(?!\1).)+?\1')
_HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.DOTALL)
# The label allows one level of nested brackets: `[![badge](img)](link)`
_INLINE_RE = re.compile(r'!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(((?:[^()]|\([^()]*\))+)\)')
# Only a destination and an optional title may follow, or it is prose: `[note]: see below`
_REFDEF_RE = re.compile(
	r"""(?m)^[ ]{0,3}\[[^\]]+\]:[ \t]*(\S+)(?:[ \t]+(?:"[^"]*"|'[^']*'|\([^)]*\)))?[ \t]*$"""
)
_SCHEME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.\-]*:')  # http:, mailto:, ...
_ATX_RE = re.compile(r'^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$')
_SETEXT_RE = re.compile(r'^ {0,3}(=+|-+)[ \t]*$')
_HTML_ANCHOR_RE = re.compile(r'<[a-zA-Z][^>]*?\b(?:id|name)\s*=\s*["\']([^"\']+)["\']')
# GitHub's own line anchors in a rendered file
_LINE_ANCHOR_RE = re.compile(r'^L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?$')
_MARKDOWN_SUFFIXES = ('.md', '.markdown')


def _drop_code(text: str, spans: bool = True) -> str:
	"""
	Blank fenced blocks, HTML comments and, with `spans`, code spans, keeping line structure
	"""
	text = _HTML_COMMENT_RE.sub(lambda m: '\n' * m.group().count('\n'), text)
	out = []
	fence = None
	for line in text.splitlines():
		m = _FENCE_RE.match(line)
		if fence is None and m:
			fence = m.group(1)
			out.append('')
		elif fence is not None:
			if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
				fence = None
			out.append('')
		else:
			out.append(_CODE_SPAN_RE.sub('', line) if spans else line)
	return '\n'.join(out)


def _targets(text: str):
	text = _drop_code(text)
	for m in _INLINE_RE.finditer(text):
		yield m.group(1)
	for m in _REFDEF_RE.finditer(text):
		yield m.group(1)


def _split(target: str) -> tuple[str, str | None]:
	"""
	Return the unquoted path and the anchor (`None` when there is no `#`)
	"""
	t = target.strip()
	if t.startswith('<') and t.endswith('>'):
		# Angle-bracketed targets may contain spaces; take them verbatim.
		t = t[1:-1]
	else:
		# Drop an optional "title" suffix: [x](path "title") / (path 'title').
		t = re.sub(r"""\s+["'].*$""", '', t)
	path, sep, anchor = t.partition('#')
	path = path.partition('?')[0]  # `file.md?plain=1`
	return urllib.parse.unquote(path), (urllib.parse.unquote(anchor) if sep else None)


def _is_external(t: str) -> bool:
	return t.startswith('//') or bool(_SCHEME_RE.match(t))


def _heading_text(raw: str) -> str:
	text = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', raw)
	text = re.sub(r'<[^>]+>', '', text)
	# `_emphasis_` loses its underscores, `snake_case` keeps them
	text = re.sub(r'(?<!\w)_+(.+?)_+(?!\w)', r'\1', text)
	return text.replace('`', '').replace('*', '')


def slug(heading: str) -> str:
	"""
	GitHub's anchor for a heading, before duplicates are numbered
	"""
	text = _heading_text(heading).strip().lower()
	text = ''.join(ch for ch in text if ch.isalnum() or ch in ' -_')
	return text.replace(' ', '-')


@cache
def anchors(md: Path) -> frozenset[str]:
	# Code spans stay: their text is part of the heading's anchor
	text = _drop_code(md.read_text(encoding='utf-8', errors='replace'), spans=False)
	found: set[str] = set()
	seen: dict[str, int] = {}
	lines = text.splitlines()
	for i, line in enumerate(lines):
		heading = None
		if m := _ATX_RE.match(line):
			heading = m.group(1)
		elif (
			i + 1 < len(lines)
			and line.strip()
			and _SETEXT_RE.match(lines[i + 1])
			and not line.lstrip().startswith(('-', '*', '+', '>', '|'))
		):
			heading = line.strip()
		if heading is not None:
			base = slug(heading)
			n = seen.get(base, 0)
			seen[base] = n + 1
			found.add(base if n == 0 else f'{base}-{n}')
		found.update(m.group(1) for m in _HTML_ANCHOR_RE.finditer(line))
	return frozenset(found)


def _rel(p: Path, root: Path) -> str:
	return os.path.relpath(os.path.normpath(p), root)


def broken_links(md: Path, root: Path, check_anchors: bool = True) -> list[str]:
	"""
	Return a message for each broken local link in `md`.

	Targets resolve relative to the markdown file's directory; a leading `/` is
	relative to `root`. Paths in messages are relative to `root`.
	"""
	text = md.read_text(encoding='utf-8', errors='replace')
	out = []
	for raw in _targets(text):
		path, anchor = _split(raw)
		if _is_external(path):
			continue
		if path:
			dest = (root / path.lstrip('/')) if path.startswith('/') else (md.parent / path)
		else:
			dest = md
		if not dest.exists():
			out.append(f'{_rel(md, root)}: broken local link {raw!r} -> {_rel(dest, root)} (not found)')
			continue
		if (
			not check_anchors
			or not anchor
			or not dest.is_file()
			or not dest.name.lower().endswith(_MARKDOWN_SUFFIXES)
			or _LINE_ANCHOR_RE.match(anchor)
		):
			continue
		if anchor.lower() not in {a.lower() for a in anchors(dest.resolve())}:
			out.append(f'{_rel(md, root)}: broken anchor {raw!r} -> no #{anchor} in {_rel(dest, root)}')
	return out


def main(argv: list[str]) -> int:
	parser = argparse.ArgumentParser(description='Check that local links in Markdown files resolve.')
	parser.add_argument('files', nargs='*', type=Path, metavar='FILE')
	parser.add_argument('--no-anchors', action='store_true', help='check paths only, not `#anchor` fragments')
	args = parser.parse_args(argv)

	root = Path.cwd()
	problems = []
	for md in args.files:
		problems += broken_links(md, root, check_anchors=not args.no_anchors)
	for p in problems:
		print(p, file=sys.stderr)
	return 1 if problems else 0


if __name__ == '__main__':
	raise SystemExit(main(sys.argv[1:]))
