"""Checks for the single-method subset used by the benchmarks. Dafny handles syntax."""

import re


#Keep literals and multi-character operators together when comparing two programs.
TOKEN = re.compile(
    r"""//[^\r\n]*|/\*|@"(?:[^"]|"")*"|"(?:[^"\\\r\n]|\\[^\r\n])*"|'(?:[^'\\\r\n]|\\[^\r\n])*'"""
    r"""|0[xX][0-9a-fA-F_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?|[a-zA-Z_?][a-zA-Z0-9_?']*"""
    r"""|<==>|==>|<==|::|:=|:\||==|!=|<=|>=|&&|\|\||=>|\.\.|!!|[ \t\r\n\f\v]+|.""",
    re.DOTALL,
)
COMMENT = re.compile(r"/\*|\*/")
CLOSE = {"(": ")", "[": "]", "{": "}"}
FORBIDDEN = {
    "assume", "expect", "print", "extern", "include", "import", "module", "class",
    "trait", "iterator", "lemma", "function", "predicate", "@",
}


def tokens(source: str):
    pos = 0
    while pos < len(source):
        match = TOKEN.match(source, pos)
        word = match[0]
        pos = match.end()
        if word == "/*":
            #Block comments in Dafny can nest.
            depth = 1
            for marker in COMMENT.finditer(source, pos):
                depth += 1 if marker[0] == "/*" else -1
                if depth == 0:
                    pos = marker.end()
                    break
            else:
                raise ValueError("Unclosed comment")
        elif word in ('"', "'"):
            raise ValueError("Unclosed literal")
        elif not word.startswith("//") and word[0] not in " \t\r\n\f\v":
            yield word


def validate_body(body: str) -> None:
    """The caller supplies the header. Allow exactly one block after it."""
    stack = []
    previous = None
    for word in tokens(body):
        if not stack and (previous or word != "{"):
            raise ValueError("Return just one method body in braces.")
        if word == "method" or (previous == "{" and word == ":"):
            raise ValueError("Extra methods and attributes are not allowed.")
        if word in CLOSE:
            stack.append(CLOSE[word])
        elif word in CLOSE.values() and (not stack or stack.pop() != word):
            raise ValueError(f"Unexpected {word}")
        previous = word
    if stack or not previous:
        raise ValueError("Expected a complete method body.")


def check_integrity(source: str) -> None:
    """Reject proof shortcuts in both imported programs and generated answers."""
    previous = None
    for word in tokens(source):
        if word in FORBIDDEN or (previous == "{" and word == ":"):
            raise ValueError(f"Unsupported Dafny token: {word}")
        if previous == "decreases" and word == "*":
            raise ValueError("Termination checking must stay enabled.")
        if not word.isascii() and not word.startswith(('"', "'", '@"')):
            raise ValueError("Use ASCII identifiers and operators.")
        previous = word


def executable_fingerprint(source: str) -> tuple[str, ...]:
    """Ignore plain assertions and loop annotations, keeping guards and updates."""
    result = []
    loop_header = False
    skipping = None
    for word in tokens(source):
        if skipping == "assert":
            if word == ";":
                skipping = None
                continue
            if word not in {"by", "calc", "ghost", "ensures"}:
                continue
            skipping = None
        if skipping == "loop":
            #Stop at the first brace, even for an ambiguous set expression.
            if word not in {"{", "}", ";", "modifies", "by", "calc", "ghost"}:
                continue
            skipping = None

        if word in {"while", "for"}:
            loop_header = True
        elif word in {"{", "}", ";"}:
            loop_header = False

        if word == "assert":
            skipping = "assert"
        elif loop_header and word in {"invariant", "decreases"}:
            skipping = "loop"
        else:
            result.append(word)
    return tuple(result)
