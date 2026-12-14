"""Freeze the source-level contract of a standalone Dafny method."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .._dafny_process import run_dafny


class SpecificationError(ValueError):
    """A source could not be safely split into protected and editable regions."""


@dataclass(frozen=True)
class FrozenSpecification:
    """Reviewed signature, ordered clauses, helper definitions, and their digest."""

    method_name: str
    signature: str
    clauses: tuple[tuple[str, str], ...]
    dependencies: tuple[tuple[str, str], ...]
    sha256: str


@dataclass(frozen=True)
class SpecificationCheck:
    """Changed protected components or an error if comparison was unavailable."""

    preserved: bool
    changes: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class _Token:
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class _Declaration:
    kind: str
    name: str
    start: int
    header: tuple[_Token, ...]
    body: _Token


_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*|@"(?:[^"]|"")*"|"(?:[^"\\\r\n]|\\[^\r\n])*"|'(?:[^'\\\r\n]|\\[^\r\n])*'"""
    r"""|[a-zA-Z_?][a-zA-Z0-9_?']*|\s+|.""",
    re.DOTALL,
)
_COMMENT_BOUNDARY = re.compile(r"/\*|\*/")
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_?']*")
_DELIMITERS = {"(": ")", "[": "]", "{": "}"}
_CLAUSES = ("requires", "ensures", "modifies", "reads", "decreases")
_KINDS = {"method", "predicate", "function"}
_DECLARATION_KEYWORDS = _KINDS | {
    "ghost", "opaque", "static", "include", "import", "export", "module", "abstract", "class", "trait",
    "datatype", "codatatype", "type", "newtype", "const", "var", "lemma", "iterator", "twostate", "least", "greatest",
}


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
                raise SpecificationError("Unterminated block comment")
        elif value in ('"', "'") or (value == "@" and source[position:position + 1] == '"'):
            raise SpecificationError("Unterminated string or character literal")
        elif not value.isspace() and not value.startswith("//"):
            tokens.append(_Token(value, match.start(), position))
    return tokens


def _matching_delimiters(tokens: list[_Token]) -> dict[int, int]:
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


def _is_attribute(tokens: list[_Token], index: int) -> bool:
    return tokens[index].text == "{" and tokens[index + 1].text == ":"


def _declarations(tokens: list[_Token], pairs: dict[int, int]) -> list[_Declaration]:
    declarations = []
    header: list[_Token] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        closing = pairs.get(index, index)
        if token.text == "{" and not _is_attribute(tokens, index):
            # In this subset the only ungrouped, non-attribute braces delimit a declaration body.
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
            body = _Token("{", token.start, tokens[closing].end)
            declarations.append(_Declaration(kind, header[name_index].text, header[0].start, tuple(header), body))
            header.clear()
        else:
            if token.text == "{":
                token = _Token("{:", token.start, tokens[closing].end)
            header.append(token)
        index = closing + 1
    if header:
        raise SpecificationError("Unsupported top-level source or missing declaration body")
    if sum(decl.kind == "method" for decl in declarations) != 1:
        raise SpecificationError("Expected exactly one standalone method with a body")
    if len({decl.name for decl in declarations}) != len(declarations):
        raise SpecificationError("Duplicate top-level declaration name")
    return declarations


def _parsed_source(source: str) -> str:
    try:
        with TemporaryDirectory(prefix="dafny-specification-") as directory:
            original = Path(directory) / "source.dfy"
            parsed = Path(directory) / "parsed.dfy"
            original.write_bytes(source.encode("utf-8"))
            result = run_dafny(["resolve", "--print", str(parsed), str(original)], timeout=30)
            if result.exit_code != 0 or result.timed_out or result.error is not None:
                reason = result.error or result.stderr.strip() or result.stdout.strip() or "no diagnostics"
                if result.timed_out:
                    reason = f"resolution timed out. {reason}"
                raise SpecificationError(f"Dafny could not resolve the source: {reason}")
            return parsed.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SpecificationError(f"Could not read or write the Dafny parser input or output: {exc}") from exc


def _confirm_bodies(source: str, declarations: list[_Declaration]) -> None:
    parsed = _parsed_source(source)
    tokens = _tokenize(parsed)
    parsed_declarations = _declarations(tokens, _matching_delimiters(tokens))
    if [(decl.kind, decl.name) for decl in declarations] != [
        (decl.kind, decl.name) for decl in parsed_declarations
    ]:
        raise SpecificationError("Dafny parsed a different top-level declaration structure")
    # Dafny 4.11 prints actual top-level bodies at column zero. This distinguishes a
    # body from a braced expression in the final clause of a bodyless declaration.
    if any(decl.body.start == 0 or parsed[decl.body.start - 1] != "\n" for decl in parsed_declarations):
        raise SpecificationError("Could not identify all declaration bodies in Dafny's parsed source")


def _check_loop_termination(tokens: list[_Token], pairs: dict[int, int], body: _Token) -> None:
    for index, token in enumerate(tokens):
        if body.start < token.start < body.end and token.text == "decreases":
            measure = index + 1
            while measure in pairs and _is_attribute(tokens, measure):
                measure = pairs[measure] + 1
            if tokens[measure].text == "*":
                raise SpecificationError("Loop-level 'decreases *' disables termination checking")


def freeze_specification(original_source: str) -> FrozenSpecification:
    """Freeze reviewed Dafny source text using the installed Dafny parser."""
    tokens = _tokenize(original_source)
    if any(token.text == "include" for token in tokens):
        raise SpecificationError("Dafny includes are outside the supported standalone source structure")
    pairs = _matching_delimiters(tokens)
    declarations = _declarations(tokens, pairs)
    method = next(decl for decl in declarations if decl.kind == "method")
    _check_loop_termination(tokens, pairs, method.body)
    _confirm_bodies(original_source, declarations)

    starts = [token for token in method.header if token.text in _CLAUSES] + [method.body]
    signature = original_source[method.start:starts[0].start].rstrip()
    clauses = tuple(
        (token.text, original_source[token.start:following.start].rstrip())
        for token, following in zip(starts, starts[1:])
    )
    dependencies = tuple(
        (decl.name, original_source[decl.start:decl.body.end]) for decl in declarations if decl.kind != "method"
    )
    protected = json.dumps((signature, clauses, dependencies), ensure_ascii=True).encode("utf-8")
    return FrozenSpecification(method.name, signature, clauses, dependencies, sha256(protected).hexdigest())


def check_specification(frozen: FrozenSpecification, candidate_source: str) -> SpecificationCheck:
    """Compare a candidate with the original frozen contract and report changes."""
    try:
        candidate = freeze_specification(candidate_source)
    except SpecificationError as exc:
        return SpecificationCheck(False, error=str(exc))

    changes = []
    if frozen.signature != candidate.signature:
        changes.append("signature")
    for kind in _CLAUSES:
        before = [text for clause, text in frozen.clauses if clause == kind]
        after = [text for clause, text in candidate.clauses if clause == kind]
        if before != after:
            changes.append(kind)
    if frozen.clauses != candidate.clauses and not any(kind in changes for kind in _CLAUSES):
        changes.append("clause_order")

    before_definitions = dict(frozen.dependencies)
    after_definitions = dict(candidate.dependencies)
    changed_dependencies = [
        f"dependency:{name}" for name in before_definitions.keys() | after_definitions.keys()
        if before_definitions.get(name) != after_definitions.get(name)
    ]
    changes.extend(sorted(changed_dependencies))
    if frozen.dependencies != candidate.dependencies and not changed_dependencies:
        changes.append("dependency_order")
    return SpecificationCheck(not changes, tuple(changes))
