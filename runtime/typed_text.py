"""Which part of a prompt the person typed, as opposed to pasted, quoted or fenced text."""

import re

_TAG_START = re.compile(r"<(\/?)([^\W\d][\w-]*)\b")
_OPENING_TAG = re.compile(r"<[\s\\]*[^\W\d]")
_CLOSING_TAG = re.compile(r"<[\s\\]*/\s*([^\W\d][\w-]*)\b")
# What follows the name of a well-formed opening tag: the rest of a dotted name, attributes,
# then `>` or `/>`, over one line or several. A slash that ends a bare value, as in
# `<x path=/usr/>`, belongs to the value, so only a slash captured here makes the element empty.
_CLEAN_TAG = re.compile(r"""
    [^\s"'<>=/{}]*
    (?: \s+ (?: \{ [^{}<>]* \}
              | [^\s"'<>=/{}]+
                (?: = (?: "[^"<>]*" | '[^'<>]*'
                        | \{ (?: [^{}<>] | \{ [^{}<>]* \} )* \}
                        | [^\s"'<>={}]+ ) )?
            ) )*
    \s* (/?) >""", re.VERBOSE)
_CLEAN_END = re.compile(r"\s*>")
_OPEN_QUOTE = re.compile(r"=\s*'[^']*\Z")
_ITEM = re.compile(r"(?:[-*+•]|\d{1,3}[.)])\s")


def _well_formed(prompt: str, raw: str, start: int, tag: re.Match[str]) -> re.Match[str] | None:
    """Match the rest of a well-formed tag after its name. `raw` is its line, at `start`."""
    closes, name = tag.group(1), tag.group(2)
    if not (name[0].isalpha() or name[0] == "_"):
        return None
    rest = (_CLEAN_END if closes else _CLEAN_TAG).match(prompt, start + tag.end())
    if not rest or rest.end() <= start + len(raw):
        return rest
    # A tag that runs past its line is left as text where it is more likely prose, a quoted
    # string or code: it follows an unclosed `<name` on its line, starts inside an open quote,
    # crosses a code fence, or ends in a `>` that stands apart from a bare word.
    before = raw[:tag.start()]
    if _TAG_START.search(before, before.rfind(">") + 1) or before.count('"') % 2 or _OPEN_QUOTE.search(before):
        return None
    if "```" in rest.group() or "~~~" in rest.group():
        return None
    words = rest.group()[:-1].rstrip()
    gap = rest.group()[len(words):-1]
    if not closes and not rest[1] and gap.splitlines() == [gap] and words[-1:] not in ('"', "'", "}"):
        return None
    return rest


def _quotation(line: str) -> bool:
    """Tell a line that quotes someone from one that starts with a word or two in quotes."""
    if not line.startswith(('"', "'")):
        return line.startswith(">")
    end = line.find(line[0], 1)
    return end < 0 or 2 * end > len(line)


def direct_user_text(prompt: str, *, complete: bool = False) -> str:
    """Keep unquoted top-level prose for literal evidence checks.

    Every opening tag quotes what follows. With `complete=True`, an opening tag that
    no later closing tag names is ordinary text instead, so `Vec<String>`, a
    placeholder, or a bare `<br>` quotes nothing. Neither does a closing tag without
    any opening one before it, or `<Spinner />` in a sentence. Leave it off for text
    that storage may have cut or redacted, because the other tag can be what was lost.

    A tag normally has to fit on its line and start its name with an ASCII letter. A
    well-formed tag may also run over several lines, or start its name with any letter
    or an underscore.
    """
    # Closing tags are found in the raw text and in loose spellings, so a fence, an escaped
    # slash, a case change, or broken markup cannot hide one. Each name keeps its last position.
    closing = {match.group(1).casefold(): match.start() for match in _CLOSING_TAG.finditer(prompt)}
    first = opening.start() if (opening := _OPENING_TAG.search(prompt)) else len(prompt)
    result: list[str] = []
    fence = ""
    tags: list[str] = []
    malformed = False
    inside = 0  # Where the latest tag that ran past its line ends.
    offset = 0
    listed = follows = False  # Whether a list goes on here, and whether the line above says something.
    for raw in prompt.splitlines(keepends=True):
        start, offset = offset, offset + len(raw)
        line = raw.strip()
        # An indented line is code, except for an item of a list and the rest of one.
        item, indented = bool(_ITEM.match(line)), raw.startswith(("    ", "\t"))
        code = indented and not (listed and (item or follows))
        listed, follows = item and not code or listed and (indented or not line or raw[0] == " "), bool(line)
        match = re.match(r"^(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
            result.append("")
            continue
        if fence:
            continue
        quoted = start < inside
        position = end = 0
        while match := _TAG_START.search(raw, position):
            position = match.end()
            if 0 <= end < position:
                end = raw.find(">", position)
            closes, name = match.group(1), match.group(2)
            clean = _well_formed(prompt, raw, start, match)
            if clean:
                finish = clean.end() - start
            elif end >= 0 and name[0].isascii() and name[0].isalpha():
                finish = end + 1  # Loose markup runs to the first `>` on its line.
            else:
                continue
            if closes:
                if tags and tags[-1] == name:
                    tags.pop()
                elif complete and start + match.start() < first:
                    continue
                else:
                    malformed = True
            elif not (clean[1] if clean else raw[end - 1] == "/"):
                if complete and closing.get(name.casefold(), -1) < start + match.start():
                    continue
                tags.append(name)
            elif complete and clean and line != raw[match.start():finish] and finish <= len(raw):
                position = finish
                continue
            quoted = True
            position = finish
            inside = max(inside, start + finish)
        if quoted or tags or malformed or code or _quotation(line):
            result.append("")
            continue
        result.append(line)
    return "\n".join(result)
