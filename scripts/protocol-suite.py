#!/usr/bin/env python3
"""Smithy's protocol compliance tests for the generated clients (#5).

Generates, from Smithy's AWS protocol test models (smithy-aws-protocol-tests at SMITHY_PIN):
- tests/protocol/<mod>.ei: a client for each test service, made by scripts/codegen.py;
- tests/protocol_<mod>_test.ei and .out: each `httpRequestTests` and `httpResponseTests` case
  that applies to clients, run through the client with a `Config.with_sender` that checks the
  request, or returns the response, in place of the network.

usage: protocol-suite.py <protocol-tests.json>

where protocol-tests.json is the test models as one JSON AST, flattened, which eider-smithy's
smithy-ast writes:

  ei run ../eider-smithy/scripts/smithy-ast.ei -- --flatten protocol-tests.json \\
      $(find <smithy>/smithy-aws-protocol-tests/model <smithy>/smithy-protocol-tests/model -name '*.smithy' | sort)
"""
import decimal
import importlib.util
import json
import os
import re
import sys

SMITHY_PIN = "3109c8e7815d26375dc8f123afc6edff31f8defc"

SERVICES = {
    # module: (service, protocol)
    "json10": ("aws.protocoltests.json10#JsonRpc10", "aws.protocols#awsJson1_0"),
    "json11": ("aws.protocoltests.json#JsonProtocol", "aws.protocols#awsJson1_1"),
    "query": ("aws.protocoltests.query#AwsQuery", "aws.protocols#awsQuery"),
    "restjson": ("aws.protocoltests.restjson#RestJson", "aws.protocols#restJson1"),
    "restxml": ("aws.protocoltests.restxml#RestXml", "aws.protocols#restXml"),
}

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.join(here, "..")
spec = importlib.util.spec_from_file_location("codegen", os.path.join(here, "codegen.py"))
cg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cg)


class Skip(Exception):
    pass


# Cases left out, with the reason (each prints `skip <id>: <reason>`).
SKIP = {
    "AwsJson10ClientPopulatesDefaultValuesInInput": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "AwsJson10ClientPopulatesDefaultsValuesWhenMissingInResponse": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "AwsJson10ClientPopulatesNestedDefaultValuesWhenMissing": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "AwsJson10ClientPopulatesNestedDefaultsWhenMissingInResponseBody": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "AwsJson10ClientErrorCorrectsWithDefaultValuesWhenServerFailsToSerializeRequiredValues": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "RestJsonClientPopulatesDefaultValuesInInput": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "RestJsonClientPopulatesDefaultsValuesWhenMissingInResponse": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "RestJsonClientPopulatesNestedDefaultValuesWhenMissing": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "RestJsonClientPopulatesNestedDefaultsWhenMissingInResponseBody": "@default values are not filled in (members with a default are Option; eider-smithy#5)",
    "serializes_empty_list_shapes": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "serializes_empty_map_shapes": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "EmptyQueryLists": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "RestJsonListsEmpty": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "XmlEmptyLists": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "XmlEmptyMaps": "collections are plain values, so an empty one is never sent (eider-smithy#5)",
    "QueryProtocolIdempotencyTokenAutoFill": "the case wants a fixed idempotency token; tokens are random",
    "RestJsonQueryIdempotencyTokenAutoFill": "the case wants a fixed idempotency token; tokens are random",
    "QueryIdempotencyTokenAutoFill": "the case wants a fixed idempotency token; tokens are random",
    "RestJsonConstantQueryString": "a bare `?key` in the URI is sent as `key=` (the same to a server)",
    "ConstantQueryString": "a bare `?key` in the URI is sent as `key=` (the same to a server)",
}


class Cases:
    """Writes one protocol's test program."""

    def __init__(self, g, mod, proto):
        self.g = g
        self.mod = mod
        self.proto = proto
        self.fns = []      # Eider functions
        self.calls = []    # main's lines
        self.expect = []   # the .out lines
        self.n = 0
        self.names = set(g.types.values())

    # ------------------------------------------------------------ values

    def q(self, ety):
        """A type as the test module names it: generated types are svc.<Name>."""
        return re.sub(r"[A-Za-z_][A-Za-z0-9_]*", lambda m: "svc." + m.group(0) if m.group(0) in self.names else m.group(0), ety)

    def zero(self, sid):
        k = self.g.kind(sid)
        if k == "structure":
            return self.val(sid, {})
        if k == "union":
            return 'svc.%s_Unknown(String.from(""))' % self.g.type_name(sid)
        return self.g.zero(sid)

    def val(self, sid, node):
        g = self.g
        k = g.kind(sid)
        if node is None:
            raise Skip("a null value")
        if k in ("string", "enum"):
            return "String.from(%s)" % cg.ei_str(node)
        if k in ("bigInteger", "bigDecimal"):
            return "String.from(%s)" % cg.ei_str(node if isinstance(node, str) else json.dumps(node))
        if k == "document":
            return "String.from(%s)" % cg.ei_str(json.dumps(node, separators=(",", ":")))
        if k == "boolean":
            return "true" if node else "false"
        if k in ("byte", "short", "integer", "intEnum", "long"):
            return str(int(node))
        if k in ("float", "double"):
            if isinstance(node, str):
                if node == "NaN":
                    raise Skip("NaN (never equal to itself)")
                return {"Infinity": "check.inf()", "-Infinity": "check.neg_inf()"}[node]
            r = repr(float(node))
            return r if r[0] != "-" else "(%s)" % r
        if k == "blob":
            return "sys.lit(%s)" % cg.ei_str(node)
        if k == "timestamp":
            secs = int(node // 1) if not isinstance(node, str) else None
            if secs is None:
                raise Skip("a timestamp given as text")
            frac = decimal.Decimal(repr(node)) - secs
            nanos = int(frac * 1000000000)
            return "time.timestamp(%d, %d)" % (secs, nanos)
        if k == "list":
            et = g.shape(sid)["member"]["target"]
            if not node:
                return "List.new()"
            return "List[%s]" % ", ".join(self.val(et, x) for x in node)
        if k == "map":
            vt = g.shape(sid)["value"]["target"]
            if not node:
                return "Map.deterministic()"
            self.n += 1
            name = "map_%d" % self.n
            ty = "Map[String, %s]" % self.q(g.ety(vt))
            lines = ["fn %s() -> %s {" % (name, ty), "    let mut m: %s = Map.deterministic()" % ty]
            for mk, mv in node.items():
                lines.append("    m.insert(String.from(%s), %s)" % (cg.ei_str(mk), self.val(vt, mv)))
            lines += ["    m", "}"]
            self.fns.append("\n".join(lines))
            return "%s()" % name
        if k == "structure":
            fields = []
            for mn, mem in g.members(sid):
                mode = g.field_mode(sid, mn, mem)
                if mn in node and node[mn] is not None:
                    e = self.val(mem["target"], node[mn])
                    fields.append({"plain": e, "coll": e, "opt": "Some(%s)" % e, "box": "List[%s]" % e}[mode])
                elif mn in node:
                    raise Skip("a null member")
                elif mode == "plain":
                    fields.append(self.zero(mem["target"]))
                elif mode == "coll":
                    fields.append("List.new()" if g.kind(mem["target"]) == "list" else "Map.deterministic()")
                elif mode == "opt":
                    fields.append("None")
                else:
                    fields.append("List.new()")
            if not fields:
                fields = ["false"]
            return "svc.%s(%s)" % (g.type_name(sid), ", ".join(fields))
        if k == "union":
            if len(node) != 1:
                raise Skip("a union value with %d members" % len(node))
            (mn, v), = node.items()
            mem = dict(g.members(sid))[mn]
            name = g.type_name(sid)
            boxed = (sid, mn) in g.boxed
            if g.kind(mem["target"]) == "structure" and not g.members(mem["target"]) and not boxed:
                return "svc.%s_%s" % (name, mn)
            e = self.val(mem["target"], v)
            return "svc.%s_%s(%s)" % (name, mn, "List[%s]" % e if boxed else e)
        raise Skip("a %s value" % k)

    # ------------------------------------------------------------ cases

    def op_call(self, oid, params):
        op = self.g.shapes[oid]
        inp = op.get("input", {}).get("target")
        f = "svc." + cg.snake(cg.local(oid))
        if not inp or inp == "smithy.api#Unit":
            return "%s(c)" % f
        return "%s(c, %s)" % (f, self.val(inp, params or {}))

    def client(self, case, sender):
        cfg = "check.config()"
        if case.get("host"):
            cfg += '.with_endpoint(%s)' % cg.ei_str("https://" + case["host"])
        return "    let c = svc.new(%s.with_sender(%s)).unwrap()" % (cfg, sender)

    def add(self, kind, case, build):
        cid = case["id"]
        if cid in SKIP:
            self.expect.append("skip %s: %s" % (cid, SKIP[cid]))
            self.calls.append('    print(%s)' % cg.ei_str("skip %s: %s" % (cid, SKIP[cid])))
            return
        saved = (list(self.fns), self.n)
        try:
            lines = build()
        except Skip as e:
            self.fns, self.n = saved
            self.expect.append("skip %s: %s" % (cid, e))
            self.calls.append('    print(%s)' % cg.ei_str("skip %s: %s" % (cid, e)))
            return
        self.fns.append("\n".join(lines))
        self.calls.append("    %s_%d()" % (kind, len(self.calls)))
        self.expect.append("ok   " + cid)

    def request(self, oid, case):
        i = len(self.calls)

        def build():
            mt = case.get("bodyMediaType", "")
            lines = ["fn send_%d(o: transport.Outgoing) -> Result[runtime.Response, runtime.Error] {" % i,
                     "    let mut f = check.found()",
                     "    check.method(inout f, o, %s)" % cg.ei_str(case["method"]),
                     "    check.path(inout f, o, %s)" % cg.ei_str(case["uri"])]
            if case.get("resolvedHost"):
                lines.append("    check.host(inout f, o, %s)" % cg.ei_str(case["resolvedHost"]))
            for kv in case.get("queryParams", []):
                lines.append("    check.query(inout f, o, %s)" % cg.ei_str(kv))
            for k in case.get("forbidQueryParams", []):
                lines.append("    check.query_absent(inout f, o, %s)" % cg.ei_str(k))
            for k in case.get("requireQueryParams", []):
                lines.append("    check.query_present(inout f, o, %s)" % cg.ei_str(k))
            for hk, hv in case.get("headers", {}).items():
                lines.append("    check.header(inout f, o, %s, %s)" % (cg.ei_str(hk), cg.ei_str(hv)))
            for hk in case.get("forbidHeaders", []):
                lines.append("    check.header_absent(inout f, o, %s)" % cg.ei_str(hk))
            for hk in case.get("requireHeaders", []):
                lines.append("    check.header_present(inout f, o, %s)" % cg.ei_str(hk))
            if "body" in case:
                fn = {"application/json": "body_json", "application/xml": "body_xml",
                      "application/x-www-form-urlencoded": "body_form"}.get(mt, "body")
                lines.append("    check.%s(inout f, o, sys.lit(%s))" % (fn, cg.ei_str(case["body"])))
            lines += ["    check.done(f)", "}", ""]
            call = self.op_call(oid, case.get("params"))
            lines += ["fn request_%d() uses net, io, clock, threads, fs {" % i,
                      self.client(case, "send_%d" % i),
                      "    check.report(%s, %s)" % (cg.ei_str(case["id"]), call),
                      "}"]
            return lines

        self.add("request", case, build)

    def response(self, oid, case, error=None):
        i = len(self.calls)

        def build():
            g = self.g
            hs = ", ".join("check.h(%s, %s)" % (cg.ei_str(k), cg.ei_str(v)) for k, v in case.get("headers", {}).items())
            lines = ["fn respond_%d(o: transport.Outgoing) -> Result[runtime.Response, runtime.Error] {" % i,
                     "    check.response(%d, %s, sys.lit(%s))" % (case["code"], "List[%s]" % hs if hs else "List.new()", cg.ei_str(case.get("body", ""))),
                     "}", ""]
            op = g.shapes[oid]
            inp = op.get("input", {}).get("target")
            call = "svc.%s(c)" % cg.snake(cg.local(oid)) if not inp or inp == "smithy.api#Unit" else "svc.%s(c, %s)" % (cg.snake(cg.local(oid)), self.zero(inp))
            cid = cg.ei_str(case["id"])
            lines += ["fn response_%d() uses net, io, clock, threads, fs {" % i, self.client(case, "respond_%d" % i)]
            if error:
                # the code callers see is the wire's: awsQueryError's, else the shape's name
                want = g.shapes[error].get("traits", {}).get("aws.protocols#awsQueryError", {}).get("code", cg.local(error))
                lines += ["    match %s {" % call,
                          '        Ok(_) => print("FAIL {id}: no error")'.replace("{id}", case["id"]),
                          "        Err(e) => {",
                          "            let got = client.code(e.copy()).unwrap_or(String.from(\"\"))",
                          "            if got == String.from(%s) { print(%s) } else {" % (cg.ei_str(want), cg.ei_str("ok   " + case["id"])),
                          "                let t = client.error_text(e)",
                          '                print("FAIL %s: {t}")' % case["id"].replace("{", "{{").replace("}", "}}"),
                          "            }",
                          "        }",
                          "    }"]
            else:
                out = op.get("output", {}).get("target")
                if not out or out == "smithy.api#Unit":
                    check = 'print(%s)' % cg.ei_str("ok   " + case["id"])
                else:
                    want = self.val(out, case.get("params") or {})
                    # on a difference, name the members that differ
                    diffs = "\n                ".join('if v.%s != w.%s { d.push_str(" %s") }' % (cg.snake(mn), cg.snake(mn), mn) for mn, _ in g.members(out))
                    check = "let w = %s\n            if v == w { print(%s) } else {\n                let mut d = String.from(%s)\n                %s\n                print(\"{d}\")\n            }" % (
                        want, cg.ei_str("ok   " + case["id"]), cg.ei_str("FAIL %s: the output differs in" % case["id"]), diffs)
                lines += ["    match %s {" % call,
                          "        Ok(v) => { %s }" % check,
                          "        Err(e) => {",
                          "            let t = client.error_text(e)",
                          '            print("FAIL %s: {t}")' % case["id"].replace("{", "{{").replace("}", "}}"),
                          "        }",
                          "    }"]
            lines.append("}")
            return lines

        self.add("response", case, build)

    def write(self, path):
        head = ["// Smithy's %s protocol tests (client cases) for aws.tests.protocol.%s." % (self.proto.split("#")[1], self.mod),
                "// Generated by scripts/protocol-suite.py from smithy %s: do not edit." % SMITHY_PIN[:12],
                "",
                "import core.sys",
                "import std.time",
                "import smithy.client as client",
                "import aws.client as runtime",
                "import aws.transport",
                "import aws.tests.protocol.check",
                "import aws.tests.protocol.%s as svc" % self.mod,
                ""]
        body = "\n\n".join(self.fns)
        main = ["", "fn main() uses net, io, clock, threads, fs {"] + self.calls + ["}"]
        open(path, "w").write("\n".join(head) + body + "\n" + "\n".join(main) + "\n")
        open(path[:-3] + ".out", "w").write("\n".join(self.expect) + "\n")


def applies(case, proto):
    return case.get("protocol") == proto and case.get("appliesTo") in (None, "client")


def main():
    model = json.load(open(sys.argv[1]))
    os.makedirs(os.path.join(root, "tests", "protocol"), exist_ok=True)
    for mod, (sid, proto) in SERVICES.items():
        g = cg.Gen(model, mod, sid, [
            "//! aws.tests.protocol.%s: a client for Smithy's protocol test service %s." % (mod, sid),
            "//!",
            "//! Generated by scripts/protocol-suite.py (scripts/codegen.py) from smithy %s: do not edit." % SMITHY_PIN[:12],
        ])
        text = g.generate("")
        open(os.path.join(root, "tests", "protocol", mod + ".ei"), "w").write(text)
        c = Cases(g, mod, proto)
        errors = {}
        for oid in g.ops:
            op = model["shapes"][oid]
            for e in op.get("errors", []) + g.svc.get("errors", []):
                errors.setdefault(e["target"], oid)
            tr = op.get("traits", {})
            for case in tr.get("smithy.test#httpRequestTests", []):
                if applies(case, proto):
                    c.request(oid, case)
            for case in tr.get("smithy.test#httpResponseTests", []):
                if applies(case, proto):
                    c.response(oid, case)
        for eid, oid in sorted(errors.items()):
            for case in model["shapes"][eid].get("traits", {}).get("smithy.test#httpResponseTests", []):
                if applies(case, proto):
                    c.response(oid, case, eid)
        c.write(os.path.join(root, "tests", "protocol_%s_test.ei" % mod))
        print("%s: %d operations, %d cases (%d skipped)" % (mod, len(g.ops), len(c.expect), sum(1 for x in c.expect if x.startswith("skip"))))


main()
