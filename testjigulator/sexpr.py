"""Just enough S-expression handling for KiCad files: parse to nested lists, write back out.

Atoms are kept as written (a quoted string stays a Q, a bare word stays a str), so a file
read and written again keeps its meaning.
"""
import re


class Q(str):
    """A quoted string atom."""


_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))', re.S)


def loads(text):
    stack, cur = [], []
    for m in _TOKEN.finditer(text):
        if m.group(1):
            stack.append(cur)
            cur = []
        elif m.group(2):
            done, cur = cur, stack.pop()
            cur.append(done)
        elif m.group(3) is not None:
            cur.append(Q(re.sub(r"\\(.)", lambda e: {"n": "\n", "t": "\t"}.get(e.group(1), e.group(1)), m.group(3))))
        elif m.group(4):
            cur.append(m.group(4))
    return cur[0]


def _atom(a):
    if isinstance(a, Q):
        return '"%s"' % a.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    if isinstance(a, float):
        return ("%.4f" % a).rstrip("0").rstrip(".") if a != int(a) else str(int(a))
    return str(a)


def dumps(node, indent=0):
    """KiCad's layout: a list of atoms stays on one line, anything with sub-lists is broken up."""
    if not isinstance(node, list):
        return _atom(node)
    if not any(isinstance(n, list) for n in node):
        return "(" + " ".join(_atom(n) for n in node) + ")"
    head = [n for n in node if not isinstance(n, list)]
    pad = "\t" * (indent + 1)
    lines = ["(" + " ".join(_atom(n) for n in head)]
    lines += [pad + dumps(n, indent + 1) for n in node if isinstance(n, list)]
    return "\n".join(lines) + "\n" + "\t" * indent + ")"


def find(node, key):
    """Sub-lists of `node` whose head is `key`."""
    return [n for n in node if isinstance(n, list) and n and n[0] == key]


def first(node, key):
    found = find(node, key)
    return found[0] if found else None
