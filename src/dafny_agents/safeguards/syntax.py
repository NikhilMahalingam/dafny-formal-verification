"""Tokenize Dafny source and locate the declarations of a standalone method and its helpers."""

import re
from dataclasses import dataclass


class SpecificationError(ValueError):
    """A source could not be safely split into protected and editable regions."""


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class Declaration:
    kind: str
    name: str
    start: int
    header: tuple[Token, ...]
    body: Token


_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*|@"(?:[^"]|"")*"|"(?:[^"\\\r\n]|\\[^\r\n])*"|'(?:[^'\\\r\n]|\\[^\r\n])*'"""
    r"""|[a-zA-Z_?][a-zA-Z0-9_?']*|\s+|.""",
    re.DOTALL,
)
_COMMENT_BOUNDARY = re.compile(r"/\*|\*/")
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_?']*")
_DELIMITERS = {"(": ")", "[": "]", "{": "}"}
_KINDS = {"method", "predicate", "function"}
_DECLARATION_KEYWORDS = _KINDS | {
    "ghost", "opaque", "static", "include", "import", "export", "module", "abstract", "class", "trait",
    "datatype", "codatatype", "type", "newtype", "const", "var", "lemma", "iterator", "twostate", "least", "greatest",
}


def tokenize(source: str) -> list[Token]:
    tokens = []
    position = 0
    while position < len(source):
        match = _TOKEN.match(source, position)
        assert match is not None
        value = match[0]
        position = match.end()
        if value == "/*":
            depth = 1
            for boundary in _COMMENT_BOUNDARY.finditer(source, position):
                depth += 1 if boundary[0] == "/*" else -1
                if depth == 0:
                    position = boundary.end()
                    break
            else:
                raise SpecificationError("Unterminated block comment")
        elif value in ('"', "'") or (value == "@" and source[position:position + 1] == '"'):
            raise SpecificationError("Unterminated string or character literal")
        elif not value.isspace() and not value.startswith("//"):
            tokens.append(Token(value, match.start(), position))
    return tokens


def matching_delimiters(tokens: list[Token]) -> dict[int, int]:
    openings = []
    pairs = {}
    for index, token in enumerate(tokens):
        if token.text in _DELIMITERS:
            openings.append(index)
        elif token.text in _DELIMITERS.values():
            if not openings or _DELIMITERS[tokens[openings[-1]].text] != token.text:
                raise SpecificationError(f"Unexpected closing delimiter {token.text!r}")
            pairs[openings.pop()] = index
    if openings:
        raise SpecificationError(f"Unclosed delimiter {tokens[openings[-1]].text!r}")
    return pairs


def is_attribute(tokens: list[Token], index: int) -> bool:
    return tokens[index].text == "{" and tokens[index + 1].text == ":"


def parse_declarations(tokens: list[Token], pairs: dict[int, int]) -> list[Declaration]:
    declarations = []
    header: list[Token] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        closing = pairs.get(index, index)
        if token.text == "{" and not is_attribute(tokens, index):
            #In this subset the only ungrouped, non-attribute braces delimit a declaration body.
            if not header:
                raise SpecificationError("Unexpected block outside a declaration")
            name_index = 1
            if header[0].text in ("ghost", "opaque"):
                name_index += 1
            kind = header[name_index - 1].text if len(header) >= name_index else ""
            while name_index < len(header) and header[name_index].text == "{:":
                name_index += 1
            if kind not in _KINDS or name_index >= len(header) or not _NAME.fullmatch(header[name_index].text):
                raise SpecificationError("Expected a top-level method, function, or predicate with a body")
            if any(item.text in _DECLARATION_KEYWORDS for item in header[name_index:]):
                raise SpecificationError("Unsupported declaration or missing declaration body")
            body = Token("{", token.start, tokens[closing].end)
            declarations.append(Declaration(kind, header[name_index].text, header[0].start, tuple(header), body))
            header.clear()
        else:
            if token.text == "{":
                token = Token("{:", token.start, tokens[closing].end)
            header.append(token)
        index = closing + 1
    if header:
        raise SpecificationError("Unsupported top-level source or missing declaration body")
    if sum(decl.kind == "method" for decl in declarations) != 1:
        raise SpecificationError("Expected exactly one standalone method with a body")
    if len({decl.name for decl in declarations}) != len(declarations):
        raise SpecificationError("Duplicate top-level declaration name")
    return declarations
