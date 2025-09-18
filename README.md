Name: Ahmed Al-obaidi
ID:101259592
COURSE: COMP 3005

# Relational Algebra Query Processor (from scratch)

A small system that reads relation definitions and a relational algebra query, parses it into an AST, executes the plan, and prints results. No pandas—operations are implemented manually with loops/sets.

## Supported

- Selection: `select <predicate> ( <expr> )`
  - Predicates like `Attr op literal` with `and`/`or` (no parens inside predicates).
  - Ops: `= != < <= > >=`, numbers or quoted strings.
- Projection: `project A,B,... ( <expr> )` (set semantics → duplicate removal)
- Join (equi): `join <expr> , <expr> on A = B`
- Set ops: `union(<expr>,<expr>)`, `intersect(...)`, `minus(...)`  
  _(Schemas must match exactly: same column names and order.)_
- Grouping parentheses around any sub-expression.

## Run

```bash
python3 ra_processor.py sample_relations.txt
# or override without editing the file:
python3 ra_processor.py sample_relations.txt --query "project Name ( select Age > 29 ( Employees ) )"
```

# Selection + projection

python3 ra_processor.py sample_relations.txt --query "project Name ( select Age > 29 ( Employees ) )"

# Join (Employees → EmpDept → Departments)

python3 ra_processor.py sample_relations.txt --query "project Name,Dept ( join ( join Employees , EmpDept on EID = EID ) , Departments on DID = DID )"

# Set operations (schemas match)

python3 ra_processor.py sample_relations.txt --query "intersect( project Name ( Employees ) , project Name ( select Age > 29 ( Employees ) ) )"
python3 ra_processor.py sample_relations.txt --query "minus( project Name ( Employees ) , project Name ( select Age > 29 ( Employees ) ) )"
