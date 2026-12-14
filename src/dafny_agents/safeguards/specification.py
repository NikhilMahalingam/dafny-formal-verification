"""Freeze the source-level contract of a standalone Dafny method."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .._dafny_process import run_dafny
from .syntax import (
    Declaration,
    SpecificationError,
    Token,
    is_attribute,
    matching_delimiters,
    parse_declarations,
    tokenize,
)


_CLAUSES = ("requires", "ensures", "modifies", "reads", "decreases")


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


def _confirm_bodies(source: str, declarations: list[Declaration]) -> None:
    parsed = _parsed_source(source)
    tokens = tokenize(parsed)
    parsed_declarations = parse_declarations(tokens, matching_delimiters(tokens))
    if [(decl.kind, decl.name) for decl in declarations] != [
        (decl.kind, decl.name) for decl in parsed_declarations
    ]:
        raise SpecificationError("Dafny parsed a different top-level declaration structure")
    #Dafny 4.11 prints actual top-level bodies at column zero. This distinguishes a
    #body from a braced expression in the final clause of a bodyless declaration.
    if any(decl.body.start == 0 or parsed[decl.body.start - 1] != "\n" for decl in parsed_declarations):
        raise SpecificationError("Could not identify all declaration bodies in Dafny's parsed source")


def _check_loop_termination(tokens: list[Token], pairs: dict[int, int], body: Token) -> None:
    for index, token in enumerate(tokens):
        if body.start < token.start < body.end and token.text == "decreases":
            measure = index + 1
            while measure in pairs and is_attribute(tokens, measure):
                measure = pairs[measure] + 1
            if tokens[measure].text == "*":
                raise SpecificationError("Loop-level 'decreases *' disables termination checking")


def freeze_specification(original_source: str) -> FrozenSpecification:
    """Freeze reviewed Dafny source text using the installed Dafny parser."""
    tokens = tokenize(original_source)
    if any(token.text == "include" for token in tokens):
        raise SpecificationError("Dafny includes are outside the supported standalone source structure")
    pairs = matching_delimiters(tokens)
    declarations = parse_declarations(tokens, pairs)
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
