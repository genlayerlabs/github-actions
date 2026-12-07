import re

_NAMES = r'claude|anthropic|chatgpt|gpt|openai|copilot|codex|gemini|cursor'

# `AI` counts only upper-case and in the display name: `Ai Wei` is a person, `ai.com` a domain
_TRAILER_NAME_RE = re.compile(rf'(?i:\b(?:{_NAMES})\b)|\bAI\b')
_TRAILER_EMAIL_RE = re.compile(rf'\b(?:{_NAMES})\b', re.IGNORECASE)
# Every `*-by:` trailer: Co-authored-by, Assisted-by, Co-developed-by, Signed-off-by, ...
_TRAILER_RE = re.compile(r'^[ \t]*[a-z][a-z-]*-by:[ \t]*(.*)$', re.IGNORECASE | re.MULTILINE)

_PATTERNS = [
	re.compile(p, re.IGNORECASE | re.MULTILINE)
	for p in [
		rf'\b(?:generated|created|written|authored|assisted)[ \t]+(?:by|with|using)[ \t]+\W{{0,3}}(?:an?[ \t]+)?(?:{_NAMES}|ai)\b',
		r'\bclaude[\s-]code\b',
		r'^[ \t]*claude-session:.*$',
		r'https?://(?:www\.)?claude\.ai/(?:code|chat|share)\b\S*',
		r'https?://(?:chatgpt\.com|chat\.openai\.com)/(?:c|share|codex)\b\S*',
	]
]


def _trailer_hits(text: str) -> list[str]:
	hits = []
	for m in _TRAILER_RE.finditer(text):
		value = m.group(1)
		name, _, email = value.partition('<')
		if _TRAILER_NAME_RE.search(name) or _TRAILER_EMAIL_RE.search(email):
			hits.append(m.group(0).strip())
	return hits


def find_ai_attribution(text: str) -> list[str]:
	"""
	Return each AI attribution found in `text`, as the matched text
	"""
	hits = _trailer_hits(text)
	for pattern in _PATTERNS:
		hits.extend(m.group(0).strip() for m in pattern.finditer(text))
	return hits
