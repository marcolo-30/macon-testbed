"""The agent overrides SPADE internals; check they still match the installed SPADE.

SPADE 4.2+ calls Agent._async_connect(timeout=...): an override without that
parameter crashed every agent at start-up while the other tests (no XMPP) passed.
Needs spade installed (the agent image). Run from agent/:
    python -m unittest discover -s tests -v
"""
import ast
import inspect
import os
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import spade.agent
except ImportError:  # pragma: no cover - outside the agent image
    spade = None


def _override_args(cls_name, method):
    tree = ast.parse(open(os.path.join(AGENT_DIR, "agent.py")).read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            for item in node.body:
                if isinstance(item, ast.AsyncFunctionDef) and item.name == method:
                    return item.args
    raise AssertionError(f"{cls_name}.{method} not found in agent.py")


@unittest.skipIf(spade is None, "spade not installed")
class AsyncConnectOverride(unittest.TestCase):
    def test_accepts_every_argument_of_the_base_class(self):
        args = _override_args("ClusterAgent", "_async_connect")
        if args.vararg and args.kwarg:
            return  # forwards everything
        names = {a.arg for a in args.args + args.kwonlyargs}
        base = inspect.signature(spade.agent.Agent._async_connect).parameters
        missing = [p for p in base if p != "self" and p not in names]
        self.assertEqual(missing, [], "ClusterAgent._async_connect lacks parameters "
                         "that spade.agent.Agent._async_connect takes")


if __name__ == "__main__":
    unittest.main()
