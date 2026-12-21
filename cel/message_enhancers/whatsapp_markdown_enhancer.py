"""Deterministic Markdown to WhatsApp formatting, plus safe splitting of long texts.

LLMs answer in standard Markdown (``**bold**``, ``# Title``, ``[label](url)``),
which WhatsApp shows literally. WhatsApp has its own syntax: ``*bold*``,
``_italic_``, ``~strike~``, ```` ```mono``` ````, `` `code` ``, ``- item`` and
``> quote``. :func:`format_whatsapp_markdown` rewrites the first into the second
with plain regular expressions: no LLM call, no dependency, same output for the
same input.

Single-asterisk emphasis (``*text*``) is left as is: in Markdown it is italic,
but in WhatsApp it is already valid bold, and rewriting it would corrupt replies
that are already WhatsApp-formatted. The same goes for ``_italic_``. Because of
this the formatter is idempotent.
"""
import copy
import re
from typing import Callable

from cel.connectors.whatsapp.model.whatsapp_lead import WhatsappLead
from cel.gateway.model.conversation_lead import ConversationLead
from cel.gateway.model.outgoing.outgoing_message import OutgoingMessage
from cel.gateway.model.outgoing.outgoing_message_text import OutgoingTextMessage

WHATSAPP_TEXT_MAX_LENGTH = 4096

# Private Use Area characters: they never appear in LLM output, are not ``\w``
# and not whitespace, so emphasis rules treat a placeholder like punctuation.
_PH_OPEN = "\ue000"
_PH_CLOSE = "\ue001"
_PLACEHOLDER = re.compile(f"{_PH_OPEN}(\\d+){_PH_CLOSE}")
_SENTINELS = re.compile(f"[{_PH_OPEN}{_PH_CLOSE}]")

_FENCE_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)")
_URL_CHARS = r"(?:[^\s()<>]|\([^\s()<>]*\))+"
_MD_LINK = re.compile(
    rf"(!?)\[([^\]\n]*)\]\(\s*<?((?:https?://|mailto:|tel:|www\.){_URL_CHARS})>?"
    r"(?:\s+\"[^\"\n]*\")?\s*\)"
)
_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>]+)>")
_BARE_URL = re.compile(r"(?:https?://|www\.)[^\s<>" + _PH_OPEN + _PH_CLOSE + r"]+")
_URL_TRAILING = ".,;:!?'\"*_~"
_DUNDER = re.compile(r"(?<!\w)__([a-z][a-z0-9]*(?:_[a-z0-9]+)*)__(?!\w)")
_KNOWN_DUNDERS = frozenset({
    "all", "annotations", "builtins", "call", "class", "dict", "doc", "enter", "eq", "exit",
    "file", "future", "getattr", "hash", "init", "iter", "len", "main", "module", "name",
    "new", "next", "package", "path", "post_init", "pycache", "repr", "slots", "spec",
    "str", "version",
})

_HORIZONTAL_RULE = re.compile(r"^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_BULLET = re.compile(r"^([ \t]*)[*+][ \t]+(?=\S)")

_BOLD_ITALIC_STARS = re.compile(r"(?<![\w*])\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*(?![\w*])")
_BOLD_ITALIC_UNDERSCORES = re.compile(r"(?<![\w_])___(?=\S)(.+?)(?<=\S)___(?![\w_])")
_BOLD_STARS = re.compile(r"(?<![\w*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![\w*])")
_BOLD_UNDERSCORES = re.compile(r"(?<![\w_])__(?=[^\s_])(.+?)(?<=[^\s_])__(?![\w_])")
_STRIKETHROUGH = re.compile(r"(?<!~)~~(?=[^\s~])(.+?)(?<=[^\s~])~~(?!~)")
_SINGLE_STAR = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])")


class _Stash:
    """Swaps text that must not be reformatted for placeholders, and back."""

    def __init__(self):
        self.items: list[str] = []

    def put(self, value: str) -> str:
        self.items.append(value)
        return f"{_PH_OPEN}{len(self.items) - 1}{_PH_CLOSE}"

    def restore(self, text: str) -> str:
        return _PLACEHOLDER.sub(lambda m: self.items[int(m.group(1))], text)


def _stash_fenced_code(text: str, stash: _Stash) -> str:
    """Replaces fenced code blocks with placeholders, dropping the language tag
    (WhatsApp would show it as the first line of the block)."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        match = _FENCE_OPEN.match(lines[i])
        if not match or (match.group(2)[0] == "`" and "`" in match.group(3)):
            out.append(lines[i])
            i += 1
            continue
        indent, fence = match.group(1), match.group(2)
        closing = re.compile(rf"^[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        end = i + 1
        while end < len(lines) and not closing.match(lines[end]):
            end += 1
        out.append(stash.put("\n".join([f"{indent}```", *lines[i + 1:end], f"{indent}```"])))
        i = end + 1
    return "\n".join(out)


def _trim_url(url: str) -> str:
    while url and (url[-1] in _URL_TRAILING or (url[-1] == ")" and url.count("(") < url.count(")"))):
        url = url[:-1]
    return url


def _stash_links(text: str, stash: _Stash) -> str:
    def markdown_link(match: re.Match) -> str:
        label, url = match.group(2).strip(), match.group(3)
        if not label or label == url or _strip_scheme(label) == _strip_scheme(url):
            return stash.put(url)
        return f"{label} ({stash.put(url)})"

    def bare_url(match: re.Match) -> str:
        raw = match.group(0)
        url = _trim_url(raw)
        return stash.put(url) + raw[len(url):] if url else raw

    text = _MD_LINK.sub(markdown_link, text)
    text = _AUTOLINK.sub(lambda m: stash.put(m.group(1)), text)
    return _BARE_URL.sub(bare_url, text)


def _stash_dunders(text: str, stash: _Stash) -> str:
    """Keeps Python dunders (``__init__``, ``obj.__dict__``, ``__x__()``) from
    being read as ``__bold__``."""
    def dunder(match: re.Match) -> str:
        before = text[match.start() - 1:match.start()]
        after = text[match.end():match.end() + 1]
        if match.group(1) in _KNOWN_DUNDERS or before == "." or after in (".", "("):
            return stash.put(match.group(0))
        return match.group(0)

    return _DUNDER.sub(dunder, text)


def _strip_scheme(url: str) -> str:
    return re.sub(r"^(?:https?://|mailto:|tel:)", "", url).rstrip("/")


def _sub_all(text: str, rules: list[tuple]) -> str:
    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)
    return text


_INLINE_RULES = [
    (_BOLD_ITALIC_STARS, r"*_\1_*"),
    (_BOLD_ITALIC_UNDERSCORES, r"*_\1_*"),
    (_BOLD_STARS, r"*\1*"),
    (_BOLD_UNDERSCORES, r"*\1*"),
    (_STRIKETHROUGH, r"~\1~"),
]

# Inside a heading the whole line becomes bold, so inner bold markers go away
# and inner single-star emphasis becomes italic.
_HEADING_RULES = [
    (_BOLD_ITALIC_STARS, r"_\1_"),
    (_BOLD_ITALIC_UNDERSCORES, r"_\1_"),
    (_BOLD_STARS, r"\1"),
    (_BOLD_UNDERSCORES, r"\1"),
    (_SINGLE_STAR, r"_\1_"),
]


def _format_line(line: str) -> str:
    if _HORIZONTAL_RULE.match(line):
        return "---"
    heading = _HEADING.match(line)
    if heading:
        title = _sub_all(heading.group(1), _HEADING_RULES).strip()
        return _sub_all(f"*{title}*", _INLINE_RULES[-1:])
    line = _BULLET.sub(r"\1- ", line)
    return _sub_all(line, _INLINE_RULES)


def format_whatsapp_markdown(text: str) -> str:
    """Converts LLM-style Markdown into WhatsApp formatting.

    - ``**bold**`` / ``__bold__`` -> ``*bold*``; ``***both***`` -> ``*_both_*``
    - ``~~strike~~`` -> ``~strike~``
    - ``# Title`` (any level) -> ``*Title*``
    - ``[label](url)`` -> ``label (url)``, or just ``url`` when the label is the URL
    - ``* item`` / ``+ item`` -> ``- item`` (WhatsApp's native bullet list)
    - ``***`` / ``___`` rules -> ``---``

    Fenced code blocks, inline code, URLs and dunder names (``__init__``) are
    never changed. ``_italic_``, ``*text*``, ``snake_case`` and arithmetic such as
    ``$10 * 2`` are left alone.
    """
    if not text:
        return text
    stash = _Stash()
    text = _SENTINELS.sub(lambda m: stash.put(m.group(0)), text)
    text = _stash_fenced_code(text, stash)
    text = _INLINE_CODE.sub(lambda m: stash.put(m.group(0)), text)
    text = _stash_links(text, stash)
    text = _stash_dunders(text, stash)
    text = "\n".join(_format_line(line) for line in text.split("\n"))
    return stash.restore(text)


def _split_point(text: str, max_length: int) -> tuple[str, str]:
    """Returns ``(chunk, rest)`` for the best boundary at or before ``max_length``."""
    for separator in ("\n\n", "\n", " "):
        index = text.rfind(separator, 0, max_length + len(separator))
        chunk = text[:index].rstrip() if index > 0 else ""
        if chunk:
            return chunk, text[index:].lstrip(separator[0])
    return text[:max_length], text[max_length:]


def split_whatsapp_text(text: str, max_length: int = WHATSAPP_TEXT_MAX_LENGTH) -> list[str]:
    """Splits ``text`` into chunks of at most ``max_length`` characters.

    Splits on the last paragraph break (blank line) that fits, else the last line
    break, else the last space; a single token longer than ``max_length`` is cut
    hard. Whitespace at a split point is dropped, everything else is kept in
    order. Text that already fits is returned unchanged as one chunk; an empty
    string gives an empty list.

    Raises:
        ValueError: when ``max_length`` is not a positive integer.
    """
    if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length <= 0:
        raise ValueError(f"max_length must be a positive integer, got {max_length!r}")
    if not text:
        return []
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    rest = text
    while len(rest) > max_length:
        chunk, rest = _split_point(rest, max_length)
        if chunk.strip():
            chunks.append(chunk)
    if rest.strip():
        chunks.append(rest)
    return chunks


def _is_whatsapp_lead(lead: ConversationLead) -> bool:
    if isinstance(lead, WhatsappLead):
        return True
    connector_name = getattr(lead, "connector_name", None) or ""
    return connector_name == "whatsapp" or connector_name.startswith("whatsapp:")


class WhatsAppMarkdownEnhancer:
    """Message enhancer that turns LLM Markdown into WhatsApp formatting.

    Deterministic and offline (see :func:`format_whatsapp_markdown`), so it is
    safe for partial (streamed) messages too.

    Args:
        whatsapp_only: When True (default), only messages to WhatsApp leads are
            formatted; other channels get the text unchanged, which keeps the
            enhancer safe in omnichannel bots. When False, every message is
            formatted.
        formatter: Function used to format the text. Defaults to
            :func:`format_whatsapp_markdown`.

    Example::

        gateway = MessageGateway(assistant=ast, message_enhancer=WhatsAppMarkdownEnhancer())
    """

    def __init__(self, whatsapp_only: bool = True,
                 formatter: Callable[[str], str] = format_whatsapp_markdown):
        self.whatsapp_only = whatsapp_only
        self.formatter = formatter

    def applies_to(self, lead: ConversationLead) -> bool:
        return not self.whatsapp_only or _is_whatsapp_lead(lead)

    async def __call__(self, lead: ConversationLead, text: str, is_partial: bool = False) -> OutgoingMessage:
        content = self.formatter(text) if self.applies_to(lead) else text
        return OutgoingTextMessage(content=content, lead=lead, is_partial=is_partial)

    async def enhance(self, message: OutgoingMessage, is_partial: bool = False) -> OutgoingMessage:
        """Formats the ``content`` of an existing message.

        Returns a shallow copy with the same type, lead, metadata and options;
        messages without string content, or to non-WhatsApp leads when
        ``whatsapp_only`` is set, are returned as is.
        """
        content = getattr(message, "content", None)
        if not isinstance(content, str) or not self.applies_to(message.lead):
            return message
        enhanced = copy.copy(message)
        enhanced.content = self.formatter(content)
        return enhanced
