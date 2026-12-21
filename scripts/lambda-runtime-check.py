#!/usr/bin/env python3
"""Runs examples/lambda-echo against a stand-in for the Lambda Runtime API and checks what
it answered. usage: lambda-runtime-check.py <command that runs the example...>"""
import http.server
import json
import os
import subprocess
import sys
import threading

EVENTS = [("req-1", b'{"a": 1}'), ("req-2", b'"not an object"')]
got = {}
served = [0]


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path != "/2018-06-01/runtime/invocation/next":
            self.send_error(404)
            return
        i = served[0]
        served[0] += 1
        if i >= len(EVENTS):
            self.send_response(500)  # ends the example's loop
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        rid, body = EVENTS[i]
        self.send_response(200)
        self.send_header("Lambda-Runtime-Aws-Request-Id", rid)
        self.send_header("Lambda-Runtime-Deadline-Ms", "9999999999999")
        self.send_header("Lambda-Runtime-Invoked-Function-Arn", "arn:aws:lambda:us-east-1:000000000000:function:echo")
        self.send_header("Lambda-Runtime-Trace-Id", "Root=1-5759e988-bd862e3fe1be46a994272793")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        got[self.path] = (body.decode(), self.headers.get("Lambda-Runtime-Function-Error-Type"))
        self.send_response(202)
        self.send_header("Content-Length", "0")
        self.end_headers()


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = dict(os.environ, AWS_LAMBDA_RUNTIME_API="127.0.0.1:%d" % srv.server_address[1])
p = subprocess.run(sys.argv[1:], env=env, capture_output=True, text=True, timeout=300)
srv.shutdown()
ok = True
r1 = got.get("/2018-06-01/runtime/invocation/req-1/response")
e2 = got.get("/2018-06-01/runtime/invocation/req-2/error")
want1 = '{"echo":{"a": 1}}'
print("response 1:", r1)
print("error 2:", e2)
if not r1 or r1[0] != want1:
    ok = False
if not e2 or e2[1] != "InvalidEvent" or json.loads(e2[0]) != {"errorMessage": "the event is not a JSON object", "errorType": "InvalidEvent"}:
    ok = False
if "answered 500" not in p.stdout:
    ok = False
print("stdout:", p.stdout.strip(), p.stderr.strip()[:300])
print("OK" if ok else "FAIL")
sys.exit(0 if ok else 1)
