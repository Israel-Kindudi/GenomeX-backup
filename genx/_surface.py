import ast, pathlib, sys
target = pathlib.Path(sys.argv[1])
t = ast.parse(target.read_text(encoding="utf-8"))
for n in t.body:
    if isinstance(n, ast.ClassDef):
        bases = ",".join(ast.unparse(b) for b in n.bases)
        print("class " + n.name + "(" + bases + ")")
    elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
        ret = (" -> " + ast.unparse(n.returns)) if n.returns else ""
        print("def " + n.name + ast.unparse(n.args) + ret)
    elif isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
        if n.targets[0].id == "MESSAGE_TYPES":
            print("MESSAGE_TYPES =", ast.unparse(n.value))
