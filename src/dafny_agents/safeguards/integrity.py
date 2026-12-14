"""Proof-integrity safeguard: forbidden constructs and the executable fingerprint.

Both functions work on tokens, never on raw text, so comments and string or character literals cannot
trigger a rule. Where a brace or a header is ambiguous, ``check_integrity`` reports a violation and
``executable_fingerprint`` keeps the tokens: both fail closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class IntegrityCheck:
    """Result of ``check_integrity``. ``violations`` are short, path-free reasons."""

    ok: bool
    violations: tuple[str, ...]  #e.g. "assume statement at 12:5", "attribute {:verify false} at 3:1"


class _MalformedSource(ValueError):
    """The source cannot be tokenized or its delimiters do not match."""

    def __init__(self, reason: str, offset: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.offset = offset


@dataclass(frozen=True)
class _Token:
    text: str
    start: int


class _Stop(StrEnum):
    BODY = "body"              #a block `{ ... }` closes the header
    NONE = "none"              #the header ended without a block
    QUANTIFIER = "quantifier"  #a `::` showed that a `forall` is an expression


#Keep multi-character operators whole. Skip only ASCII whitespace.
_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*|@"(?:[^"]|"")*"|"(?:[^"\\\r\n]|\\[^\r\n])*"|'(?:[^'\\\r\n]|\\[^\r\n])*'"""
    r"""|0[xX][0-9a-fA-F_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?|[a-zA-Z_?][a-zA-Z0-9_?']*"""
    r"""|<==>|==>|<==|::|:=|:\||==|!=|<=|>=|&&|\|\||=>|\.\.|!!|[ \t\r\n\f\v]+|.""",
    re.DOTALL,
)
_COMMENT_BOUNDARY = re.compile(r"/\*|\*/")
_WORD = re.compile(r"[a-zA-Z_?][a-zA-Z0-9_?']*")
_DELIMITERS = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = frozenset(_DELIMITERS.values())

_FORBIDDEN_WORDS = {
    "assume": "assume statement", "expect": "expect statement", "print": "print statement",
    "include": "include directive", "import": "import declaration", "module": "module declaration",
    "class": "class declaration", "trait": "trait declaration", "iterator": "iterator declaration",
    "extern": "extern declaration",
}
_DECLARATION_KINDS = frozenset({"method", "lemma", "function", "predicate"})
_DECLARATION_STARTS = _DECLARATION_KINDS | {
    "datatype", "codatatype", "type", "newtype", "const", "include", "import", "module", "class", "trait",
    "iterator", "export", "constructor",
}
_MODIFIERS = frozenset({"ghost", "static", "opaque", "abstract", "twostate", "least", "greatest"})
_HEADER_CLAUSES = frozenset({"requires", "ensures", "reads", "modifies", "decreases"})
_LOOP_CLAUSES = frozenset({"invariant", "decreases", "modifies"})
_ERASED_LOOP_CLAUSES = frozenset({"invariant", "decreases"})
#Keywords that can only start a statement; an expression never contains them.
_STATEMENT_ONLY = frozenset({
    "while", "for", "return", "print", "break", "continue", "label", "modify", "yield",
})
#Words that start an expression and are followed by another operand.
_PREFIX_WORDS = frozenset({
    "if", "var", "forall", "exists", "match", "set", "iset", "map", "imap", "multiset", "seq", "calc",
    "assert", "assume", "expect", "reveal",
})
#Words that sit between two operands, like an infix operator.
_OPERATOR_WORDS = frozenset({
    "in", "then", "else", "is", "as", "to", "downto", "returns", "case", "by", "invariant", "ensures",
    "requires", "reads", "modifies", "decreases",
})
_BINDERS = frozenset({"forall", "exists", "set", "iset", "map", "imap"})
#Tokens after which a `{` opens a block that keeps the expression going (calc steps and `by` proofs).
_BLOCK_PREFIXES = frozenset({"calc", "by"})
#Proof constructs that may carry ghost code; an annotation that contains one is never erased.
_PROOF_WORDS = frozenset({"by", "calc", "ghost"})
#Words after which a top-level `{` inside an erased annotation can only open a display.
_DISPLAY_AFTER = frozenset({"in", "then", "else", "assert"}) | _LOOP_CLAUSES


def check_integrity(source: str) -> IntegrityCheck:
    """Reject unsound or out-of-scope constructs in a full Dafny source."""
    try:
        tokens = _tokenize(source)
    except _MalformedSource as exc:
        return IntegrityCheck(False, (f"{exc.reason} at {_position(source, exc.offset)}",))

    found: list[tuple[int, str]] = []
    for index, token in enumerate(tokens):
        reason = _token_violation(tokens, index)
        if reason:
            found.append((token.start, reason))
    try:
        pairs = _matching_delimiters(tokens)
    except _MalformedSource as exc:
        found.append((exc.offset, exc.reason))
    else:
        for index, token in enumerate(tokens):
            reason = _structure_violation(tokens, pairs, index)
            if reason:
                found.append((token.start, reason))
    violations = tuple(f"{reason} at {_position(source, offset)}" for offset, reason in sorted(found))
    return IntegrityCheck(not violations, violations)


def executable_fingerprint(source: str) -> tuple[str, ...]:
    """Tokens of ``source`` with comments, loop invariants/decreases and plain asserts erased.

    A source that cannot be tokenized does not raise. It gives a marker followed by the raw text, which
    equals only the fingerprint of the identical source (``check_integrity`` rejects such a source anyway).
    """
    try:
        tokens = _tokenize(source)
        pairs = _matching_delimiters(tokens)
    except _MalformedSource:
        return ("\0malformed", source)
    erased = [False] * len(tokens)
    for index, token in enumerate(tokens):
        if token.text in ("while", "for"):
            _erase_loop_annotations(tokens, pairs, index, erased)
        elif token.text == "assert":
            _erase_assert(tokens, pairs, index, erased)
    return tuple(token.text for token, gone in zip(tokens, erased) if not gone)


#Tokens and positions


def _tokenize(source: str) -> list[_Token]:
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
                raise _MalformedSource("unterminated block comment", match.start())
        elif value in ('"', "'") or (value == "@" and source[position:position + 1] == '"'):
            raise _MalformedSource("unterminated string or character literal", match.start())
        elif not value.startswith("//") and not value[0] in " \t\r\n\f\v":
            tokens.append(_Token(value, match.start()))
    return tokens


def _matching_delimiters(tokens: list[_Token]) -> dict[int, int]:
    openings: list[int] = []
    pairs = {}
    for index, token in enumerate(tokens):
        if token.text in _DELIMITERS:
            openings.append(index)
        elif token.text in _CLOSERS:
            if not openings or _DELIMITERS[tokens[openings[-1]].text] != token.text:
                raise _MalformedSource(f"unbalanced delimiter {token.text!r}", token.start)
            pairs[openings.pop()] = index
    if openings:
        opening = tokens[openings[-1]]
        raise _MalformedSource(f"unclosed delimiter {opening.text!r}", opening.start)
    return pairs


def _position(source: str, offset: int) -> str:
    line = source.count("\n", 0, offset) + 1
    column = offset - (source.rfind("\n", 0, offset) + 1) + 1
    return f"{line}:{column}"


def _text(tokens: list[_Token], index: int) -> str:
    return tokens[index].text if 0 <= index < len(tokens) else ""


def _is_attribute(tokens: list[_Token], index: int) -> bool:
    return _text(tokens, index) == "{" and _text(tokens, index + 1) == ":"


def _is_word(text: str) -> bool:
    return bool(_WORD.fullmatch(text))


def _is_literal(text: str) -> bool:
    return text[:1].isdigit() or text[:1] in ('"', "'") or text.startswith('@"')


def _starts_declaration(tokens: list[_Token], index: int) -> bool:
    text = _text(tokens, index)
    if text in _MODIFIERS:
        following = _text(tokens, index + 1)
        return following in _MODIFIERS or following in _DECLARATION_STARTS
    return text in _DECLARATION_STARTS


#Rules


def _token_violation(tokens: list[_Token], index: int) -> str | None:
    text = tokens[index].text
    if text in _FORBIDDEN_WORDS:
        return _FORBIDDEN_WORDS[text]
    if _is_attribute(tokens, index):
        return f"attribute {_attribute_text(tokens, index, _attribute_end(tokens, index) - 1)}"
    if text == "@" and _text(tokens, index - 1) not in ("old", "unchanged", "fresh"):  #not `old@L(e)`
        name = _text(tokens, index + 1)
        return f"attribute @{name}" if _is_word(name) else "attribute @"
    if text == "decreases":
        following = index + 1
        while _is_attribute(tokens, following):
            following = _attribute_end(tokens, following)
        if _text(tokens, following) == "*":
            return "decreases *"
    if not text.isascii() and not _is_literal(text):
        return "non-ASCII identifier" if text.isalnum() else "non-ASCII character"
    return None


def _structure_violation(tokens: list[_Token], pairs: dict[int, int], index: int) -> str | None:
    text = tokens[index].text
    if text in _DECLARATION_KINDS:
        if text == "method" and _text(tokens, index - 1) in ("function", "predicate", "by"):
            return None  #`function method` is one header; `by method` always has its block
        if _declaration_body(tokens, pairs, index) is None:
            name = _declaration_name(tokens, index)
            return f"{text} {name} without a body" if name else f"{text} without a body"
    elif text in ("while", "for"):
        if _loop_header(tokens, pairs, index)[1] is not _Stop.BODY:
            return f"{text} loop without a body"
    elif text == "forall":
        if _scan_expression(tokens, pairs, index + 1, quantifier=True)[1] is _Stop.NONE:
            return "forall statement without a body"
    elif text == "by":
        following = index + 1
        if _text(tokens, following) != "method" and (
            _text(tokens, following) != "{" or _is_attribute(tokens, following)
        ):
            return "assert ... by without a block"
    return None


def _attribute_end(tokens: list[_Token], index: int) -> int:
    depth = 0
    for position in range(index, len(tokens)):
        if tokens[position].text in _DELIMITERS:
            depth += 1
        elif tokens[position].text in _CLOSERS:
            depth -= 1
            if depth == 0:
                return position + 1
    return len(tokens)


def _attribute_text(tokens: list[_Token], index: int, closing: int) -> str:
    inner = [token.text for token in tokens[index + 2:closing]]
    name = inner[0] if inner and _is_word(inner[0]) else ""
    words = " ".join(inner)
    if len(words) <= 40 and not any(_is_literal(item) and not item[:1].isdigit() for item in inner):
        return "{:" + words + "}"
    return "{:" + name + " ...}" if name else "{:...}"


def _declaration_name(tokens: list[_Token], index: int) -> str:
    following = index + 1
    if _text(tokens, following) == "method":
        following += 1
    while _is_attribute(tokens, following):
        following = _attribute_end(tokens, following)
    name = _text(tokens, following)
    return name if _is_word(name) and name not in _HEADER_CLAUSES else ""


def _declaration_body(tokens: list[_Token], pairs: dict[int, int], index: int) -> int | None:
    """Index of the body block of the declaration whose keyword is at ``index``, or None."""
    position = index + 1
    if _text(tokens, position) == "method" and tokens[index].text in ("function", "predicate"):
        position += 1
    #The signature (name, type parameters, parameters, result) holds no expression outside its groups,
    #so its first plain `{` is the body.
    while position < len(tokens):
        text = tokens[position].text
        if _is_attribute(tokens, position):
            position = pairs[position] + 1
        elif text == "{":
            return position
        elif text in ("(", "["):
            position = pairs[position] + 1
        elif text in _CLOSERS or _starts_declaration(tokens, position):
            return None
        elif text in _HEADER_CLAUSES:
            stop, kind = _scan_expression(tokens, pairs, position + 1)
            return stop if kind is _Stop.BODY else None
        else:
            position += 1
    return None


def _loop_header(tokens: list[_Token], pairs: dict[int, int], index: int) -> tuple[int, _Stop]:
    """Where the header of the loop at ``index`` ends, and whether a body block ends it."""
    start = index + 1
    following = _text(tokens, start)
    if following == "{" and _text(tokens, start + 1) == "case":
        return start, _Stop.BODY  #`while { case ... }` alternatives
    #A loop without a guard has alternatives, so its block starts with `case`.
    return _scan_expression(tokens, pairs, start, case_body=following in _LOOP_CLAUSES)


def _scan_expression(
    tokens: list[_Token],
    pairs: dict[int, int],
    index: int,
    *,
    quantifier: bool = False,
    case_body: bool = False,
) -> tuple[int, _Stop]:
    """Follow expressions and clauses from ``index`` to the block that ends a header.

    ``expecting`` is True where an operand must come next. A `{` in that position is a display such as
    ``{1, 2}``; a `{` right after a complete operand is the block. A word or literal right after a complete
    operand starts a new statement, so the header ended without a block. With ``quantifier``, a `::` that
    belongs to no nested binder reports that the `forall` before ``index`` is an expression. A block that
    starts with `case` is a `match` body unless ``case_body`` is set.
    """
    expecting = True
    bars = 0          #open `|...|` cardinality bars
    ranges = 0        #binders whose `|` range bar has not been seen
    colons = 0        #binders whose `::` has not been seen
    while index < len(tokens):
        text = tokens[index].text
        if _is_attribute(tokens, index):
            index = pairs[index] + 1
            continue
        if text in _CLOSERS or _starts_declaration(tokens, index) or text in _STATEMENT_ONLY:
            return index, _Stop.NONE
        if text == "{":
            inner = _text(tokens, index + 1)
            if not expecting and (inner != "case" or case_body):
                return index, _Stop.BODY
            expecting = expecting and _text(tokens, index - 1) in _BLOCK_PREFIXES
            index = pairs[index] + 1
            continue
        if text in ("(", "["):
            expecting = False  #a parenthesised operand, a call or an index
            index = pairs[index] + 1
            continue
        if text == "*" and expecting:
            expecting = False  #the `*` of `reads *`, `while *` or `decreases *`
        elif text == "|":
            if expecting:
                bars += 1
            elif ranges:
                ranges -= 1
                expecting = True
            elif bars:
                bars -= 1
            else:
                expecting = True
        elif text == "::":
            if colons:
                colons -= 1
                ranges = min(ranges, colons)
            elif quantifier:
                return index, _Stop.QUANTIFIER
            expecting = True
        elif (_is_word(text) and text not in _OPERATOR_WORDS) or _is_literal(text):
            if not expecting:
                return index, _Stop.NONE
            if text in _PREFIX_WORDS:
                if text in _BINDERS and _is_word(_text(tokens, index + 1)):
                    ranges += 1
                    colons += 1
            else:
                expecting = False
        else:
            expecting = True  #an operator, punctuation or a clause keyword
        index += 1
    return index, _Stop.NONE


#Fingerprint erasure


def _erase_loop_annotations(
    tokens: list[_Token], pairs: dict[int, int], index: int, erased: list[bool],
) -> None:
    """Erase `invariant` and `decreases` clauses between a loop's guard and its body block."""
    body, kind = _loop_header(tokens, pairs, index)
    if kind is not _Stop.BODY:
        return  #no recognisable body: keep everything (fail closed)
    clauses = []
    position = index + 1
    while position < body:
        if tokens[position].text in _LOOP_CLAUSES:
            clauses.append(position)
        position = pairs.get(position, position) + 1
    for clause, end in zip(clauses, clauses[1:] + [body]):
        if tokens[clause].text in _ERASED_LOOP_CLAUSES and _erasable(tokens, pairs, clause + 1, end):
            erased[clause:end] = [True] * (end - clause)


def _erase_assert(tokens: list[_Token], pairs: dict[int, int], index: int, erased: list[bool]) -> None:
    """Erase `assert <expr>;` (an `assert ... by { ... }` is kept)."""
    pending = 0  #nested `var` lets and statement-expressions, each closed by its own `;`
    position = index + 1
    while position < len(tokens):
        text = tokens[position].text
        if text == "by" or text in _CLOSERS:
            return
        if text in ("var", "assert", "reveal"):
            pending += 1
        elif text == ";":
            if not pending:
                if _erasable(tokens, pairs, index + 1, position):
                    erased[index:position + 1] = [True] * (position + 1 - index)
                return
            pending -= 1
        position = pairs.get(position, position) + 1


def _erasable(tokens: list[_Token], pairs: dict[int, int], start: int, end: int) -> bool:
    """True if ``tokens[start:end]`` is a plain expression with no proof block and no ambiguous brace.

    A top-level `{` that does not plainly open a display might be the real loop body, read as part of the
    annotation; erasing it would hide executable code, so the annotation is kept instead. Such a `{` is
    accepted only after a symbol operator (not `>`, `|` or `*`), after `in`/`then`/`else`/`assert` or a
    clause keyword, or as ``multiset{``/``iset{`` that does not follow `is` or `as`.
    """
    depth = 0
    for position in range(start, end):
        text = tokens[position].text
        if text in _PROOF_WORDS:
            return False
        if text == "forall" and _scan_expression(tokens, pairs, position + 1, quantifier=True)[1] is not (
            _Stop.QUANTIFIER
        ):
            return False  #a forall statement inside an expression
        if text == "{" and depth == 0 and not _is_attribute(tokens, position):
            if not _opens_display(tokens, position):
                return False
        if text in _DELIMITERS:
            depth += 1
        elif text in _CLOSERS:
            depth -= 1
    return True


def _opens_display(tokens: list[_Token], index: int) -> bool:
    previous = _text(tokens, index - 1)
    if _text(tokens, index + 1) == "case":
        return False
    if previous in ("multiset", "iset"):
        return _text(tokens, index - 2) not in ("is", "as")
    if _is_word(previous) or _is_literal(previous):
        return previous in _DISPLAY_AFTER
    return bool(previous) and previous not in _CLOSERS and previous not in ("|", ">", "*")


def validate_body(body: str) -> None:
    """Require one block so a reply cannot change the contract or append declarations."""
    tokens = _tokenize(body)
    if not tokens or tokens[0].text != "{" or _matching_delimiters(tokens).get(0) != len(tokens) - 1:
        raise ValueError("Return just the body with one outer pair of braces.")
    if any(t.text == "{" and u.text == ":" for t, u in zip(tokens, tokens[1:])):
        raise ValueError("Attributes are outside the benchmark subset.")
