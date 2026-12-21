#!/usr/bin/env python3
"""Generates the service modules (sts.ei, dynamodb.ei, ...) from AWS's Smithy JSON models
(#7). The output is committed; run again after updating MODELS_PIN.

usage: codegen.py <api-models-aws checkout at MODELS_PIN> [service ...]

Each module has, for its service:
- a type per structure (required members plain, collections plain and empty when absent,
  the rest Option) with a `new_<name>(required...)` constructor, a type per union (variants
  `<Union>_<Member>`, and `<Union>_Unknown(name)` for a member this module doesn't know);
  enums are String, timestamps time.Timestamp, blobs List[u8], documents JSON text;
- `Client` and `new(cfg)`, and a function per operation that serializes the input as the
  service's protocol says (awsJson1_0, awsJson1_1, awsQuery, restJson1, restXml), calls
  `runtime.invoke` (aws.client) and reads the output;
- `<op>_pages` for paginated operations: every page, following the output token.
Event-stream operations are left out.
"""
import json
import os
import re
import sys

MODELS_PIN = "fb6d69ae26df239994b063525a94519af8ef1392"

SERVICES = {
    # model directory: module name
    "sts": "sts",
    "dynamodb": "dynamodb",
    "sqs": "sqs",
    "sns": "sns",
    "s3": "s3",
    "kms": "kms",
    "secrets-manager": "secretsmanager",
    "ssm": "ssm",
    "cloudwatch-logs": "logs",
    "eventbridge": "eventbridge",
    "lambda": "lambda_",
}

KEYWORDS = {"fn", "let", "mut", "if", "else", "match", "for", "in", "while", "return", "break", "continue",
            "true", "false", "type", "pub", "import", "impl", "trait", "const", "as", "uses", "inout", "self",
            "loop", "where", "enum", "struct", "use", "mod", "spawn", "defer", "static", "extern", "export",
            "test", "unsafe", "async", "await", "yield", "move", "ref", "dyn", "box", "do", "try", "catch"}
RESERVED_TYPES = {"String", "List", "Map", "Option", "Result", "Some", "None", "Ok", "Err", "Client", "Error",
                  "Request", "Response", "Doc", "Writer", "Timestamp", "Duration", "Set", "Value", "Header"}
PRELUDE = {
    "Blob": "blob", "Boolean": "boolean", "String": "string", "Byte": "byte", "Short": "short",
    "Integer": "integer", "Long": "long", "Float": "float", "Double": "double", "BigInteger": "bigInteger",
    "BigDecimal": "bigDecimal", "Timestamp": "timestamp", "Document": "document",
    "PrimitiveBoolean": "boolean", "PrimitiveByte": "byte", "PrimitiveShort": "short",
    "PrimitiveInteger": "integer", "PrimitiveLong": "long", "PrimitiveFloat": "float",
    "PrimitiveDouble": "double", "Unit": "structure",
}
SCALARS = {"blob", "boolean", "string", "byte", "short", "integer", "long", "float", "double", "bigInteger",
           "bigDecimal", "timestamp", "document", "enum", "intEnum"}


def ei_str(s):
    out = '"'
    for ch in s:
        if ch in '"\\':
            out += "\\" + ch
        elif ch in "{}":
            out += ch + ch
        elif ch == "\n":
            out += "\\n"
        elif ch == "\t":
            out += "\\t"
        elif ch == "\r":
            out += "\\r"
        else:
            out += ch
    return out + '"'


def snake(name):
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    s = re.sub(r"[^A-Za-z0-9_]", "_", s).lower()
    if s[0].isdigit():
        s = "n" + s
    if s in KEYWORDS:
        s += "_"
    return s


def local(sid):
    return sid.split("#", 1)[1]


def doc_line(text):
    if not text:
        return None
    t = re.sub(r"<[^>]+>", "", text)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return None
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    if m:
        t = m.group(1)
    if len(t) > 200:
        t = t[:197].rsplit(" ", 1)[0] + "..."
    return t.replace("{", "(").replace("}", ")")


# A service without endpoint rules (Smithy's protocol test services): its endpoint is the
# configured one (`with_endpoint`, AWS_ENDPOINT_URL...).
ENDPOINT_ONLY_RULES = {
    "version": "1.0",
    "parameters": {
        "Region": {"type": "String", "builtIn": "AWS::Region"},
        "UseFIPS": {"type": "Boolean", "builtIn": "AWS::UseFIPS", "required": True, "default": False},
        "UseDualStack": {"type": "Boolean", "builtIn": "AWS::UseDualStack", "required": True, "default": False},
        "Endpoint": {"type": "String", "builtIn": "SDK::Endpoint"},
    },
    "rules": [
        {"conditions": [{"fn": "isSet", "argv": [{"ref": "Endpoint"}]}], "endpoint": {"url": {"ref": "Endpoint"}}, "type": "endpoint"},
        {"conditions": [], "error": "this service has no endpoint rules: configure an endpoint", "type": "error"},
    ],
}


class Gen:
    def __init__(self, model, module, svc_id=None, header=None):
        """`svc_id`: the service to generate, when the model has more than one; `header`: the
        module's `//!` lines, in place of the AWS model ones."""
        self.m = model
        self.shapes = model["shapes"]
        self.module = module
        self.header = header
        if svc_id:
            self.svc_id, self.svc = svc_id, self.shapes[svc_id]
        else:
            self.svc_id, self.svc = next((k, s) for k, s in self.shapes.items() if s["type"] == "service")
        t = self.svc.get("traits", {})
        if "aws.protocols#awsJson1_0" in t:
            self.proto = "AwsJson1_0"
        elif "aws.protocols#awsJson1_1" in t:
            self.proto = "AwsJson1_1"
        elif "aws.protocols#restJson1" in t:
            self.proto = "RestJson1"
        elif "aws.protocols#awsQuery" in t:
            self.proto = "AwsQuery"
        elif "aws.protocols#restXml" in t:
            self.proto = "RestXml"
        else:
            raise SystemExit("unknown protocol for " + self.svc_id)
        api = t.get("aws.api#service", {"sdkId": local(self.svc_id)})
        self.sdk_id = api["sdkId"]
        self.signing = t.get("aws.auth#sigv4", {}).get("name", api.get("endpointPrefix", ""))
        self.version = self.svc.get("version", "")
        self.xmlns = t.get("smithy.api#xmlNamespace", {}).get("uri")
        self.s3 = self.sdk_id == "S3"
        self.rules = t.get("smithy.rules#endpointRuleSet", ENDPOINT_ONLY_RULES)
        self.svc_paginated = t.get("smithy.api#paginated", {})
        self.ops = self.collect_ops()
        self.types = {}  # shape id -> Eider type name
        self.used = set()
        self.boxed = set()  # (shape id, member name) held in a List to break a cycle
        self.header_lists = {}  # reader name -> (list shape, member): emit_header_lists
        self.out = []

    # ---------------------------------------------------------------- shapes

    def shape(self, sid):
        if sid.startswith("smithy.api#"):
            return {"type": PRELUDE[local(sid)]}
        return self.shapes[sid]

    def kind(self, sid):
        return self.shape(sid)["type"]

    def collect_ops(self):
        ops = []
        seen = set()

        def add_res(rid):
            r = self.shapes[rid]
            for k in ("create", "put", "read", "update", "delete", "list"):
                if k in r:
                    add_op(r[k]["target"])
            for o in r.get("operations", []) + r.get("collectionOperations", []):
                add_op(o["target"])
            for sub in r.get("resources", []):
                add_res(sub["target"])

        def add_op(oid):
            if oid in seen:
                return
            seen.add(oid)
            ops.append(oid)

        for o in self.svc.get("operations", []):
            add_op(o["target"])
        for r in self.svc.get("resources", []):
            add_res(r["target"])
        out = []
        for oid in sorted(ops, key=local):
            op = self.shapes[oid]
            if self.is_event_stream(op.get("input", {}).get("target")) or self.is_event_stream(op.get("output", {}).get("target")):
                continue
            out.append(oid)
        return out

    def is_event_stream(self, sid):
        if not sid or sid.startswith("smithy.api#"):
            return False
        for mem in self.shapes[sid].get("members", {}).values():
            t = mem["target"]
            if not t.startswith("smithy.api#"):
                ts = self.shapes[t]
                if ts["type"] == "union" and "smithy.api#streaming" in ts.get("traits", {}):
                    return True
        return False

    def reachable(self):
        seen = set()
        order = []

        def visit(sid):
            if sid is None or sid.startswith("smithy.api#") or sid in seen:
                return
            seen.add(sid)
            s = self.shapes[sid]
            if s["type"] in ("structure", "union"):
                for mem in s.get("members", {}).values():
                    visit(mem["target"])
                order.append(sid)
            elif s["type"] == "list":
                visit(s["member"]["target"])
                order.append(sid)
            elif s["type"] == "map":
                visit(s["key"]["target"])
                visit(s["value"]["target"])
                order.append(sid)

        for oid in self.ops:
            op = self.shapes[oid]
            visit(op.get("input", {}).get("target"))
            visit(op.get("output", {}).get("target"))
        return order

    def type_name(self, sid):
        if sid in self.types:
            return self.types[sid]
        n = local(sid)
        n = re.sub(r"[^A-Za-z0-9]", "", n)
        if n in RESERVED_TYPES or n in self.used:
            n = n + "Shape"
        while n in self.used:
            n = n + "_"
        self.used.add(n)
        self.types[sid] = n
        return n

    def ety(self, sid):
        k = self.kind(sid)
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return "String"
        if k == "boolean":
            return "bool"
        if k in ("byte", "short", "integer", "intEnum"):
            return "i32"
        if k == "long":
            return "i64"
        if k in ("float", "double"):
            return "f64"
        if k == "blob":
            return "List[u8]"
        if k == "timestamp":
            return "time.Timestamp"
        if k == "list":
            return "List[%s]" % self.ety(self.shape(sid)["member"]["target"])
        if k == "map":
            return "Map[String, %s]" % self.ety(self.shape(sid)["value"]["target"])
        if k in ("structure", "union"):
            return self.type_name(sid)
        raise SystemExit("no type for %s (%s)" % (sid, k))

    def is_coll(self, sid):
        return self.kind(sid) in ("list", "map")

    def required(self, mem):
        return "smithy.api#required" in mem.get("traits", {})

    def field_mode(self, owner, mname, mem):
        """'plain', 'coll', 'opt' or 'box' (a List holding 0 or 1, for a cycle)."""
        if (owner, mname) in self.boxed:
            return "box"
        if self.is_coll(mem["target"]):
            return "coll"
        if self.required(mem):
            return "plain"
        return "opt"

    def field_type(self, owner, mname, mem):
        mode = self.field_mode(owner, mname, mem)
        t = self.ety(mem["target"])
        if mode in ("plain", "coll"):
            return t
        if mode == "box":
            return "List[%s]" % t
        return "Option[%s]" % t

    def find_cycles(self, shapes):
        # a member edge that leads (through structure members that aren't collections) back
        # to its owner is held in a List: the compiler can't lay out a record that holds itself
        def edges(sid):
            s = self.shapes[sid]
            for mn, mem in s.get("members", {}).items():
                t = mem["target"]
                if not t.startswith("smithy.api#") and self.shapes[t]["type"] in ("structure", "union"):
                    yield mn, t

        for sid in shapes:
            if self.shapes[sid]["type"] not in ("structure", "union"):
                continue
            for mn, t in edges(sid):
                # can t reach sid?
                stack = [t]
                seen = set()
                hit = False
                while stack:
                    x = stack.pop()
                    if x == sid:
                        hit = True
                        break
                    if x in seen:
                        continue
                    seen.add(x)
                    for _, y in edges(x):
                        stack.append(y)
                if hit:
                    self.boxed.add((sid, mn))

    def zero(self, sid):
        k = self.kind(sid)
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return 'String.from("")'
        if k == "boolean":
            return "false"
        if k in ("byte", "short", "integer", "intEnum"):
            return "0"
        if k == "long":
            return "0"
        if k in ("float", "double"):
            return "0.0"
        if k == "blob":
            return "List.new()"
        if k == "timestamp":
            return "time.unix(0)"
        if k == "list":
            return "List.new()"
        if k == "map":
            return "Map.deterministic()"
        if k == "structure":
            return "zero_%s()" % self.type_name(sid)
        if k == "union":
            return '%s_Unknown(String.from(""))' % self.type_name(sid)
        raise SystemExit("no zero for " + k)

    def members(self, sid):
        return list(self.shape(sid).get("members", {}).items())

    def ts_format(self, mem, sid, default):
        f = mem.get("traits", {}).get("smithy.api#timestampFormat") or self.shape(sid).get("traits", {}).get("smithy.api#timestampFormat")
        f = f or default
        return {"epoch-seconds": "codec.EPOCH_SECONDS", "date-time": "codec.DATE_TIME", "http-date": "codec.HTTP_DATE"}[f]

    # ---------------------------------------------------------------- output

    def w(self, line=""):
        self.out.append(line)

    def emit_types(self, shapes):
        for sid in shapes:
            s = self.shapes[sid]
            if s["type"] == "structure":
                name = self.type_name(sid)
                d = doc_line(s.get("traits", {}).get("smithy.api#documentation"))
                if d:
                    self.w("/// " + d)
                fields = []
                for mn, mem in self.members(sid):
                    fields.append("%s: %s" % (snake(mn), self.field_type(sid, mn, mem)))
                if not fields:
                    fields = ["unused_: bool"]
                self.w("pub type %s = { %s }" % (name, ", ".join(fields)))
                self.w()
            elif s["type"] == "union":
                name = self.type_name(sid)
                d = doc_line(s.get("traits", {}).get("smithy.api#documentation"))
                if d:
                    self.w("/// " + d)
                vs = []
                for mn, mem in self.members(sid):
                    t = self.ety(mem["target"])
                    if (sid, mn) in self.boxed:
                        t = "List[%s]" % t
                    if self.kind(mem["target"]) == "structure" and not self.members(mem["target"]) and (sid, mn) not in self.boxed:
                        vs.append("%s_%s" % (name, mn))
                    else:
                        vs.append("%s_%s(v: %s)" % (name, mn, t))
                vs.append("%s_Unknown(name: String)" % name)
                self.w("pub type %s = | %s" % (name, " | ".join(vs)))
                self.w()

    def emit_ctors(self, shapes):
        for sid in shapes:
            s = self.shapes[sid]
            if s["type"] != "structure":
                continue
            name = self.type_name(sid)
            req = [(mn, mem) for mn, mem in self.members(sid) if self.field_mode(sid, mn, mem) == "plain"]
            params = ", ".join("%s: %s" % (snake(mn), self.ety(mem["target"])) for mn, mem in req)
            args = []
            for mn, mem in self.members(sid):
                mode = self.field_mode(sid, mn, mem)
                if mode == "plain":
                    args.append(snake(mn))
                elif mode == "coll":
                    args.append(self.zero(mem["target"]))
                elif mode == "box":
                    args.append("List.new()")
                else:
                    args.append("None")
            if not args:
                args = ["false"]
            self.w("/// A %s with its required members, the others unset." % name)
            self.w("pub fn new_%s(%s) -> %s { %s(%s) }" % (snake(name), params, name, name, ", ".join(args)))
            self.w()
            zargs = []
            for mn, mem in self.members(sid):
                mode = self.field_mode(sid, mn, mem)
                if mode == "plain":
                    zargs.append(self.zero(mem["target"]))
                elif mode == "coll":
                    zargs.append(self.zero(mem["target"]))
                elif mode == "box":
                    zargs.append("List.new()")
                else:
                    zargs.append("None")
            if not zargs:
                zargs = ["false"]
            self.w("fn zero_%s() -> %s { %s(%s) }" % (name, name, name, ", ".join(zargs)))
            self.w()

    # ---------------------------------------------------------------- JSON

    def json_name(self, mem, mn):
        if self.proto == "RestJson1":
            return mem.get("traits", {}).get("smithy.api#jsonName", mn)
        return mn

    def js_value(self, expr, sid, mem, ind):
        """Statements that write `expr` (of shape sid) to `w`."""
        k = self.kind(sid)
        p = "    " * ind
        if k in ("string", "enum"):
            return [p + "w.string(%s.bytes())" % expr]
        if k in ("bigInteger", "bigDecimal", "document"):
            return [p + "codec.put_raw(inout w, %s.bytes())" % expr]
        if k == "boolean":
            return [p + "w.bool(%s)" % expr]
        if k in ("byte", "short", "integer", "intEnum"):
            return [p + "w.int(%s as i64)" % expr]
        if k == "long":
            return [p + "w.int(%s)" % expr]
        if k in ("float", "double"):
            return [p + "codec.put_f64(inout w, %s)" % expr]
        if k == "blob":
            return [p + "w.string(codec.blob_text(%s.copy()).bytes())" % expr]
        if k == "timestamp":
            return [p + "codec.put_ts(inout w, %s, %s)" % (expr, self.ts_format(mem or {}, sid, "epoch-seconds"))]
        if k == "list":
            return [p + "js_%s(inout w, %s)" % (self.coll_fn(sid), expr)]
        if k == "map":
            return [p + "js_%s(inout w, %s)" % (self.coll_fn(sid), expr)]
        if k in ("structure", "union"):
            return [p + "js_%s(inout w, %s)" % (self.type_name(sid), expr)]
        raise SystemExit("js " + k)

    def coll_fn(self, sid):
        return "C" + re.sub(r"[^A-Za-z0-9]", "", local(sid)) if not sid.startswith("smithy.api#") else local(sid)

    def jd_value(self, n, sid, mem):
        k = self.kind(sid)
        if k in ("string", "enum", "bigInteger", "bigDecimal"):
            return "codec.j_string(d, %s)" % n
        if k == "document":
            return "codec.j_raw(d, %s)" % n
        if k == "boolean":
            return "codec.j_bool(d, %s)" % n
        if k in ("byte", "short", "integer", "intEnum"):
            return "codec.j_i32(d, %s)" % n
        if k == "long":
            return "codec.j_i64(d, %s)" % n
        if k in ("float", "double"):
            return "codec.j_f64(d, %s)" % n
        if k == "blob":
            return "codec.j_blob(d, %s)" % n
        if k == "timestamp":
            return "codec.j_ts(d, %s)" % n
        if k in ("list", "map"):
            return "jd_%s(d, %s)" % (self.coll_fn(sid), n)
        if k in ("structure", "union"):
            return "jd_%s(d, %s)" % (self.type_name(sid), n)
        raise SystemExit("jd " + k)

    def emit_json(self, shapes, ser, de):
        for sid in shapes:
            s = self.shapes[sid]
            k = s["type"]
            if k == "structure":
                name = self.type_name(sid)
                if sid in ser:
                    self.w("fn js_%s(inout w: json.Writer, v: %s) {" % (name, name))
                    self.w("    w.begin_object()")
                    for mn, mem in self.members(sid):
                        if self.rest_bound(mem):
                            continue
                        f = "v." + snake(mn)
                        key = self.json_name(mem, mn)
                        mode = self.field_mode(sid, mn, mem)
                        if mode == "plain":
                            self.w("    w.key(sys.lit(%s))" % ei_str(key))
                            self.out += self.js_value(f, mem["target"], mem, 1)
                        elif mode == "coll" and self.required(mem):
                            self.w("    w.key(sys.lit(%s))" % ei_str(key))
                            self.out += self.js_value(f, mem["target"], mem, 1)
                        elif mode == "coll":
                            self.w("    if %s.len() > 0 {" % f)
                            self.w("        w.key(sys.lit(%s))" % ei_str(key))
                            self.out += self.js_value(f, mem["target"], mem, 2)
                            self.w("    }")
                        elif mode == "box":
                            self.w("    for x in %s {" % f)
                            self.w("        w.key(sys.lit(%s))" % ei_str(key))
                            self.out += self.js_value("x", mem["target"], mem, 2)
                            self.w("    }")
                        else:
                            self.w("    match %s {" % f)
                            self.w("        Some(x) => {")
                            self.w("            w.key(sys.lit(%s))" % ei_str(key))
                            self.out += self.js_value("x", mem["target"], mem, 3)
                            self.w("        }")
                            self.w("        None => {}")
                            self.w("    }")
                    self.w("    w.end_object()")
                    self.w("}")
                    self.w()
                if sid in de:
                    self.w("fn jd_%s(d: json.Doc, id: u32) -> %s {" % (name, name))
                    args = []
                    for mn, mem in self.members(sid):
                        key = self.json_name(mem, mn)
                        mode = self.field_mode(sid, mn, mem)
                        val = self.jd_value("n", mem["target"], mem)
                        if mode == "opt":
                            args.append("match codec.member(d, id, %s) { Some(n) => Some(%s), None => None }" % (ei_str(key), val))
                        elif mode == "box":
                            args.append("match codec.member(d, id, %s) { Some(n) => List[%s], None => List.new() }" % (ei_str(key), val))
                        else:
                            args.append("match codec.member(d, id, %s) { Some(n) => %s, None => %s }" % (ei_str(key), val, self.zero(mem["target"])))
                    if not args:
                        args = ["false"]
                    self.w("    %s(" % name)
                    for i, a in enumerate(args):
                        self.w("        %s%s" % (a, "," if i < len(args) - 1 else ""))
                    self.w("    )")
                    self.w("}")
                    self.w()
            elif k == "union":
                name = self.type_name(sid)
                if sid in ser:
                    self.w("fn js_%s(inout w: json.Writer, v: %s) {" % (name, name))
                    self.w("    w.begin_object()")
                    self.w("    match v {")
                    for mn, mem in self.members(sid):
                        key = self.json_name(mem, mn)
                        if self.kind(mem["target"]) == "structure" and not self.members(mem["target"]) and (sid, mn) not in self.boxed:
                            self.w("        %s_%s => {" % (name, mn))
                            self.w("            w.key(sys.lit(%s))" % ei_str(key))
                            self.w("            w.begin_object()")
                            self.w("            w.end_object()")
                            self.w("        }")
                            continue
                        self.w("        %s_%s(x) => {" % (name, mn))
                        self.w("            w.key(sys.lit(%s))" % ei_str(key))
                        if (sid, mn) in self.boxed:
                            self.w("            for y in x {")
                            self.out += self.js_value("y", mem["target"], mem, 4)
                            self.w("            }")
                        else:
                            self.out += self.js_value("x", mem["target"], mem, 3)
                        self.w("        }")
                    self.w("        %s_Unknown(_) => {}" % name)
                    self.w("    }")
                    self.w("    w.end_object()")
                    self.w("}")
                    self.w()
                if sid in de:
                    self.w("fn jd_%s(d: json.Doc, id: u32) -> %s {" % (name, name))
                    for mn, mem in self.members(sid):
                        key = self.json_name(mem, mn)
                        self.w("    match codec.member(d, id, %s) {" % ei_str(key))
                        if self.kind(mem["target"]) == "structure" and not self.members(mem["target"]) and (sid, mn) not in self.boxed:
                            self.w("        Some(_) => return %s_%s" % (name, mn))
                        elif (sid, mn) in self.boxed:
                            self.w("        Some(n) => return %s_%s(List[%s])" % (name, mn, self.jd_value("n", mem["target"], mem)))
                        else:
                            self.w("        Some(n) => return %s_%s(%s)" % (name, mn, self.jd_value("n", mem["target"], mem)))
                        self.w("        None => {}")
                        self.w("    }")
                    self.w("    if json.len(d, id) > 0 {")
                    self.w("        match json.as_str(d, json.key_at(d, id, 0).unwrap()) {")
                    self.w("            Some(k) => return %s_Unknown(String.from_bytes(k).unwrap_or(String.from(\"\")))" % name)
                    self.w("            None => {}")
                    self.w("        }")
                    self.w("    }")
                    self.w("    %s_Unknown(String.from(\"\"))" % name)
                    self.w("}")
                    self.w()
            elif k == "list":
                fn = self.coll_fn(sid)
                et = self.ety(s["member"]["target"])
                if sid in ser:
                    self.w("fn js_%s(inout w: json.Writer, v: List[%s]) {" % (fn, et))
                    self.w("    w.begin_array()")
                    self.w("    for x in v {")
                    self.out += self.js_value("x", s["member"]["target"], s["member"], 2)
                    self.w("    }")
                    self.w("    w.end_array()")
                    self.w("}")
                    self.w()
                if sid in de:
                    self.w("fn jd_%s(d: json.Doc, id: u32) -> List[%s] {" % (fn, et))
                    self.w("    let mut out: List[%s] = List.new()" % et)
                    self.w("    for i in 0..json.len(d, id) {")
                    self.w("        let n = json.at(d, id, i).unwrap()")
                    self.w("        if !json.is_null(d, n) { out.push(%s) }" % self.jd_value("n", s["member"]["target"], s["member"]))
                    self.w("    }")
                    self.w("    out")
                    self.w("}")
                    self.w()
            elif k == "map":
                fn = self.coll_fn(sid)
                vt = self.ety(s["value"]["target"])
                if sid in ser:
                    self.w("fn js_%s(inout w: json.Writer, v: Map[String, %s]) {" % (fn, vt))
                    self.w("    w.begin_object()")
                    self.w("    for (k, x) in v.entries() {")
                    self.w("        w.key(k.bytes())")
                    self.out += self.js_value("x", s["value"]["target"], s["value"], 2)
                    self.w("    }")
                    self.w("    w.end_object()")
                    self.w("}")
                    self.w()
                if sid in de:
                    self.w("fn jd_%s(d: json.Doc, id: u32) -> Map[String, %s] {" % (fn, vt))
                    self.w("    let mut out: Map[String, %s] = Map.deterministic()" % vt)
                    self.w("    for i in 0..json.len(d, id) {")
                    self.w("        let n = json.val_at(d, id, i).unwrap()")
                    self.w("        if !json.is_null(d, n) {")
                    self.w("            let k = codec.j_string(d, json.key_at(d, id, i).unwrap())")
                    self.w("            out.insert(k, %s)" % self.jd_value("n", s["value"]["target"], s["value"]))
                    self.w("        }")
                    self.w("    }")
                    self.w("    out")
                    self.w("}")
                    self.w()

    # ---------------------------------------------------------------- query (awsQuery input)

    def query_name(self, mem, mn):
        return mem.get("traits", {}).get("smithy.api#xmlName", mn)

    def qs_value(self, key, expr, sid, mem, ind):
        k = self.kind(sid)
        p = "    " * ind
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return [p + "f.push((%s, %s.copy()))" % (key, expr)]
        if k == "boolean":
            return [p + "f.push((%s, codec.bool_text(%s)))" % (key, expr)]
        if k in ("byte", "short", "integer", "intEnum"):
            return [p + "f.push((%s, codec.int_text(%s as i64)))" % (key, expr)]
        if k == "long":
            return [p + "f.push((%s, codec.int_text(%s)))" % (key, expr)]
        if k in ("float", "double"):
            return [p + "f.push((%s, codec.f64_text(%s)))" % (key, expr)]
        if k == "blob":
            return [p + "f.push((%s, codec.blob_text(%s.copy())))" % (key, expr)]
        if k == "timestamp":
            return [p + "f.push((%s, codec.ts_text(%s, %s)))" % (key, expr, self.ts_format(mem or {}, sid, "date-time"))]
        if k in ("list", "map"):
            flat = "true" if "smithy.api#xmlFlattened" in (mem or {}).get("traits", {}) else "false"
            return [p + "qs_%s(inout f, %s, %s, %s)" % (self.coll_fn(sid), key, expr, flat)]
        if k in ("structure", "union"):
            return [p + "qs_%s(inout f, %s, %s)" % (self.type_name(sid), key, expr)]
        raise SystemExit("qs " + k)

    def emit_query(self, shapes):
        for sid in shapes:
            s = self.shapes[sid]
            k = s["type"]
            if k == "structure":
                name = self.type_name(sid)
                self.w("fn qs_%s(inout f: List[(String, String)], prefix: String, v: %s) {" % (name, name))
                for mn, mem in self.members(sid):
                    fld = "v." + snake(mn)
                    key = "codec.key(prefix.copy(), %s)" % ei_str(self.query_name(mem, mn))
                    mode = self.field_mode(sid, mn, mem)
                    if mode == "plain":
                        self.out += self.qs_value(key, fld, mem["target"], mem, 1)
                    elif mode == "coll":
                        self.w("    if %s.len() > 0 {" % fld)
                        self.out += self.qs_value(key, fld, mem["target"], mem, 2)
                        self.w("    }")
                    elif mode == "box":
                        self.w("    for x in %s {" % fld)
                        self.out += self.qs_value(key, "x", mem["target"], mem, 2)
                        self.w("    }")
                    else:
                        self.w("    match %s {" % fld)
                        self.w("        Some(x) => {")
                        self.out += self.qs_value(key, "x", mem["target"], mem, 3)
                        self.w("        }")
                        self.w("        None => {}")
                        self.w("    }")
                self.w("}")
                self.w()
            elif k == "union":
                name = self.type_name(sid)
                self.w("fn qs_%s(inout f: List[(String, String)], prefix: String, v: %s) {" % (name, name))
                self.w("    match v {")
                for mn, mem in self.members(sid):
                    key = "codec.key(prefix.copy(), %s)" % ei_str(self.query_name(mem, mn))
                    if self.kind(mem["target"]) == "structure" and not self.members(mem["target"]) and (sid, mn) not in self.boxed:
                        self.w("        %s_%s => {}" % (name, mn))
                        continue
                    self.w("        %s_%s(x) => {" % (name, mn))
                    if (sid, mn) in self.boxed:
                        self.w("            for y in x {")
                        self.out += self.qs_value(key, "y", mem["target"], mem, 4)
                        self.w("            }")
                    else:
                        self.out += self.qs_value(key, "x", mem["target"], mem, 3)
                    self.w("        }")
                self.w("        %s_Unknown(_) => {}" % name)
                self.w("    }")
                self.w("}")
                self.w()
            elif k == "list":
                fn = self.coll_fn(sid)
                et = self.ety(s["member"]["target"])
                mname = s["member"].get("traits", {}).get("smithy.api#xmlName", "member")
                self.w("fn qs_%s(inout f: List[(String, String)], prefix: String, v: List[%s], flat: bool) {" % (fn, et))
                self.w("    let base = if flat { prefix.copy() } else { codec.key(prefix.copy(), %s) }" % ei_str(mname))
                self.w("    for i in 0..v.len() {")
                self.w("        let x = v[i].copy()")
                self.out += self.qs_value("codec.index(base.copy(), i + 1)", "x", s["member"]["target"], s["member"], 2)
                self.w("    }")
                self.w("}")
                self.w()
            elif k == "map":
                fn = self.coll_fn(sid)
                vt = self.ety(s["value"]["target"])
                kn = s["key"].get("traits", {}).get("smithy.api#xmlName", "key")
                vn = s["value"].get("traits", {}).get("smithy.api#xmlName", "value")
                self.w("fn qs_%s(inout f: List[(String, String)], prefix: String, v: Map[String, %s], flat: bool) {" % (fn, vt))
                self.w("    let base = if flat { prefix.copy() } else { codec.key(prefix.copy(), \"entry\") }")
                self.w("    let mut i: usize = 1")
                self.w("    for (k, x) in codec.by_key(v.entries()) {")
                self.w("        let e = codec.index(base.copy(), i)")
                self.w("        f.push((codec.key(e.copy(), %s), k.copy()))" % ei_str(kn))
                self.out += self.qs_value("codec.key(e.copy(), %s)" % ei_str(vn), "x", s["value"]["target"], s["value"], 2)
                self.w("        i += 1")
                self.w("    }")
                self.w("}")
                self.w()

    # ---------------------------------------------------------------- XML

    def xml_name(self, mem, mn):
        return mem.get("traits", {}).get("smithy.api#xmlName", mn)

    def xd_value(self, n, sid, mem):
        k = self.kind(sid)
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return "codec.x_string(d, %s)" % n
        if k == "boolean":
            return "codec.x_bool(d, %s)" % n
        if k in ("byte", "short", "integer", "intEnum"):
            return "codec.x_i32(d, %s)" % n
        if k == "long":
            return "codec.x_i64(d, %s)" % n
        if k in ("float", "double"):
            return "codec.x_f64(d, %s)" % n
        if k == "blob":
            return "codec.x_blob(d, %s)" % n
        if k == "timestamp":
            return "codec.x_ts(d, %s)" % n
        if k in ("structure", "union"):
            return "xd_%s(d, %s)" % (self.type_name(sid), n)
        raise SystemExit("xd " + k)

    def xd_member(self, owner, mn, mem):
        """An expression for the member's value read from node `id`."""
        t = mem["target"]
        k = self.kind(t)
        name = self.xml_name(mem, mn)
        mode = self.field_mode(owner, mn, mem)
        tr = mem.get("traits", {})
        if "smithy.api#xmlAttribute" in tr:
            v = "codec.parse_attr_%s(xml.attr(d, id, %s))" % ("s", ei_str(name))
            v = "match xml.attr(d, id, %s) { Some(a) => %s, None => %s }" % (ei_str(name), "Some(String.from_bytes(a).unwrap_or(String.from(\"\")))" if mode == "opt" else "String.from_bytes(a).unwrap_or(String.from(\"\"))", "None" if mode == "opt" else self.zero(t))
            return v
        if k in ("list", "map"):
            flat = "smithy.api#xmlFlattened" in tr
            return "xd_%s(d, id, %s, %s)" % (self.coll_fn(t), ei_str(name), "true" if flat else "false")
        val = self.xd_value("n", t, mem)
        if mode == "opt":
            return "match codec.x_child(d, id, %s) { Some(n) => Some(%s), None => None }" % (ei_str(name), val)
        if mode == "box":
            return "match codec.x_child(d, id, %s) { Some(n) => List[%s], None => List.new() }" % (ei_str(name), val)
        return "match codec.x_child(d, id, %s) { Some(n) => %s, None => %s }" % (ei_str(name), val, self.zero(t))

    def emit_xml_de(self, shapes):
        for sid in shapes:
            s = self.shapes[sid]
            k = s["type"]
            if k == "structure":
                name = self.type_name(sid)
                self.w("fn xd_%s(d: xml.Doc, id: u32) -> %s {" % (name, name))
                args = [self.xd_member(sid, mn, mem) for mn, mem in self.members(sid) if not self.rest_bound(mem, True)]
                full = []
                i = 0
                for mn, mem in self.members(sid):
                    if self.rest_bound(mem, True):
                        full.append(self.zero_field(sid, mn, mem))
                    else:
                        full.append(args[i])
                        i += 1
                if not full:
                    full = ["false"]
                self.w("    %s(" % name)
                for j, a in enumerate(full):
                    self.w("        %s%s" % (a, "," if j < len(full) - 1 else ""))
                self.w("    )")
                self.w("}")
                self.w()
            elif k == "union":
                name = self.type_name(sid)
                self.w("fn xd_%s(d: xml.Doc, id: u32) -> %s {" % (name, name))
                for mn, mem in self.members(sid):
                    xn = self.xml_name(mem, mn)
                    t = mem["target"]
                    if self.kind(t) == "structure" and not self.members(t) and (sid, mn) not in self.boxed:
                        self.w("    if codec.x_child(d, id, %s).is_some() { return %s_%s }" % (ei_str(xn), name, mn))
                        continue
                    if self.kind(t) in ("list", "map"):
                        flat = "smithy.api#xmlFlattened" in mem.get("traits", {})
                        self.w("    if codec.x_child(d, id, %s).is_some() { return %s_%s(xd_%s(d, id, %s, %s)) }" % (ei_str(xn), name, mn, self.coll_fn(t), ei_str(xn), "true" if flat else "false"))
                        continue
                    val = self.xd_value("n", t, mem)
                    if (sid, mn) in self.boxed:
                        val = "List[%s]" % val
                    self.w("    match codec.x_child(d, id, %s) {" % ei_str(xn))
                    self.w("        Some(n) => return %s_%s(%s)" % (name, mn, val))
                    self.w("        None => {}")
                    self.w("    }")
                self.w("    %s_Unknown(String.from(\"\"))" % name)
                self.w("}")
                self.w()
            elif k == "list":
                fn = self.coll_fn(sid)
                mem = s["member"]
                et = self.ety(mem["target"])
                mname = mem.get("traits", {}).get("smithy.api#xmlName", "member")
                self.w("fn xd_%s(d: xml.Doc, id: u32, name: str, flat: bool) -> List[%s] {" % (fn, et))
                self.w("    let mut out: List[%s] = List.new()" % et)
                self.w("    let items = if flat { codec.x_children(d, id, name) } else {")
                self.w("        match codec.x_child(d, id, name) {")
                self.w("            Some(c) => codec.x_children(d, c, %s)" % ei_str(mname))
                self.w("            None => List.new()")
                self.w("        }")
                self.w("    }")
                self.w("    for n in items {")
                if self.kind(mem["target"]) in ("list", "map"):
                    # the item is itself the inner collection's element: read its items as flat
                    inner = self.shape(mem["target"])
                    iname = inner["member"].get("traits", {}).get("smithy.api#xmlName", "member") if inner["type"] == "list" else "entry"
                    self.w("        out.push(xd_%s(d, n, %s, true))" % (self.coll_fn(mem["target"]), ei_str(iname)))
                else:
                    self.w("        out.push(%s)" % self.xd_value("n", mem["target"], mem))
                self.w("    }")
                self.w("    out")
                self.w("}")
                self.w()
            elif k == "map":
                fn = self.coll_fn(sid)
                vt = self.ety(s["value"]["target"])
                kn = s["key"].get("traits", {}).get("smithy.api#xmlName", "key")
                vn = s["value"].get("traits", {}).get("smithy.api#xmlName", "value")
                self.w("fn xd_%s(d: xml.Doc, id: u32, name: str, flat: bool) -> Map[String, %s] {" % (fn, vt))
                self.w("    let mut out: Map[String, %s] = Map.deterministic()" % vt)
                self.w("    let entries = if flat { codec.x_children(d, id, name) } else {")
                self.w("        match codec.x_child(d, id, name) {")
                self.w("            Some(c) => codec.x_children(d, c, \"entry\")")
                self.w("            None => List.new()")
                self.w("        }")
                self.w("    }")
                self.w("    for e in entries {")
                self.w("        match (codec.x_child(d, e, %s), codec.x_child(d, e, %s)) {" % (ei_str(kn), ei_str(vn)))
                if self.kind(s["value"]["target"]) in ("list", "map"):
                    self.w("            (Some(k), Some(_)) => { out.insert(codec.x_string(d, k), xd_%s(d, e, %s, false)) }" % (self.coll_fn(s["value"]["target"]), ei_str(vn)))
                else:
                    self.w("            (Some(k), Some(n)) => { out.insert(codec.x_string(d, k), %s) }" % self.xd_value("n", s["value"]["target"], s["value"]))
                self.w("            _ => {}")
                self.w("        }")
                self.w("    }")
                self.w("    out")
                self.w("}")
                self.w()

    def ns_of(self, traits):
        """(attribute, uri) for a `@xmlNamespace`, else None."""
        ns = traits.get("smithy.api#xmlNamespace")
        if not ns:
            return None
        return ("xmlns:" + ns["prefix"] if ns.get("prefix") else "xmlns", ns["uri"])

    def xs_value(self, name_expr, expr, sid, mem, ind):
        """Statements that write `expr` as an element named name_expr (a str)."""
        k = self.kind(sid)
        p = "    " * ind
        ns = self.ns_of((mem or {}).get("traits", {}))
        if ns and k not in ("list", "map", "structure", "union"):
            leaf = self.xs_value(name_expr, expr, sid, {"target": sid, "traits": {x: y for x, y in (mem or {}).get("traits", {}).items() if x != "smithy.api#xmlNamespace"}}, ind)
            # the same text, in an element that carries the namespace
            text = leaf[0].strip()
            assert text.startswith("xml.leaf(inout xw, sys.lit(%s), " % name_expr), text
            val = text[len("xml.leaf(inout xw, sys.lit(%s), " % name_expr):-1]
            return [p + "xml.start(inout xw, sys.lit(%s))" % name_expr,
                    p + "xml.attr_put(inout xw, sys.lit(%s), sys.lit(%s))" % (ei_str(ns[0]), ei_str(ns[1])),
                    p + "xml.text_put(inout xw, %s)" % val,
                    p + "xml.end(inout xw)"]
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return [p + "xml.leaf(inout xw, sys.lit(%s), %s.bytes())" % (name_expr, expr)]
        if k == "boolean":
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.bool_text(%s).bytes())" % (name_expr, expr)]
        if k in ("byte", "short", "integer", "intEnum"):
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.int_text(%s as i64).bytes())" % (name_expr, expr)]
        if k == "long":
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.int_text(%s).bytes())" % (name_expr, expr)]
        if k in ("float", "double"):
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.f64_text(%s).bytes())" % (name_expr, expr)]
        if k == "blob":
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.blob_text(%s.copy()).bytes())" % (name_expr, expr)]
        if k == "timestamp":
            return [p + "xml.leaf(inout xw, sys.lit(%s), codec.ts_text(%s, %s).bytes())" % (name_expr, expr, self.ts_format(mem or {}, sid, "date-time"))]
        if k in ("list", "map"):
            flat = "true" if "smithy.api#xmlFlattened" in (mem or {}).get("traits", {}) else "false"
            nsk, nsv = ns or ("", "")
            return [p + "xs_%s(inout xw, %s, %s, %s, %s, %s)" % (self.coll_fn(sid), name_expr, expr, flat, ei_str(nsk), ei_str(nsv))]
        if k in ("structure", "union"):
            out = [p + "xml.start(inout xw, sys.lit(%s))" % name_expr]
            if ns:
                out.append(p + "xml.attr_put(inout xw, sys.lit(%s), sys.lit(%s))" % (ei_str(ns[0]), ei_str(ns[1])))
            return out + [p + "xs_%s(inout xw, %s)" % (self.type_name(sid), expr), p + "xml.end(inout xw)"]
        raise SystemExit("xs " + k)

    def emit_xml_ser(self, shapes):
        for sid in shapes:
            s = self.shapes[sid]
            k = s["type"]
            if k == "structure":
                name = self.type_name(sid)
                self.w("fn xs_%s(inout xw: xml.Writer, v: %s) {" % (name, name))
                # attributes first
                for mn, mem in self.members(sid):
                    if "smithy.api#xmlAttribute" in mem.get("traits", {}):
                        fld = "v." + snake(mn)
                        an = ei_str(self.xml_name(mem, mn))
                        if self.field_mode(sid, mn, mem) == "opt":
                            self.w("    match %s {" % fld)
                            self.w("        Some(a) => xml.attr_put(inout xw, sys.lit(%s), a.bytes())" % an)
                            self.w("        None => {}")
                            self.w("    }")
                        else:
                            self.w("    xml.attr_put(inout xw, sys.lit(%s), %s.bytes())" % (an, fld))
                for mn, mem in self.members(sid):
                    tr = mem.get("traits", {})
                    if "smithy.api#xmlAttribute" in tr or self.rest_bound(mem):
                        continue
                    fld = "v." + snake(mn)
                    nm = ei_str(self.xml_name(mem, mn))
                    mode = self.field_mode(sid, mn, mem)
                    if mode == "plain":
                        self.out += self.xs_value(nm, fld, mem["target"], mem, 1)
                    elif mode == "coll":
                        self.w("    if %s.len() > 0 {" % fld)
                        self.out += self.xs_value(nm, fld, mem["target"], mem, 2)
                        self.w("    }")
                    elif mode == "box":
                        self.w("    for y in %s {" % fld)
                        self.out += self.xs_value(nm, "y", mem["target"], mem, 2)
                        self.w("    }")
                    else:
                        self.w("    match %s {" % fld)
                        self.w("        Some(y) => {")
                        self.out += self.xs_value(nm, "y", mem["target"], mem, 3)
                        self.w("        }")
                        self.w("        None => {}")
                        self.w("    }")
                self.w("}")
                self.w()
            elif k == "union":
                name = self.type_name(sid)
                self.w("fn xs_%s(inout xw: xml.Writer, v: %s) {" % (name, name))
                self.w("    match v {")
                for mn, mem in self.members(sid):
                    nm = ei_str(self.xml_name(mem, mn))
                    if self.kind(mem["target"]) == "structure" and not self.members(mem["target"]) and (sid, mn) not in self.boxed:
                        self.w("        %s_%s => {" % (name, mn))
                        self.w("            xml.start(inout xw, sys.lit(%s))" % nm)
                        self.w("            xml.end(inout xw)")
                        self.w("        }")
                        continue
                    self.w("        %s_%s(y) => {" % (name, mn))
                    if (sid, mn) in self.boxed:
                        self.w("            for z in y {")
                        self.out += self.xs_value(nm, "z", mem["target"], mem, 4)
                        self.w("            }")
                    else:
                        self.out += self.xs_value(nm, "y", mem["target"], mem, 3)
                    self.w("        }")
                self.w("        %s_Unknown(_) => {}" % name)
                self.w("    }")
                self.w("}")
                self.w()
            elif k == "list":
                fn = self.coll_fn(sid)
                mem = s["member"]
                et = self.ety(mem["target"])
                mname = mem.get("traits", {}).get("smithy.api#xmlName", "member")
                self.w("fn xs_%s(inout xw: xml.Writer, name: str, v: List[%s], flat: bool, nsk: str, nsv: str) {" % (fn, et))
                self.w("    if !flat {")
                self.w("        xml.start(inout xw, sys.lit(name))")
                self.w("        if nsk != \"\" { xml.attr_put(inout xw, sys.lit(nsk), sys.lit(nsv)) }")
                self.w("    }")
                self.w("    for y in v {")
                self.w("        if flat {")
                self.out += self.xs_value("name", "y", mem["target"], mem, 3)
                self.w("        } else {")
                self.out += self.xs_value(ei_str(mname), "y", mem["target"], mem, 3)
                self.w("        }")
                self.w("    }")
                self.w("    if !flat { xml.end(inout xw) }")
                self.w("}")
                self.w()
            elif k == "map":
                fn = self.coll_fn(sid)
                vt = self.ety(s["value"]["target"])
                kn = ei_str(s["key"].get("traits", {}).get("smithy.api#xmlName", "key"))
                vn = ei_str(s["value"].get("traits", {}).get("smithy.api#xmlName", "value"))
                self.w("fn xs_%s(inout xw: xml.Writer, name: str, v: Map[String, %s], flat: bool, nsk: str, nsv: str) {" % (fn, vt))
                self.w("    if !flat {")
                self.w("        xml.start(inout xw, sys.lit(name))")
                self.w("        if nsk != \"\" { xml.attr_put(inout xw, sys.lit(nsk), sys.lit(nsv)) }")
                self.w("    }")
                self.w("    for (k, y) in codec.by_key(v.entries()) {")
                self.w("        xml.start(inout xw, sys.lit(if flat { name } else { \"entry\" }))")
                if self.ns_of(s["key"].get("traits", {})):
                    self.out += self.xs_value(kn, "k", s["key"]["target"], s["key"], 2)
                else:
                    self.w("        xml.leaf(inout xw, sys.lit(%s), k.bytes())" % kn)
                self.out += self.xs_value(vn, "y", s["value"]["target"], s["value"], 2)
                self.w("        xml.end(inout xw)")
                self.w("    }")
                self.w("    if !flat { xml.end(inout xw) }")
                self.w("}")
                self.w()

    # ---------------------------------------------------------------- REST bindings

    def rest(self):
        return self.proto in ("RestJson1", "RestXml")

    def rest_bound(self, mem, output=False):
        """Whether a member is bound to the HTTP message rather than the body; in an output,
        labels and query bindings mean nothing (the member is in the body)."""
        if not self.rest():
            return False
        tr = mem.get("traits", {})
        if output:
            return any(t in tr for t in ("smithy.api#httpHeader", "smithy.api#httpPrefixHeaders", "smithy.api#httpPayload",
                                          "smithy.api#httpResponseCode"))
        return any(t in tr for t in ("smithy.api#httpLabel", "smithy.api#httpQuery", "smithy.api#httpHeader",
                                      "smithy.api#httpPrefixHeaders", "smithy.api#httpPayload",
                                      "smithy.api#httpResponseCode", "smithy.api#httpQueryParams"))

    def zero_field(self, owner, mn, mem):
        mode = self.field_mode(owner, mn, mem)
        if mode == "opt":
            return "None"
        if mode == "box":
            return "List.new()"
        return self.zero(mem["target"])

    def text_of(self, expr, sid, mem, default_ts):
        k = self.kind(sid)
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return "%s.copy()" % expr
        if k == "boolean":
            return "codec.bool_text(%s)" % expr
        if k in ("byte", "short", "integer", "intEnum"):
            return "codec.int_text(%s as i64)" % expr
        if k == "long":
            return "codec.int_text(%s)" % expr
        if k in ("float", "double"):
            return "codec.f64_text(%s)" % expr
        if k == "blob":
            return "codec.blob_text(%s.copy())" % expr
        if k == "timestamp":
            return "codec.ts_text(%s, %s)" % (expr, self.ts_format(mem, sid, default_ts))
        raise SystemExit("text " + k)

    def header_text(self, expr, sid, mem):
        """A header's value: text_of, but a string with a media type is base64."""
        if self.kind(sid) == "string" and "smithy.api#mediaType" in self.shape(sid).get("traits", {}):
            return "codec.blob_text(%s.bytes())" % expr
        return self.text_of(expr, sid, mem, "http-date")

    def from_text(self, expr, sid, mem):
        """Reads a header value (List[u8]) as the member's type."""
        k = self.kind(sid)
        if k == "string" and "smithy.api#mediaType" in self.shape(sid).get("traits", {}):
            # a string with a media type travels in a header as base64
            return "String.from_bytes(codec.parse_blob(%s)).unwrap_or(String.from(\"\"))" % expr
        if k in ("string", "enum", "bigInteger", "bigDecimal", "document"):
            return "String.from_bytes(%s).unwrap_or(String.from(\"\"))" % expr
        if k == "boolean":
            return "bytes.eq(%s, sys.lit(\"true\"))" % expr
        if k in ("byte", "short", "integer", "intEnum"):
            return "(codec.parse_i64(%s) as i32)" % expr
        if k == "long":
            return "codec.parse_i64(%s)" % expr
        if k in ("float", "double"):
            return "codec.parse_f64(%s)" % expr
        if k == "blob":
            return "codec.parse_blob(%s)" % expr
        if k == "timestamp":
            return "codec.parse_ts(%s).unwrap_or(time.unix(0))" % expr
        if k == "list":
            et = self.shape(sid)["member"]["target"]
            if self.kind(et) in ("string", "enum"):
                return "codec.split_header(%s)" % expr
            name = "hl_" + self.coll_fn(sid)
            if name not in self.header_lists:
                self.header_lists[name] = (sid, mem)
            return "%s(%s)" % (name, expr)
        raise SystemExit("from_text " + k)

    def emit_header_lists(self):
        """A reader per header list of numbers, booleans or timestamps (from_text)."""
        done = set()
        while len(done) < len(self.header_lists):
            for name, (sid, mem) in sorted(self.header_lists.items()):
                if name in done:
                    continue
                done.add(name)
                em = self.shape(sid)["member"]
                et = em["target"]
                ty = self.ety(et)
                http_date = self.kind(et) == "timestamp" and self.ts_format(em, et, "http-date") == "codec.HTTP_DATE"
                self.w("fn %s(v: List[u8]) -> List[%s] {" % (name, ty))
                self.w("    let mut out: List[%s] = List.new()" % ty)
                self.w("    for s in %s(v) {" % ("codec.split_http_dates" if http_date else "codec.split_header"))
                self.w("        out.push(%s)" % self.from_text("s.bytes()", et, em))
                self.w("    }")
                self.w("    out")
                self.w("}")
                self.w()

    def emit_rest_input(self, op, inp):
        http_t = op["traits"]["smithy.api#http"]
        uri = http_t["uri"]
        path, _, litq = uri.partition("?")
        if self.s3:
            path = re.sub(r"^/\{Bucket\}", "", path) or "/"
            if not path.startswith("/"):
                path = "/" + path
        mems = dict(self.members(inp)) if inp else {}
        self.w("    req.method = String.from(%s)" % ei_str(http_t["method"]))
        self.w("    let mut path = String.from(\"\")")
        for part in re.split(r"(\{[^}]+\})", path):
            if not part:
                continue
            if part.startswith("{"):
                lname = part[1:-1]
                greedy = lname.endswith("+")
                lname = lname.rstrip("+")
                mn = next(n for n, m in mems.items() if n == lname or m.get("traits", {}).get("smithy.api#httpLabel") is not None and n == lname)
                mem = mems[mn]
                fld = "input." + snake(mn)
                txt = self.text_of(fld if self.field_mode(inp, mn, mem) != "opt" else "x", mem["target"], mem, "date-time")
                if self.field_mode(inp, mn, mem) == "opt":
                    self.w("    match %s {" % fld)
                    self.w("        Some(x) => path.append(codec.label(%s, %s))" % (txt, "true" if greedy else "false"))
                    self.w("        None => {}")
                    self.w("    }")
                else:
                    self.w("    path.append(codec.label(%s, %s))" % (txt, "true" if greedy else "false"))
            else:
                self.w("    path.push_str(%s)" % ei_str(part))
        self.w("    req.path = path")
        for q in [x for x in litq.split("&") if x]:
            k, _, v = q.partition("=")
            self.w("    req.query.push((String.from(%s), String.from(%s)))" % (ei_str(k), ei_str(v)))
        payload = None
        body_members = []
        for mn, mem in mems.items():
            tr = mem.get("traits", {})
            fld = "input." + snake(mn)
            mode = self.field_mode(inp, mn, mem)
            t = mem["target"]
            if "smithy.api#httpLabel" in tr:
                continue
            if "smithy.api#httpQuery" in tr:
                qn = tr["smithy.api#httpQuery"]
                if self.kind(t) == "list":
                    et = self.shape(t)["member"]
                    self.w("    for x in %s {" % fld)
                    self.w("        req.query.push(codec.query_pair(String.from(%s), %s))" % (ei_str(qn), self.text_of("x", et["target"], et, "date-time")))
                    self.w("    }")
                elif mode == "opt":
                    self.w("    match %s {" % fld)
                    self.w("        Some(x) => req.query.push(codec.query_pair(String.from(%s), %s))" % (ei_str(qn), self.text_of("x", t, mem, "date-time")))
                    self.w("        None => {}")
                    self.w("    }")
                else:
                    self.w("    req.query.push(codec.query_pair(String.from(%s), %s))" % (ei_str(qn), self.text_of(fld, t, mem, "date-time")))
                continue
            if "smithy.api#httpHeader" in tr:
                hn = tr["smithy.api#httpHeader"]
                if self.kind(t) == "list":
                    et = self.shape(t)["member"]
                    self.w("    if %s.len() > 0 {" % fld)
                    self.w("        let mut items: List[String] = List.new()")
                    self.w("        for x in %s { items.push(%s) }" % (fld, self.text_of("x", et["target"], et, "http-date")))
                    plain = self.kind(et["target"]) == "timestamp" and self.ts_format(et, et["target"], "http-date") == "codec.HTTP_DATE"
                    self.w("        req.header(%s, codec.%s(items))" % (ei_str(hn), "header_list_plain" if plain else "header_list"))
                    self.w("    }")
                elif mode == "opt":
                    self.w("    match %s {" % fld)
                    self.w("        Some(x) => req.header(%s, %s.bytes())" % (ei_str(hn), self.header_text("x", t, mem)))
                    self.w("        None => {}")
                    self.w("    }")
                else:
                    self.w("    req.header(%s, %s.bytes())" % (ei_str(hn), self.header_text(fld, t, mem)))
                continue
            if "smithy.api#httpPrefixHeaders" in tr:
                pre = tr["smithy.api#httpPrefixHeaders"]
                named = [m.get("traits", {})["smithy.api#httpHeader"].lower() for m in mems.values() if "smithy.api#httpHeader" in m.get("traits", {})]
                self.w("    for (k, x) in %s.entries() {" % fld)
                if named and pre == "":
                    # a member bound to the header wins over the map's entry
                    self.w("        if %s { continue }" % " || ".join("http.eq_ci_s(k.bytes(), %s)" % ei_str(n) for n in named))
                self.w("        let mut hn = sys.lit(%s)" % ei_str(pre))
                self.w("        bytes.append(inout hn, k.bytes())")
                self.w("        req.headers.push(http.Header(hn, x.bytes()))")
                self.w("    }")
                continue
            if "smithy.api#httpPayload" in tr:
                payload = (mn, mem)
                continue
            if "smithy.api#httpQueryParams" in tr:
                # an @httpQuery member's name wins over the map's
                named = [m.get("traits", {})["smithy.api#httpQuery"] for m in mems.values() if "smithy.api#httpQuery" in m.get("traits", {})]
                vt = self.shape(t)["value"]["target"]
                if named:
                    self.w("    for (k, x) in %s.entries() {" % fld)
                    self.w("        if %s { continue }" % " || ".join("k == String.from(%s)" % ei_str(n) for n in named))
                    if self.kind(vt) == "list":
                        self.w("        for y in x { req.query.push(codec.query_pair(k.copy(), y.copy())) }")
                    else:
                        self.w("        req.query.push(codec.query_pair(k.copy(), x.copy()))")
                    self.w("    }")
                elif self.kind(vt) == "list":
                    self.w("    for (k, x) in %s.entries() {" % fld)
                    self.w("        for y in x { req.query.push(codec.query_pair(k.copy(), y.copy())) }")
                    self.w("    }")
                else:
                    self.w("    for (k, x) in %s.entries() { req.query.push(codec.query_pair(k.copy(), x.copy())) }" % fld)
                continue
            body_members.append((mn, mem))
        if payload:
            mn, mem = payload
            fld = "input." + snake(mn)
            mode = self.field_mode(inp, mn, mem)
            t = mem["target"]
            k = self.kind(t)
            v = "x" if mode == "opt" else fld
            if mode == "opt":
                self.w("    match %s {" % fld)
                self.w("        Some(x) => {")
                ind = 3
            else:
                ind = 1
            p = "    " * ind
            if k == "blob":
                self.w(p + "req.body = %s.copy()" % v)
                ct = self.shape(t).get("traits", {}).get("smithy.api#mediaType", "application/octet-stream")
                self.w(p + "if client.header_value(req, \"Content-Type\").is_none() { req.header(\"Content-Type\", sys.lit(%s)) }" % ei_str(ct))
            elif k in ("string", "enum"):
                self.w(p + "req.body = %s.bytes()" % v)
                ct = self.shape(t).get("traits", {}).get("smithy.api#mediaType", "text/plain")
                self.w(p + "if client.header_value(req, \"Content-Type\").is_none() { req.header(\"Content-Type\", sys.lit(%s)) }" % ei_str(ct))
            elif k == "document":
                self.w(p + "req.body = %s.bytes()" % v)
                self.w(p + "req.header(\"Content-Type\", sys.lit(\"application/json\"))")
            elif k in ("structure", "union"):
                if self.proto == "RestJson1":
                    self.w(p + "let mut w = json.writer()")
                    self.w(p + "js_%s(inout w, %s)" % (self.type_name(t), v))
                    self.w(p + "req.body = w.out")
                    self.w(p + "req.header(\"Content-Type\", sys.lit(\"application/json\"))")
                else:
                    root = mem.get("traits", {}).get("smithy.api#xmlName") or self.shape(t).get("traits", {}).get("smithy.api#xmlName") or local(t)
                    self.w(p + "let mut xw = xml.writer()")
                    self.w(p + "xml.start(inout xw, sys.lit(%s))" % ei_str(root))
                    ns = self.ns_of(mem.get("traits", {})) or self.ns_of(self.shape(t).get("traits", {})) or (self.xmlns and ("xmlns", self.xmlns))
                    if ns:
                        self.w(p + "xml.attr_put(inout xw, sys.lit(%s), sys.lit(%s))" % (ei_str(ns[0]), ei_str(ns[1])))
                    self.w(p + "xs_%s(inout xw, %s)" % (self.type_name(t), v))
                    self.w(p + "xml.end(inout xw)")
                    self.w(p + "req.body = xml.finish(xw).unwrap_or(List.new())")
                    self.w(p + "req.header(\"Content-Type\", sys.lit(\"application/xml\"))")
            else:
                self.w(p + "req.body = %s.bytes()" % self.text_of(v, t, mem, "date-time"))
            if mode == "opt":
                self.w("        }")
                if self.proto == "RestJson1" and k == "structure":
                    # an unset structure payload is an empty object
                    self.w("        None => {")
                    self.w("            req.body = sys.lit(\"{{}}\")")
                    self.w("            req.header(\"Content-Type\", sys.lit(\"application/json\"))")
                    self.w("        }")
                else:
                    self.w("        None => {}")
                self.w("    }")
        elif body_members:
            if self.proto == "RestJson1":
                self.w("    let mut w = json.writer()")
                self.w("    js_%s(inout w, input)" % self.type_name(inp))
                self.w("    req.body = w.out")
                self.w("    req.header(\"Content-Type\", sys.lit(\"application/json\"))")
            else:
                root = self.shape(inp).get("traits", {}).get("smithy.api#xmlName") or local(inp)
                self.w("    let mut xw = xml.writer()")
                self.w("    xml.start(inout xw, sys.lit(%s))" % ei_str(root))
                ns = self.ns_of(self.shape(inp).get("traits", {})) or (self.xmlns and ("xmlns", self.xmlns))
                if ns:
                    self.w("    xml.attr_put(inout xw, sys.lit(%s), sys.lit(%s))" % (ei_str(ns[0]), ei_str(ns[1])))
                self.w("    xs_%s(inout xw, input)" % self.type_name(inp))
                self.w("    xml.end(inout xw)")
                self.w("    req.body = xml.finish(xw).unwrap_or(List.new())")
                self.w("    req.header(\"Content-Type\", sys.lit(\"application/xml\"))")

    def emit_rest_output(self, op, out_sid):
        mems = self.members(out_sid)
        name = self.type_name(out_sid)
        payload = next(((mn, m) for mn, m in mems if "smithy.api#httpPayload" in m.get("traits", {})), None)
        body = [(mn, m) for mn, m in mems if not self.rest_bound(m, True)]
        if body:
            if self.proto == "RestJson1":
                self.w("    let d = match codec.j_parse(resp.body.copy()) {")
                self.w("        Ok(x) => x")
                self.w("        Err(m) => return Err(client.Decode(m))")
                self.w("    }")
                self.w("    let mut out = jd_%s(d, d.root)" % name)
            else:
                self.w("    let d = match codec.x_parse(resp.body.copy()) {")
                self.w("        Ok(x) => x")
                self.w("        Err(m) => return Err(client.Decode(m))")
                self.w("    }")
                self.w("    let mut out = xd_%s(d, xml.root(d))" % name)
        else:
            self.w("    let mut out = zero_%s()" % name)
        for mn, mem in mems:
            tr = mem.get("traits", {})
            fld = "out." + snake(mn)
            t = mem["target"]
            mode = self.field_mode(out_sid, mn, mem)
            if "smithy.api#httpHeader" in tr:
                hn = tr["smithy.api#httpHeader"]
                val = self.from_text("h", t, mem)
                self.w("    match client.header_of(resp, %s) {" % ei_str(hn))
                if mode == "opt":
                    self.w("        Some(h) => { %s = Some(%s) }" % (fld, val))
                else:
                    self.w("        Some(h) => { %s = %s }" % (fld, val))
                self.w("        None => {}")
                self.w("    }")
            elif "smithy.api#httpPrefixHeaders" in tr:
                pre = tr["smithy.api#httpPrefixHeaders"].lower()
                self.w("    for h in resp.headers {")
                self.w("        let ln = codec.lower(h.name.copy())")
                self.w("        if bytes.starts_with(ln, sys.lit(%s)) {" % ei_str(pre))
                self.w("            %s.insert(String.from_bytes(bytes.slice(ln, %d, ln.len())).unwrap_or(String.from(\"\")), String.from_bytes(h.value.copy()).unwrap_or(String.from(\"\")))" % (fld, len(pre)))
                self.w("        }")
                self.w("    }")
            elif "smithy.api#httpResponseCode" in tr:
                if mode == "opt":
                    self.w("    %s = Some(resp.status)" % fld)
                else:
                    self.w("    %s = resp.status" % fld)
            elif "smithy.api#httpPayload" in tr:
                k = self.kind(t)
                if k == "blob":
                    v = "resp.body.copy()"
                elif k in ("string", "enum"):
                    v = "String.from_bytes(resp.body.copy()).unwrap_or(String.from(\"\"))"
                elif k in ("structure", "union"):
                    if self.proto == "RestJson1":
                        self.w("    let pd = match codec.j_parse(resp.body.copy()) {")
                        self.w("        Ok(x) => x")
                        self.w("        Err(m) => return Err(client.Decode(m))")
                        self.w("    }")
                        v = "jd_%s(pd, pd.root)" % self.type_name(t)
                    else:
                        self.w("    let pd = match codec.x_parse(resp.body.copy()) {")
                        self.w("        Ok(x) => x")
                        self.w("        Err(m) => return Err(client.Decode(m))")
                        self.w("    }")
                        v = "xd_%s(pd, xml.root(pd))" % self.type_name(t)
                elif k == "document":
                    self.w("    let pd = match codec.j_parse(resp.body.copy()) {")
                    self.w("        Ok(x) => x")
                    self.w("        Err(m) => return Err(client.Decode(m))")
                    self.w("    }")
                    v = "codec.j_raw(pd, pd.root)"
                else:
                    v = self.from_text("resp.body.copy()", t, mem)
                if mode == "opt":
                    if k in ("structure", "union", "blob", "string", "enum", "document"):
                        self.w("    if resp.body.len() > 0 { %s = Some(%s) }" % (fld, v))
                    else:
                        self.w("    %s = Some(%s)" % (fld, v))
                else:
                    self.w("    %s = %s" % (fld, v))
        self.w("    Ok(out)")

    # ---------------------------------------------------------------- operations

    def emit_ops(self):
        for oid in self.ops:
            op = self.shapes[oid]
            oname = local(oid)
            fname = snake(oname)
            inp = op.get("input", {}).get("target")
            out = op.get("output", {}).get("target")
            if inp == "smithy.api#Unit":
                inp = None
            if out == "smithy.api#Unit":
                out = None
            d = doc_line(op.get("traits", {}).get("smithy.api#documentation"))
            if d:
                self.w("/// " + d)
            params = "c: Client"
            if inp:
                params += ", input: %s" % self.type_name(inp)
            ret = self.type_name(out) if out else "()"
            self.w("pub fn %s(%s) -> Result[%s, client.Error] uses net, io, clock, threads, fs {" % (fname, params, ret))
            self.w("    let mut req = client.request(%s)" % ei_str(oname))
            tr = op.get("traits", {})
            # idempotency tokens
            if inp:
                for mn, mem in self.members(inp):
                    if "smithy.api#idempotencyToken" in mem.get("traits", {}) and self.field_mode(inp, mn, mem) == "opt":
                        self.w("    let mut input = input.copy()")
                        self.w("    if input.%s.is_none() { input.%s = Some(client.token()) }" % (snake(mn), snake(mn)))
                        break
            if self.proto in ("AwsJson1_0", "AwsJson1_1"):
                ct = "application/x-amz-json-1.0" if self.proto == "AwsJson1_0" else "application/x-amz-json-1.1"
                self.w("    req.header(\"Content-Type\", sys.lit(%s))" % ei_str(ct))
                self.w("    req.header(\"X-Amz-Target\", sys.lit(%s))" % ei_str(local(self.svc_id) + "." + oname))
                if inp:
                    self.w("    let mut w = json.writer()")
                    self.w("    js_%s(inout w, input)" % self.type_name(inp))
                    self.w("    req.body = w.out")
                else:
                    self.w("    req.body = sys.lit(\"{{}}\")")
            elif self.proto == "AwsQuery":
                self.w("    let mut f: List[(String, String)] = List.new()")
                self.w("    f.push((String.from(\"Action\"), String.from(%s)))" % ei_str(oname))
                self.w("    f.push((String.from(\"Version\"), String.from(%s)))" % ei_str(self.version))
                if inp:
                    self.w("    qs_%s(inout f, String.from(\"\"), input)" % self.type_name(inp))
                self.w("    req.header(\"Content-Type\", sys.lit(\"application/x-www-form-urlencoded\"))")
                self.w("    req.body = codec.form_body(f)")
            else:
                self.emit_rest_input(op, inp)
                if "aws.auth#unsignedPayload" in tr:
                    self.w("    req.unsigned_payload = true")
                hc = tr.get("aws.protocols#httpChecksum", {})
                if hc.get("requestChecksumRequired") or hc.get("requestAlgorithmMember"):
                    self.w("    if client.header_value(req, \"x-amz-checksum-crc32\").is_none() {")
                    self.w("        req.header(\"x-amz-checksum-crc32\", codec.crc32_b64(req.body).bytes())")
                    self.w("    }")
            if "smithy.api#httpChecksumRequired" in tr and not tr.get("aws.protocols#httpChecksum"):
                self.w("    req.header(\"Content-MD5\", codec.md5_b64(req.body).bytes())")
            if "gzip" in tr.get("smithy.api#requestCompression", {}).get("encodings", []):
                self.w("    req.compress = true")
            hp = tr.get("smithy.api#endpoint", {}).get("hostPrefix")
            if hp:
                mems = dict(self.members(inp)) if inp else {}
                self.w("    let mut hp = String.from(\"\")")
                for part in re.split(r"(\{[^}]+\})", hp):
                    if not part:
                        continue
                    if part.startswith("{"):
                        mn = part[1:-1]
                        mode = self.field_mode(inp, mn, mems[mn])
                        if mode == "opt":
                            self.w("    hp.append(input.%s.copy().unwrap_or(String.from(\"\")))" % snake(mn))
                        else:
                            self.w("    hp.append(input.%s.copy())" % snake(mn))
                    else:
                        self.w("    hp.push_str(%s)" % ei_str(part))
                self.w("    req.host_prefix = hp")
            # endpoint parameters
            for pn, pv in tr.get("smithy.rules#staticContextParams", {}).items():
                v = pv["value"]
                if isinstance(v, bool):
                    self.w("    req.param(%s, endpoints.Bool(%s))" % (ei_str(pn), "true" if v else "false"))
                else:
                    self.w("    req.param(%s, endpoints.Str(String.from(%s)))" % (ei_str(pn), ei_str(v)))
            if inp:
                for mn, mem in self.members(inp):
                    cp = mem.get("traits", {}).get("smithy.rules#contextParam")
                    if not cp:
                        continue
                    k = self.kind(mem["target"])
                    fld = "input." + snake(mn)
                    mode = self.field_mode(inp, mn, mem)
                    if k in ("string", "enum"):
                        wrap = "endpoints.Str(%s.copy())"
                    elif k == "boolean":
                        wrap = "endpoints.Bool(%s)"
                    else:
                        continue
                    if mode == "opt":
                        self.w("    match %s {" % fld)
                        self.w("        Some(x) => req.param(%s, %s)" % (ei_str(cp["name"]), wrap % "x"))
                        self.w("        None => {}")
                        self.w("    }")
                    else:
                        self.w("    req.param(%s, %s)" % (ei_str(cp["name"]), wrap % fld))
            self.w("    let resp = runtime.invoke(c.cfg, c.svc, req)?")
            if not out:
                self.w("    let _unused = resp.status")
                self.w("    Ok(())")
            elif self.proto in ("AwsJson1_0", "AwsJson1_1"):
                self.w("    let d = match codec.j_parse(resp.body) {")
                self.w("        Ok(x) => x")
                self.w("        Err(m) => return Err(client.Decode(m))")
                self.w("    }")
                self.w("    Ok(jd_%s(d, d.root))" % self.type_name(out))
            elif self.proto == "AwsQuery":
                self.w("    let d = match codec.x_parse(resp.body) {")
                self.w("        Ok(x) => x")
                self.w("        Err(m) => return Err(client.Decode(m))")
                self.w("    }")
                self.w("    match codec.x_child(d, xml.root(d), %s) {" % ei_str(oname + "Result"))
                self.w("        Some(r) => Ok(xd_%s(d, r))" % self.type_name(out))
                self.w("        None => Ok(zero_%s())" % self.type_name(out))
                self.w("    }")
            else:
                if "aws.customizations#s3UnwrappedXmlOutput" in tr:
                    # the payload is the root element itself
                    mn, mem = self.members(out)[0]
                    self.w("    let d = match codec.x_parse(resp.body) {")
                    self.w("        Ok(x) => x")
                    self.w("        Err(m) => return Err(client.Decode(m))")
                    self.w("    }")
                    self.w("    let mut out = zero_%s()" % self.type_name(out))
                    self.w("    let t = codec.x_string(d, xml.root(d))")
                    self.w("    if !t.is_empty() { out.%s = Some(t) }" % snake(mn))
                    self.w("    Ok(out)")
                else:
                    self.emit_rest_output(op, out)
            self.w("}")
            self.w()
            self.emit_pages(oid, op, fname, inp, out)

    def emit_pages(self, oid, op, fname, inp, out):
        p = op.get("traits", {}).get("smithy.api#paginated")
        if p is None or not inp or not out:
            return
        p = dict(self.svc_paginated, **p)
        it, ot = p.get("inputToken"), p.get("outputToken")
        if not it or not ot or "." in ot or "." in it:
            return
        im = dict(self.members(inp)).get(it)
        om = dict(self.members(out)).get(ot)
        if im is None or om is None:
            return
        ik, ok = self.kind(im["target"]), self.kind(om["target"])
        string_tok = ik in ("string", "enum") and ok in ("string", "enum") and self.field_mode(inp, it, im) == "opt" and self.field_mode(out, ot, om) == "opt"
        map_tok = ik == "map" and ok == "map"
        if not (string_tok or map_tok):
            return
        self.w("/// Every page of `%s`: calls it again with each page's `%s` until there is none (at most `max_pages`)." % (fname, ot))
        self.w("pub fn %s_pages(c: Client, input: %s, max_pages: usize) -> Result[List[%s], client.Error] uses net, io, clock, threads, fs {" % (fname, self.type_name(inp), self.type_name(out)))
        self.w("    let mut pages: List[%s] = List.new()" % self.type_name(out))
        self.w("    let mut next = input.copy()")
        self.w("    while pages.len() < max_pages {")
        self.w("        let page = %s(c, next.copy())?" % fname)
        self.w("        let token = page.%s.copy()" % snake(ot))
        self.w("        pages.push(page)")
        if string_tok:
            self.w("        match token {")
            self.w("            Some(t) => {")
            self.w("                if t.is_empty() { break }")
            self.w("                match next.%s {" % snake(it))
            self.w("                    Some(prev) => { if prev == t { break } }")
            self.w("                    None => {}")
            self.w("                }")
            self.w("                next.%s = Some(t)" % snake(it))
            self.w("            }")
            self.w("            None => break")
            self.w("        }")
        else:
            self.w("        if token.len() == 0 { break }")
            self.w("        next.%s = token" % snake(it))
        self.w("    }")
        self.w("    Ok(pages)")
        self.w("}")
        self.w()

    def path_fn(self, out, path, fname):
        """A function out -> Option[String] for a dotted member path, or None if unsupported."""
        segs = path.split(".")
        if not all(re.fullmatch(r"[A-Za-z0-9_]+", x) for x in segs):
            return None
        lines = ["fn %s(v: %s) -> Option[String] {" % (fname, self.type_name(out))]
        cur_sid = out
        expr = "v"
        depth = 1
        closes = []
        for i, seg in enumerate(segs):
            mems = dict(self.members(cur_sid))
            if seg not in mems:
                return None
            mem = mems[seg]
            mode = self.field_mode(cur_sid, seg, mem)
            t = mem["target"]
            last = i == len(segs) - 1
            k = self.kind(t)
            p = "    " * depth
            if last:
                if k not in ("string", "enum") or mode not in ("opt", "plain"):
                    return None
                if mode == "opt":
                    lines.append(p + "%s.%s.copy()" % (expr, snake(seg)))
                else:
                    lines.append(p + "Some(%s.%s.copy())" % (expr, snake(seg)))
            else:
                if k != "structure" or mode not in ("opt", "plain"):
                    return None
                if mode == "opt":
                    var = "x%d" % i
                    lines.append(p + "match %s.%s {" % (expr, snake(seg)))
                    lines.append(p + "    Some(%s) => {" % var)
                    closes.append(depth)
                    expr = var
                    depth += 2
                else:
                    expr = "%s.%s" % (expr, snake(seg))
                cur_sid = t
        while closes:
            d = closes.pop()
            p = "    " * d
            lines.append(p + "    }")
            lines.append(p + "    None => None")
            lines.append(p + "}")
        lines.append("}")
        return lines

    def emit_waiters(self):
        n = 0
        for oid in self.ops:
            op = self.shapes[oid]
            ws = op.get("traits", {}).get("smithy.waiters#waitable")
            if not ws:
                continue
            inp = op.get("input", {}).get("target")
            out = op.get("output", {}).get("target")
            if inp in (None, "smithy.api#Unit") or out in (None, "smithy.api#Unit"):
                continue
            fname = snake(local(oid))
            for wn, wv in sorted(ws.items()):
                checks = []  # (state, kind, data)
                helpers = []
                ok = True
                for a in wv["acceptors"]:
                    (mk, mv), = a["matcher"].items()
                    if mk == "success":
                        checks.append((a["state"], "success", mv))
                    elif mk == "errorType":
                        checks.append((a["state"], "error", mv))
                    elif mk == "output" and mv.get("comparator") == "stringEquals":
                        hn = "wp%d" % n
                        n += 1
                        lines = self.path_fn(out, mv["path"], hn)
                        if lines is None:
                            ok = False
                            break
                        helpers.append(lines)
                        checks.append((a["state"], "output", (hn, mv["expected"])))
                    else:
                        ok = False
                        break
                if not ok:
                    continue
                for h in helpers:
                    self.out += h
                    self.w()
                mn, mx = wv.get("minDelay", 2), wv.get("maxDelay", 120)
                d = doc_line(wv.get("documentation")) or ("Waits for %s." % wn)
                self.w("/// %s Polls `%s` (%d to %d s apart) for at most `max_wait_secs`." % (d, fname, mn, mx))
                self.w("pub fn wait_%s(c: Client, input: %s, max_wait_secs: i64) -> Result[(), client.Error] uses net, io, clock, threads, fs {" % (snake(wn), self.type_name(inp)))
                self.w("    let started = time.now_utc()")
                self.w("    let mut attempt: u32 = 0")
                self.w("    while true {")
                self.w("        attempt += 1")
                self.w("        let r = %s(c, input.copy())" % fname)
                self.w("        // 1 success, 2 failure, 3 retry, 0 no acceptor matched")
                self.w("        let mut state = 0")
                self.w("        let mut err: Option[client.Error] = None")
                self.w("        match r {")
                self.w("            Ok(o) => {")
                code = {"success": 1, "failure": 2, "retry": 3}
                for st, kind, data in checks:
                    if kind == "success" and data is True:
                        self.w("                if state == 0 { state = %d }" % code[st])
                    elif kind == "output":
                        hn, exp = data
                        self.w("                if state == 0 && %s(o.copy()) == Some(String.from(%s)) { state = %d }" % (hn, ei_str(exp), code[st]))
                self.w("                let _o = o")
                self.w("            }")
                self.w("            Err(e) => {")
                self.w("                let code = client.code(e.copy()).unwrap_or(String.from(\"\"))")
                for st, kind, data in checks:
                    if kind == "error":
                        self.w("                if state == 0 && code == String.from(%s) { state = %d }" % (ei_str(data), code[st]))
                    elif kind == "success" and data is False:
                        self.w("                if state == 0 { state = %d }" % code[st])
                self.w("                err = Some(e)")
                self.w("            }")
                self.w("        }")
                self.w("        if state == 1 { return Ok(()) }")
                self.w("        if state == 2 { return Err(client.Waiter(String.from(%s))) }" % ei_str("%s: reached a failure state" % wn))
                self.w("        if state == 0 {")
                self.w("            match err {")
                self.w("                Some(e) => return Err(e)")
                self.w("                None => {}")
                self.w("            }")
                self.w("        }")
                self.w("        if !client.waiter_pause(attempt, %d, %d, started, max_wait_secs) {" % (mn, mx))
                self.w("            return Err(client.Waiter(String.from(%s)))" % ei_str("%s: timed out" % wn))
                self.w("        }")
                self.w("    }")
                self.w("    Err(client.Waiter(String.from(\"unreachable\")))")
                self.w("}")
                self.w()

    # ---------------------------------------------------------------- module

    def generate(self, model_dir):
        shapes = self.reachable()
        self.find_cycles(shapes)
        for sid in shapes:
            if self.shapes[sid]["type"] in ("structure", "union"):
                self.type_name(sid)
        ins, outs = set(), set()

        def mark(sid, into):
            if sid is None or sid.startswith("smithy.api#") or sid in into:
                return
            into.add(sid)
            s = self.shapes[sid]
            for mem in s.get("members", {}).values():
                mark(mem["target"], into)
            if s["type"] == "list":
                mark(s["member"]["target"], into)
            if s["type"] == "map":
                mark(s["value"]["target"], into)

        for oid in self.ops:
            op = self.shapes[oid]
            mark(op.get("input", {}).get("target"), ins)
            mark(op.get("output", {}).get("target"), outs)
        title = self.svc.get("traits", {}).get("smithy.api#title", self.sdk_id)
        if self.header:
            for line in self.header:
                self.w(line)
        else:
            self.w("//! aws.%s: %s (generated from the Smithy model; %d operations)." % (self.module, title, len(self.ops)))
            self.w("//!")
            self.w("//! Generated by scripts/codegen.py from api-models-aws %s (models/%s): do not edit." % (MODELS_PIN[:12], model_dir))
        self.w()
        self.w("import core.sys")
        self.w("import std.bytes")
        self.w("import std.time")
        self.w("import http")
        self.w("import json")
        self.w("import smithy.client")
        self.w("import smithy.codec")
        self.w("import smithy.rules as endpoints")
        self.w("import smithy.xml")
        self.w("import aws.client as runtime")
        self.w("import aws.partitions")
        self.w()
        self.w("/// A %s client: the shared configuration and the service's endpoint rules." % self.sdk_id)
        self.w("pub type Client = { cfg: runtime.Config, svc: runtime.Service }")
        self.w()
        self.w("/// A client with the settings in `cfg`.")
        self.w("pub fn new(cfg: runtime.Config) -> Result[Client, String] {")
        self.w("    let rules = partitions.ruleset(sys.lit(RULES))?")
        self.w("    Ok(Client(cfg, runtime.Service(String.from(%s), String.from(%s), client.%s, String.from(%s), rules, String.from(%s), %s)))" % (
            ei_str(self.sdk_id), ei_str(self.signing), self.proto, ei_str(self.version), ei_str(local(self.svc_id)), "true" if self.s3 else "false"))
        self.w("}")
        self.w()
        self.emit_types(shapes)
        self.emit_ctors(shapes)
        if self.proto in ("AwsJson1_0", "AwsJson1_1", "RestJson1"):
            self.emit_json(shapes, ins, outs)
        elif self.proto == "AwsQuery":
            self.emit_query([s for s in shapes if s in ins])
            self.emit_xml_de([s for s in shapes if s in outs])
        else:
            self.emit_xml_ser([s for s in shapes if s in ins])
            self.emit_xml_de([s for s in shapes if s in outs])
        self.emit_ops()
        self.emit_header_lists()
        self.emit_waiters()
        self.w("const RULES: str = %s" % ei_str(json.dumps(self.rules, separators=(",", ":"))))
        return "\n".join(self.out) + "\n"


def main():
    models = sys.argv[1]
    wanted = sys.argv[2:] or list(SERVICES)
    here = os.path.dirname(os.path.abspath(__file__))
    import glob
    for d in wanted:
        f = glob.glob(os.path.join(models, "models", d, "service", "*", "*.json"))[0]
        g = Gen(json.load(open(f)), SERVICES[d])
        text = g.generate(d)
        open(os.path.join(here, "..", SERVICES[d] + ".ei"), "w").write(text)
        print("%s: %d operations, %d lines" % (SERVICES[d], len(g.ops), text.count("\n")))


if __name__ == "__main__":
    main()
