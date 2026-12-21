#!/usr/bin/env python3
"""Offline protocol check: runs checks/protocols.ei against a stand-in AWS endpoint that
checks each request (method, path, query, headers, body) and answers as the service would.

usage: protocol-check.py <command that runs checks/protocols.ei...>
"""
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.parse

problems = []


def want(cond, what):
    if not cond:
        problems.append(what)


def reply(h, status, body, ctype, headers=()):
    b = body.encode() if isinstance(body, str) else body
    h.send_response(status)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(b)))
    h.send_header("x-amzn-RequestId", "rid-1")
    for k, v in headers:
        h.send_header(k, v)
    h.end_headers()
    h.wfile.write(b)


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def body(self):
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def common(self):
        auth = self.headers.get("Authorization", "")
        want(auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/"), "signed: " + auth[:60])
        want(self.headers.get("X-Amz-Date"), "x-amz-date")

    def do_GET(self):
        self.common()
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
        if u.path.rstrip("/") == "/bkt" and q.get("list-type") == ["2"]:
            want(q.get("prefix") == ["a b/"], "s3 list prefix %r" % q)
            reply(self, 200, """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>bkt</Name><Prefix>a b/</Prefix><KeyCount>2</KeyCount><MaxKeys>1000</MaxKeys><IsTruncated>false</IsTruncated>
<Contents><Key>a b/1.txt</Key><LastModified>2024-01-02T03:04:05.000Z</LastModified><ETag>"x"</ETag><Size>1</Size><StorageClass>STANDARD</StorageClass></Contents>
<Contents><Key>a b/c+d.txt</Key><LastModified>2024-05-06T07:08:09.500Z</LastModified><ETag>"y"</ETag><Size>4</Size><StorageClass>STANDARD</StorageClass></Contents>
</ListBucketResult>""", "application/xml")
            return
        if u.path == "/bkt/missing":
            reply(self, 404, """<?xml version="1.0" encoding="UTF-8"?><Error><Code>NoSuchKey</Code><Message>The specified key does not exist.</Message><Key>missing</Key><RequestId>s3-rid</RequestId></Error>""", "application/xml")
            return
        problems.append("unexpected GET " + self.path)
        reply(self, 400, "", "text/plain")

    def do_PUT(self):
        self.common()
        b = self.body()
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/bkt/a%20b/c%2Bd.txt":
            want(u.query == "x-id=PutObject", "s3 put query %r" % u.query)
            want(b == b"data", "s3 put body")
            want(self.headers.get("x-amz-meta-color") == "blue", "s3 metadata header")
            want(self.headers.get("Content-Type") == "text/plain", "s3 content type")
            want(self.headers.get("x-amz-content-sha256") == "3a6eb0790f39ac87c94f3856b2dd2c5d110e6811602261a9a923d3bb23adc8b7", "s3 payload hash")
            reply(self, 200, "", "text/plain", [("ETag", '"8d777f385d3dfec8815d20f7496026dc"')])
            return
        problems.append("unexpected PUT " + self.path)
        reply(self, 400, "", "text/plain")

    def do_POST(self):
        self.common()
        b = self.body()
        target = self.headers.get("X-Amz-Target", "")
        u = urllib.parse.urlsplit(self.path)
        if target == "DynamoDB_20120810.PutItem":
            want(self.headers.get("Content-Type") == "application/x-amz-json-1.0", "ddb content type")
            want(json.loads(b) == {"TableName": "t", "Item": {"pk": {"S": 'a"b'}, "n": {"N": "1.5"}, "b": {"B": "AQID"}, "l": {"L": [{"BOOL": True}, {"NULL": True}]}}, "ConditionExpression": "attribute_not_exists(pk)"}, "ddb put body %s" % b)
            reply(self, 200, "{}", "application/x-amz-json-1.0")
            return
        if target == "DynamoDB_20120810.GetItem":
            d = json.loads(b)
            if d["TableName"] == "missing":
                reply(self, 400, '{"__type":"com.amazonaws.dynamodb.v20120810#ResourceNotFoundException","message":"Requested resource not found"}', "application/x-amz-json-1.0")
                return
            want(d == {"TableName": "t", "Key": {"pk": {"S": "x"}}}, "ddb get body %s" % b)
            reply(self, 200, json.dumps({"Item": {"pk": {"S": "x"}, "b": {"B": "AAEC/w=="}, "m": {"M": {"inner": {"SS": ["a", "b", "c"]}}}, "z": {"NULL": True}}}), "application/x-amz-json-1.0")
            return
        if target == "AmazonSQS.SendMessage":
            want(json.loads(b) == {"QueueUrl": "https://sqs.us-east-1.amazonaws.com/000000000000/q", "MessageBody": "hi"}, "sqs body %s" % b)
            reply(self, 200, '{"MD5OfMessageBody":"49f68a5c8493ec2c0bf489821c21fc3b","MessageId":"m-1"}', "application/x-amz-json-1.0")
            return
        if u.path == "/" and self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
            f = urllib.parse.parse_qs(b.decode(), keep_blank_values=True)
            if f.get("RoleArn") == ["arn:aws:iam::000000000000:role/denied"]:
                reply(self, 403, """<ErrorResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><Error><Type>Sender</Type><Code>AccessDenied</Code><Message>not allowed</Message></Error><RequestId>sts-rid</RequestId></ErrorResponse>""", "text/xml")
                return
            want(f == {"Action": ["AssumeRole"], "Version": ["2011-06-15"], "RoleArn": ["arn:aws:iam::000000000000:role/r"], "RoleSessionName": ["s 1"], "DurationSeconds": ["900"], "TransitiveTagKeys.member.1": ["k1"], "TransitiveTagKeys.member.2": ["k2"]}, "sts form %s" % f)
            reply(self, 200, """<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult><Credentials><AccessKeyId>ASIAEXAMPLE</AccessKeyId><SecretAccessKey>s</SecretAccessKey><SessionToken>t</SessionToken><Expiration>2030-01-02T03:04:05Z</Expiration></Credentials><AssumedRoleUser><Arn>arn:aws:sts::000000000000:assumed-role/r/s 1</Arn><AssumedRoleId>AROA:s 1</AssumedRoleId></AssumedRoleUser></AssumeRoleResult><ResponseMetadata><RequestId>r</RequestId></ResponseMetadata></AssumeRoleResponse>""", "text/xml")
            return
        if u.path == "/2015-03-31/functions/fn-1/invocations":
            q = urllib.parse.parse_qs(u.query)
            want(q == {"Qualifier": ["live"]}, "lambda qualifier %r" % q)
            want(self.headers.get("X-Amz-Log-Type") == "Tail", "lambda log type")
            want(b == b'{"x":1}', "lambda payload %r" % b)
            reply(self, 200, '{"ok":true}', "application/json", [("X-Amz-Executed-Version", "7")])
            return
        if u.path == "/2015-03-31/functions/missing/invocations":
            reply(self, 404, '{"Type":"User","message":"Function not found: missing"}', "application/json", [("X-Amzn-ErrorType", "ResourceNotFoundException:http://internal.amazon.com/coral/com.amazonaws.lambda/")])
            return
        problems.append("unexpected POST %s %s" % (self.path, target))
        reply(self, 400, "", "text/plain")


EXPECTED = """dynamodb put ok
dynamodb get: 4 attributes, inner set 3, blob 4
dynamodb missing error: ResourceNotFoundException: Requested resource not found (HTTP 400, request rid-1)
sqs send: m-1
sts assume role: ASIAEXAMPLE until 2030-01-02T03:04:05Z
sts denied error: AccessDenied: not allowed (HTTP 403, request rid-1)
s3 put: etag "8d777f385d3dfec8815d20f7496026dc"
s3 list: 2 objects, second a b/c+d.txt (4 bytes, 2024-05-06T07:08:09.5Z), truncated false
s3 missing error: NoSuchKey: The specified key does not exist. (HTTP 404, request rid-1)
lambda invoke: 200 {"ok":true} version 7
lambda missing error: ResourceNotFoundException: Function not found: missing (HTTP 404, request rid-1)"""

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
env.update(AWS_ENDPOINT_URL="http://127.0.0.1:%d" % srv.server_address[1], AWS_ACCESS_KEY_ID="AKIDEXAMPLE",
           AWS_SECRET_ACCESS_KEY="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", AWS_REGION="us-east-1",
           AWS_EC2_METADATA_DISABLED="true", AWS_CONFIG_FILE="/nonexistent", AWS_SHARED_CREDENTIALS_FILE="/nonexistent")
p = subprocess.run(sys.argv[1:], env=env, capture_output=True, text=True, timeout=600)
srv.shutdown()
out = p.stdout.strip()
ok = True
if out != EXPECTED:
    ok = False
    print("output differs:")
    import difflib
    print("\n".join(difflib.unified_diff(EXPECTED.splitlines(), out.splitlines(), "want", "got", lineterm="")))
    if p.stderr.strip():
        print(p.stderr.strip()[:2000])
for x in problems:
    ok = False
    print("request problem:", x)
print("OK" if ok else "FAIL")
sys.exit(0 if ok else 1)
