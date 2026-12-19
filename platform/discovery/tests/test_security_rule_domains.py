"""The relation rule's `source`/`target` sub-domains are each one balanced prefix tree: no term
is left over to narrow every branch (a short `&` count over-hides)."""

import ast
from pathlib import Path
from xml.etree import ElementTree

RULE = Path(__file__).resolve().parents[1] / "security" / "discovery_relation_security.xml"


def test_each_relation_rule_sub_domain_leaves_no_term_over():
    fields = [f for f in ElementTree.parse(RULE).iter("field") if f.get("name") == "domain_force"]
    adopt = next(f for f in fields if "client_ids" in (f.text or ""))
    outer = ast.parse(adopt.text or "", mode="eval").body
    assert isinstance(outer, ast.List) and len(outer.elts) == 2
    for term in outer.elts:
        assert isinstance(term, ast.Tuple)
        name, _, sub = term.elts
        assert isinstance(sub, ast.List)
        ops = sum(isinstance(t, ast.Constant) for t in sub.elts)
        assert len(sub.elts) - ops == ops + 1, ast.literal_eval(name)
