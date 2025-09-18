from dataclasses import dataclass
from typing import List, Tuple, Any, Dict, Optional
import re
import sys
import operator
import shlex
import argparse


# ==============================
# Data model
# ==============================

@dataclass
class Relation:
    name: str
    schema: List[str]
    rows: List[Tuple[Any, ...]]

    def __post_init__(self):
        for r in self.rows:
            if len(r) != len(self.schema):
                raise ValueError(
                    f"Row length {len(r)} != schema length {len(self.schema)} "
                    f"for relation {self.name}: {r}"
                )

# ==============================
# Utilities
# ==============================

def _strip_comments(text: str) -> str:
    out_lines = []
    for line in text.splitlines():
        if '//' in line:
            line = line.split('//', 1)[0]
        out_lines.append(line)
    return '\n'.join(out_lines)

def _coerce_literal(tok: str) -> Any:
    tok = tok.strip()
    if tok == '':
        return ''
    if (tok.startswith('"') and tok.endswith('"')) or (tok.startswith("'") and tok.endswith("'")):
        return tok[1:-1]
    try:
        return int(tok)
    except ValueError:
        pass
    try:
        return float(tok)
    except ValueError:
        pass
    return tok

def _split_csv_respecting_quotes(s: str) -> List[str]:
    parts = []
    buf = []
    in_single = False
    in_double = False
    for ch in s:
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif ch == ',' and not in_single and not in_double:
            parts.append(''.join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append(''.join(buf).strip())
    return parts

# ==============================
# Relation parser
# ==============================

_rel_block_re = re.compile(
    r"(?P<name>[A-Za-z_]\w*)\s*\(\s*(?P<schema>[^)]*?)\s*\)\s*=\s*\{\s*(?P<body>.*?)\s*\}",
    flags=re.DOTALL,
)

def parse_relations(text: str) -> Dict[str, Relation]:
    cleaned = _strip_comments(text)
    rels: Dict[str, Relation] = {}

    for m in _rel_block_re.finditer(cleaned):
        name = m.group('name')
        schema_raw = m.group('schema').strip()
        schema = [col.strip() for col in _split_csv_respecting_quotes(schema_raw) if col.strip()]
        if not schema:
            raise ValueError(f'Empty schema for relation {name}.')

        body = m.group('body').strip()

        # split rows by newline or semicolon outside quotes
        raw_rows = []
        buf = []
        in_single = in_double = False
        for ch in body:
            if ch == "'" and not in_double:
                in_single = not in_single
                buf.append(ch)
            elif ch == '"' and not in_single:
                in_double = not in_double
                buf.append(ch)
            elif ch in ['\n', ';'] and not in_single and not in_double:
                raw = ''.join(buf).strip()
                if raw:
                    raw_rows.append(raw)
                buf = []
            else:
                buf.append(ch)
        last = ''.join(buf).strip()
        if last:
            raw_rows.append(last)

        rows: List[Tuple[Any, ...]] = []
        for line in raw_rows:
            if not line:
                continue
            fields = _split_csv_respecting_quotes(line)
            if len(fields) != len(schema):
                raise ValueError(
                    f'Row has {len(fields)} fields but schema has {len(schema)} in {name}: {line}'
                )
            rows.append(tuple(_coerce_literal(f) for f in fields))

        rels[name] = Relation(name=name, schema=schema, rows=rows)

    if not rels:
        raise ValueError("No relations found. Make sure your input matches 'Name (A,B)= { ... }' format.")
    return rels

# ==============================
# Pretty printing
# ==============================

def format_relation_as_table(rel: Relation) -> str:
    cols = rel.schema
    widths = [len(c) for c in cols]
    for row in rel.rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    lines = []
    header = ' | '.join(str(c).ljust(widths[i]) for i, c in enumerate(cols))
    sep = '-+-'.join('-' * widths[i] for i in range(len(cols)))
    lines.append(header)
    lines.append(sep)
    for row in rel.rows:
        lines.append(' | '.join(str(row[i]).ljust(widths[i]) for i in range(len(cols))))
    return '\n'.join(lines)

def dump_relations(rels: Dict[str, Relation]) -> str:
    out = []
    for name, rel in rels.items():
        out.append(f"{name} ({', '.join(rel.schema)}) = {{")
        for row in rel.rows:
            out.append('  ' + ', '.join(repr(x) if isinstance(x, str) else str(x) for x in row))
        out.append('}\n')
        out.append(format_relation_as_table(rel))
        out.append('\n')
    return '\n'.join(out)

# ==============================
# Core operations
# ==============================

_ops = {
    "=": operator.eq, "!=": operator.ne,
    "<": operator.lt, "<=": operator.le,
    ">": operator.gt, ">=": operator.ge
}

def _eval_predicate(row: Dict[str, Any], expr: str) -> bool:
    """
    Boolean expression evaluator for simple predicates:

      Attr op literal [ (and|or) Attr op literal ... ]

    - Attr: identifier [A-Za-z_]\w*
    - op: one of = != < <= > >=
    - literal: number (int/float) or quoted string ('...' or "...")
    - No parentheses or NOT; evaluated left-to-right with and/or.
    """

    # Tokenize robustly (respects quotes on macOS as well)
    tokens = shlex.split(expr.strip())
    if not tokens:
        return True  # empty condition = true

    def eval_clause(attr: str, op: str, lit: str) -> bool:
        if attr not in row:
            raise ValueError(f"Unknown column {attr}")
        left = row[attr]
        right = _coerce_literal(lit)
        if op not in _ops:
            raise ValueError(f"Bad operator {op}")
        return _ops[op](left, right)

    i = 0
    n = len(tokens)

    # We expect: clause ([and|or] clause)*
    if n < 3:
        raise ValueError("Bad predicate syntax")

    # first clause
    attr = tokens[i]; op = tokens[i+1]; lit = tokens[i+2]
    result = eval_clause(attr, op, lit)
    i += 3

    # remaining clauses with and/or
    while i < n:
        if i + 3 > n:
            raise ValueError("Bad predicate syntax")
        boolop = tokens[i].lower()
        if boolop not in ("and", "or"):
            raise ValueError("Bad predicate syntax")
        attr = tokens[i+1]; op = tokens[i+2]; lit = tokens[i+3]
        rhs = eval_clause(attr, op, lit)
        result = (result and rhs) if boolop == "and" else (result or rhs)
        i += 4

    return result
def select(rel: Relation, condition: str) -> Relation:
    new_rows = []
    for tup in rel.rows:
        row_dict = dict(zip(rel.schema, tup))
        if _eval_predicate(row_dict, condition):
            new_rows.append(tup)
    return Relation(name=f"{rel.name}_sel", schema=rel.schema[:], rows=new_rows)

def project(rel: Relation, attrs: List[str]) -> Relation:
    for a in attrs:
        if a not in rel.schema:
            raise ValueError(f"Unknown column {a}")
    idxs = [rel.schema.index(a) for a in attrs]
    new_rows = [tuple(row[i] for i in idxs) for row in rel.rows]
    # remove duplicates (projection is set semantics)
    seen = set()
    dedup = []
    for r in new_rows:
        if r not in seen:
            seen.add(r)
            dedup.append(r)
    return Relation(name=f"{rel.name}_proj", schema=attrs[:], rows=dedup)

def _disambiguate_join_schema(left: Relation, right: Relation) -> Tuple[List[str], List[int], List[str]]:
    """
    Build output schema for join:
    - Keep left column names as-is
    - For right columns that collide, prefix with right relation name
    Returns (out_schema, right_index_map, right_names_out)
    """
    out_schema = left.schema[:]
    right_names_out = []
    left_set = set(left.schema)
    for col in right.schema:
        if col in left_set:
            new_name = f"{right.name}.{col}"
        else:
            new_name = col
        right_names_out.append(new_name)
        out_schema.append(new_name)
    return out_schema, list(range(len(right.schema))), right_names_out

def join_equi(left: Relation, right: Relation, left_attr: str, right_attr: str) -> Relation:
    if left_attr not in left.schema:
        raise ValueError(f"Join attribute {left_attr} not in left schema")
    if right_attr not in right.schema:
        raise ValueError(f"Join attribute {right_attr} not in right schema")
    li = left.schema.index(left_attr)
    ri = right.schema.index(right_attr)

    out_schema, _, _ = _disambiguate_join_schema(left, right)
    out_rows: List[Tuple[Any, ...]] = []

    # nested loops (simple & fine for this project)
    for lrow in left.rows:
        lk = lrow[li]
        for rrow in right.rows:
            if lk == rrow[ri]:
                # merge rows
                merged = list(lrow) + list(rrow)
                out_rows.append(tuple(merged))

    return Relation(name=f"{left.name}_join_{right.name}", schema=out_schema, rows=out_rows)

def _schemas_equal(a: Relation, b: Relation) -> bool:
    return a.schema == b.schema

def union(a: Relation, b: Relation) -> Relation:
    if not _schemas_equal(a, b):
        raise ValueError("Union requires identical schemas (names and order).")
    seen = set()
    out_rows = []
    for r in a.rows + b.rows:
        if r not in seen:
            seen.add(r)
            out_rows.append(r)
    return Relation(name=f"{a.name}_union_{b.name}", schema=a.schema[:], rows=out_rows)

def intersect(a: Relation, b: Relation) -> Relation:
    if not _schemas_equal(a, b):
        raise ValueError("Intersect requires identical schemas (names and order).")
    set_a = set(a.rows)
    out_rows = [r for r in b.rows if r in set_a]
    return Relation(name=f"{a.name}_intersect_{b.name}", schema=a.schema[:], rows=out_rows)

def minus(a: Relation, b: Relation) -> Relation:
    if not _schemas_equal(a, b):
        raise ValueError("Minus requires identical schemas (names and order).")
    set_b = set(b.rows)
    out_rows = [r for r in a.rows if r not in set_b]
    return Relation(name=f"{a.name}_minus_{b.name}", schema=a.schema[:], rows=out_rows)

# ==============================
# Query tokenizer & AST
# ==============================

TOKEN_RE = re.compile(
    r"""
    \s*
    (
        [A-Za-z_]\w*                |   # identifiers/keywords
        "[^"]*"                     |   # double-quoted string
        '[^']*'                     |   # single-quoted string
        >=|<=|!=|=|<|>              |   # operators
        \(|\)|,                     |   # punctuation
        [+-]?\d+(?:\.\d+)?              # number (int/float)
    )
    """,
    re.VERBOSE
)
class TokenStream:
    def __init__(self, s: str):
        self.tokens = [t for t in TOKEN_RE.findall(s) if t.strip() != ""]
        self.i = 0

    def peek(self) -> Optional[str]:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def pop(self, expected: Optional[str] = None) -> str:
        if self.i >= len(self.tokens):
            raise ValueError("Unexpected end of input")
        t = self.tokens[self.i]
        if expected is not None and t != expected:
            raise ValueError(f"Expected '{expected}' but got '{t}'")
        self.i += 1
        return t

    def pop_ident(self) -> str:
        t = self.pop()
        if not re.match(r"^[A-Za-z_]\w*$", t):
            raise ValueError(f"Expected identifier, got '{t}'")
        return t

# AST nodes
@dataclass
class Node: ...
@dataclass
class RelationRef(Node):
    name: str
@dataclass
class Select(Node):
    predicate: str
    source: Node
@dataclass
class Project(Node):
    attrs: List[str]
    source: Node
@dataclass
class Join(Node):
    left: Node
    right: Node
    left_attr: str
    right_attr: str
@dataclass
class Union(Node):
    left: Node
    right: Node
@dataclass
class Intersect(Node):
    left: Node
    right: Node
@dataclass
class Minus(Node):
    left: Node
    right: Node

# Grammar:
# expr := primary
# primary :=
#   select <predicate> ( expr )
# | project attr_list ( expr )
# | join expr , expr on IDENT = IDENT
# | union ( expr , expr )
# | intersect ( expr , expr )
# | minus ( expr , expr )
# | IDENT
#
# predicate := everything up to the next '(' (trimmed)
# attr_list := IDENT ( , IDENT )*

def parse_query(s: str) -> Node:
    ts = TokenStream(s)
    node = parse_expr(ts)
    if ts.peek() is not None:
        raise ValueError(f"Unexpected token at end: {ts.peek()}")
    return node

def parse_expr(ts: TokenStream) -> Node:
    t = ts.peek()
    if t is None:
        raise ValueError("Empty expression")

    # NEW: allow grouping parentheses around any sub-expression
    if t == "(":
        ts.pop("(")
        inner = parse_expr(ts)
        ts.pop(")")
        return inner

    # keywords
    if t.lower() == "select":
        ts.pop()  # select
        # predicate: slurp tokens until '('
        pred_parts = []
        while ts.peek() is not None and ts.peek() != "(":
            pred_parts.append(ts.pop())
        predicate = " ".join(pred_parts).strip()
        ts.pop("(")
        src = parse_expr(ts)
        ts.pop(")")
        return Select(predicate=predicate, source=src)

    if t.lower() == "project":
        ts.pop()
        # parse attr list until '('
        attrs = []
        while ts.peek() is not None and ts.peek() != "(":
            tok = ts.pop()
            if tok == ",":
                continue
            if not re.match(r"^[A-Za-z_]\w*$", tok):
                raise ValueError(f"Invalid attribute name '{tok}'")
            attrs.append(tok)
        if not attrs:
            raise ValueError("Projection needs at least one attribute")
        ts.pop("(")
        src = parse_expr(ts)
        ts.pop(")")
        return Project(attrs=attrs, source=src)

    if t.lower() == "join":
        ts.pop()  # join
        left = parse_expr(ts)
        ts.pop(",")
        right = parse_expr(ts)
        kw = ts.pop().lower()
        if kw != "on":
            raise ValueError("Expected 'on' after join operands")
        la = ts.pop_ident()
        ts.pop("=")
        ra = ts.pop_ident()
        return Join(left=left, right=right, left_attr=la, right_attr=ra)

    if t.lower() in ("union", "intersect", "minus"):
        kw = ts.pop().lower()
        ts.pop("(")
        left = parse_expr(ts)
        ts.pop(",")
        right = parse_expr(ts)
        ts.pop(")")
        if kw == "union":
            return Union(left, right)
        elif kw == "intersect":
            return Intersect(left, right)
        else:
            return Minus(left, right)

    # relation reference
    ident = ts.pop_ident()
    return RelationRef(ident)

# ==============================
# AST executor
# ==============================

def exec_node(node: Node, env: Dict[str, Relation]) -> Relation:
    if isinstance(node, RelationRef):
        if node.name not in env:
            raise ValueError(f"Unknown relation '{node.name}'")
        return env[node.name]

    if isinstance(node, Select):
        src = exec_node(node.source, env)
        return select(src, node.predicate)

    if isinstance(node, Project):
        src = exec_node(node.source, env)
        return project(src, node.attrs)

    if isinstance(node, Join):
        left = exec_node(node.left, env)
        right = exec_node(node.right, env)
        return join_equi(left, right, node.left_attr, node.right_attr)

    if isinstance(node, Union):
        a = exec_node(node.left, env)
        b = exec_node(node.right, env)
        return union(a, b)

    if isinstance(node, Intersect):
        a = exec_node(node.left, env)
        b = exec_node(node.right, env)
        return intersect(a, b)

    if isinstance(node, Minus):
        a = exec_node(node.left, env)
        b = exec_node(node.right, env)
        return minus(a, b)

    raise ValueError("Unknown node")

# ==============================
# CLI
# ==============================

def extract_query_line(text: str) -> Optional[str]:
    for line in text.splitlines():
        if line.strip().lower().startswith("query:"):
            return line.split(":", 1)[1].strip()
    return None

def main(argv: List[str]) -> int:
    if len(argv) >= 2:
        with open(argv[1], 'r', encoding='utf-8') as f:
            text = f.read()
    else:
        print('Reading from STDIN (end with Ctrl-D).')
        text = sys.stdin.read()

    rels = parse_relations(text)

    q = extract_query_line(text)
    if q:
        print("\n--- Running Query ---")
        print(q)
        ast = parse_query(q)
        result = exec_node(ast, rels)
        print("\nResult schema:", result.schema)
        print(format_relation_as_table(result))
    else:
        # fallback: just dump relations (as in Step 1)
        print(dump_relations(rels))
        print('✅ Parsed', len(rels), 'relation(s). (Add a "Query:" line to execute.)')

    return 0
def format_relation_literal(rel: Relation) -> str:
    lines = [f"{rel.name or 'Result'} = {{{', '.join(rel.schema)}"]
    for row in rel.rows:
        fields = []
        for v in row:
            fields.append(repr(v) if isinstance(v, str) else str(v))
        lines.append("  " + ", ".join(fields))
    lines.append("}")
    return "\n".join(lines)
def print_result_both_styles(rel: Relation) -> None:
    # Print a Relax-like literal, then a clean table
    print(format_relation_literal(rel))
    print()
    print(format_relation_as_table(rel))
def main(argv: List[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", help="path to .txt with relations & optional Query: line")
    parser.add_argument("--query", help="run this query instead of reading 'Query:' from the file")
    args = parser.parse_args(argv[1:])

    # Read input text (from file or stdin)
    if args.input:
        with open(args.input, 'r', encoding='utf-8') as f:
            text = f.read()
    else:
        print('Reading from STDIN (end with Ctrl-D).')
        text = sys.stdin.read()

    rels = parse_relations(text)

    # Decide which query to run: --query wins; else use Query: line; else dump relations
    q = args.query or extract_query_line(text)
    if q:
        print("\n--- Running Query ---")
        print(q)
        ast = parse_query(q)
        result = exec_node(ast, rels)
        print()
        print_result_both_styles(result)  # shows relation-literal + table
    else:
        print(dump_relations(rels))
        print('✅ Parsed', len(rels), 'relation(s). (Add a "Query:" line or use --query.)')

    return 0

if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
