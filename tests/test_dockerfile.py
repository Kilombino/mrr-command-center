"""The image copies every module the dashboard imports (1.7.8 shipped first without webhooks.py
and the container did not start)."""
import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def local_imports(path, seen):
    with open(path) as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else []
        for n in names:
            mod = n.split(".")[0] + ".py"
            if os.path.isfile(os.path.join(ROOT, mod)) and mod not in seen:
                seen.add(mod)
                local_imports(os.path.join(ROOT, mod), seen)
    return seen


class DockerfileCopiesEveryModule(unittest.TestCase):
    def test_copy_list(self):
        with open(os.path.join(ROOT, "Dockerfile")) as f:
            copied = set()
            for line in f:
                m = re.match(r"COPY\s+(.+)\s+\./\s*$", line)
                if m:
                    copied |= set(m.group(1).split())
        needed = local_imports(os.path.join(ROOT, "dashboard.py"), {"dashboard.py"})
        self.assertIn("webhooks.py", needed)
        self.assertEqual(sorted(needed - copied), [])


if __name__ == "__main__":
    unittest.main()
