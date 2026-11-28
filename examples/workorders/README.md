# Work orders reference application

**WO-001** requires an operator to create a work order, assign it to a staff
member, and read the same assignment in a new process. An uninitialized
database, a missing order, or a blank title or assignee must yield a failing
command without creating an assignment. Python and SQLite keep this pilot small
enough to exercise the delivery workflow with only standard-library tools.

From the repository root, build and try the artifact in a disposable directory
using Bash:

```bash
stage=$(mktemp -d)
python -m zipapp examples/workorders/app -o "$stage/workorders.pyz"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" migrate
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" create "Replace filter"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" assign 1 "Sam"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" show 1
```

The `workorders-e2e` check in the committed verification policy builds the
artifact and runs the workflow from outside the source checkout. It also checks
input failures and refusal to migrate a newer database schema.

```bash
python -m unittest discover -s examples/workorders/tests -v
```
