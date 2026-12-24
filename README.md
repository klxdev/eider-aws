# eider-aws

An AWS SDK for [Eider](https://github.com/klxdev/eider-lang), for building services on AWS.
One package, `aws`: depend on it once and import the parts you use. Native Eider throughout;
SHA-256 and HMAC come from the toolchain's crypto package, HTTPS from
[eider-http](https://github.com/klxdev/eider-http), and what isn't AWS-specific (the
protocols' encodings, XML, the endpoint rules engine, the request and error types) from
[eider-smithy](https://github.com/klxdev/eider-smithy).

The plan and its issues are in [#13](https://github.com/klxdev/eider-aws/issues/13).

| Module | What |
|---|---|
| `aws.client` | configuration, the call pipeline (endpoints, signing, retries), errors |
| `aws.credentials` | the default credentials chain and the other providers |
| `aws.config` | the environment and the shared `config` and `credentials` files |
| `aws.partitions` | AWS's partitions, for the endpoint rules |
| `aws.s3_transfer` | multipart uploads and ranged downloads of large S3 objects |
| `aws.streaming` | event streams and bodies read as they arrive, and bodies sent as they are read |
| `aws.dynamodb_item` | your types as DynamoDB items and back |
| `aws.dynamodb_batch` | batch writes and reads of any size, unprocessed items sent again |
| `aws.dynamodb_transact` | why a transaction was canceled, item by item |
| `aws.dynamodbstreams_reader` | every change in a DynamoDB stream, across its shards |
| `aws.cross_region` | The presigned URL in snapshot copies from another region (`client.invoke` uses it) |
| `aws.sha256`, `aws.tree_hash` | SHA-256 of data in pieces, and Glacier's tree hash |
| `aws.sigv4` | Signature Version 4 signing, header and presigned forms |
| `aws.lambda_runtime` | the Lambda runtime API, for functions written in Eider |
| `aws.<service>` | a client for each of the 459 services AWS publishes a model for (20,937 operations), generated from those models. The name is the model's directory in [api-models-aws](https://github.com/aws/api-models-aws) without dashes (`aws.route53`, `aws.secretsmanager`, `aws.apigateway`); `lambda` is `aws.lambda_` and CloudWatch Logs is `aws.logs` |

Every module type-checks; most have not been called against AWS. Only the modules a program imports are compiled into it.

## Using it

eider.toml:

```toml
[deps.aws]
git = "https://github.com/klxdev/eider-aws.git"
version = "0.10.1"
uses = ["clock", "fs", "io", "net", "threads"]

[deps.crypto]
toolchain = true
uses = ["io"]
```

It needs Eider 0.10.3 or newer (`eider = ">=0.10.3, <0.11"`): the endpoint rules engine matches the
partitions' region patterns with `std.regex`, which the toolchain has from 0.10.2 on, and
0.10.3 is the first that reads a patch floor. With an older toolchain, `eider toolchain install 0.10`.
Use 0.10.6 or newer if you can: older ones take about two minutes to fetch this package.

### Calling a service

`client.load()` reads the configuration the AWS CLI reads: the environment, then the shared
files (`~/.aws/config`, `~/.aws/credentials`) for `AWS_PROFILE` or `default`. Each service has
`new(cfg)`, one function per operation, a `new_<shape>` constructor per input taking its
required members, and `zero_<Shape>()` for the rest left empty.

```eider
import aws.client
import aws.dynamodb

fn put_and_get(table: String) -> Result[Option[dynamodb.AttributeValue], client.Error] uses net, io, clock, threads, fs {
    let cfg = match client.load() {
        Ok(c) => c
        Err(m) => return Err(client.invalid(m))
    }
    let db = match dynamodb.new(cfg) {
        Ok(d) => d
        Err(m) => return Err(client.invalid(m))
    }
    let mut p = dynamodb.new_put_item_input(table.copy())
    p.item.insert(String.from("pk"), dynamodb.AttributeValue_S(String.from("user#1")))
    p.item.insert(String.from("visits"), dynamodb.AttributeValue_N(String.from("1")))
    dynamodb.put_item(db, p)?

    let mut g = dynamodb.new_get_item_input(table)
    g.key.insert(String.from("pk"), dynamodb.AttributeValue_S(String.from("user#1")))
    let out = dynamodb.get_item(db, g)?
    // item is None when there is no such key
    match out.item {
        Some(item) => Ok(item.get(String.from("visits")))
        None => Ok(None)
    }
}
```

- **Optional members** are `Option`s, lists and maps included: `None` is left out of a request,
  `Some` of an empty one is sent, and a response tells the two apart. Required members are plain
  values, and so are most members the model gives a `@default` (an absent one reads as the
  default, e.g. `status_code` of a Lambda invocation).
- **Unions** are enums named `<Union>_<Member>` (with `<Union>_Unknown(name)` for members added
  after the model).
- **Errors** are `client.Error` (eider-smithy's `smithy.client.Error`):
  `ServiceError(code, message, status, request_id, body)` for an error AWS sent, or
  `Transport`, `Auth`, `Endpoint`, `Decode`, `Invalid`, `Waiter`.
  `client.code(e)` gives the error code (`ResourceNotFoundException`, `NoSuchKey`), and
  `client.error_text(e)` a line for logs. To `match` on the variants themselves, add
  eider-smithy to your own package (`[deps.smithy]`, as above for `aws`, with its git URL
  `https://github.com/klxdev/eider-smithy.git`, `version = "0.10.1"` and `uses = ["clock", "io"]`)
  and `import smithy.client`.
- **Pagination**: `<op>_pages(c, input, max_pages)` follows the operation's tokens.
- **Waiters**: `wait_<name>(c, input, max_wait_secs)`, such as `dynamodb.wait_table_exists`
  and `s3.wait_bucket_exists`, poll with the model's delays and acceptors.
- **Idempotency tokens** (`ClientToken` and the like) are filled in when left empty.

### Configuration

```eider
import std.time
import aws.client

fn configured() -> Result[client.Config, String] uses io, fs {
    let cfg = client.load()?
    Ok(cfg.with_region("eu-west-1").with_max_attempts(5).with_timeout(time.seconds(10)))
}
```

| Setting | Environment | Profile |
|---|---|---|
| region | `AWS_REGION`, `AWS_DEFAULT_REGION` | `region` |
| profile | `AWS_PROFILE` | |
| attempts per call (3) | `AWS_MAX_ATTEMPTS` | `max_attempts` |
| endpoint, every service | `AWS_ENDPOINT_URL` | `endpoint_url` |
| endpoint, one service | `AWS_ENDPOINT_URL_<SERVICE>` | `services` section |
| FIPS, dual-stack | `AWS_USE_FIPS_ENDPOINT`, `AWS_USE_DUALSTACK_ENDPOINT` | `use_fips_endpoint`, `use_dualstack_endpoint` |
| CA bundle | `AWS_CA_BUNDLE` | `ca_bundle` |
| app id in the user agent | | `sdk_ua_app_id` |
| DynamoDB account-based endpoints (unset: off) | `AWS_ACCOUNT_ID_ENDPOINT_MODE` | `account_id_endpoint_mode` |

`with_endpoint(url)` points every service at one URL (an emulator, a VPC endpoint).

### Credentials

The default chain, in order, as the other AWS SDKs have it:

1. `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`;
2. the profile: static keys, `role_arn` with `source_profile` or `credential_source`
   (assume-role chains), `web_identity_token_file`, `sso_session` or the legacy SSO keys (from
   the token cache `aws sso login` writes), or `credential_process`;
3. `AWS_WEB_IDENTITY_TOKEN_FILE` with `AWS_ROLE_ARN` (EKS service accounts);
4. the container endpoint (`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` or `_FULL_URI`, with its
   token: ECS tasks, EKS Pod Identity);
5. the EC2 instance metadata service, IMDSv2 (`AWS_EC2_METADATA_DISABLED` turns it off).

Credentials are cached and refreshed five minutes before they expire. A call that comes back
`ExpiredToken` refreshes them once and tries again. `credentials.profile(env, name)` and
`cfg.with_credentials(creds)` choose others.

Calls for users without AWS credentials (Cognito's sign-up and sign-in, SSO, STS with SAML or web
identity) are sent without a signature and need none. CodeCatalyst and Account Access Runtime take a bearer token in
place of credentials: `cfg.with_bearer_token(token)`. Bedrock and Agent Registry take either; for Bedrock
an API key in `AWS_BEARER_TOKEN_BEDROCK` is used too.

### Retries

The standard mode: up to `max_attempts` attempts for throttling errors, transient errors,
HTTP 500, 502, 503 and 504, and connection failures, with exponential backoff and full jitter
capped at 20 seconds, and a retry quota so an outage doesn't multiply the load.

### S3

Keys are encoded as S3 wants (`dir/a file+ü.txt` works), virtual-hosted addresses are used
where the bucket name allows, and uploads carry a CRC32 checksum where the operation requires
one.

`CopyObject`, `UploadPartCopy` and `CompleteMultipartUpload` can fail after S3 has answered
`200`; the SDK returns those as the errors they are. A call sent to the wrong region for its
bucket is sent again to the region S3 names (`x-amz-bucket-region`).

`put_object` and `get_object` hold the object whole, up to `client.MAX_BODY` (256 MiB) for a
download. `put_object_from` and `open_get_object` stream it instead ("Streaming", below), and
`aws.s3_transfer` moves large objects in parts (one part at a time; the file forms hold one part
in memory):

```eider
import core.sys
import smithy.client
import aws.s3
import aws.s3_transfer

fn backup(c: s3.Client) -> Result[i64, client.Error] uses net, io, clock, threads, fs {
    s3_transfer.upload_file(c, String.from("my-bucket"), String.from("db.dump"), sys.lit("db.dump"), s3_transfer.PART_SIZE)?
    s3_transfer.download_file(c, String.from("my-bucket"), String.from("db.dump"), sys.lit("restored.dump"), s3_transfer.PART_SIZE)
}
```

This snippet names `client.Error` from `smithy.client`, so it needs the `[deps.smithy]` above.
`sigv4.presign` makes presigned URLs.

### Copies between regions

A snapshot copied or replicated from another region needs a presigned URL for the source region. The SDK makes it: for EC2's
`copy_snapshot` from `source_region`, and for RDS, Neptune and DocumentDB from the region in the source's ARN. A
URL set in the input (`presigned_url`, `pre_signed_url`) is used as it is. An encrypted secondary cluster of a global
database has no source ARN to read the region from, and still needs one from the caller.

### Running on Lambda

`aws.lambda_runtime` is the runtime API client, for the `provided.al2023` runtime:

```eider
import aws.lambda_runtime

fn serve() uses io, net, clock, threads {
    let rt = match lambda_runtime.from_env() {
        Ok(x) => x
        Err(m) => { print(m); return }
    }
    while true {
        let inv = match lambda_runtime.next(rt) {
            Ok(i) => i
            Err(m) => { print(m); return }
        }
        match lambda_runtime.respond(rt, inv, inv.event.copy()) {
            Ok(_) => {}
            Err(m) => { print(m); return }
        }
    }
}
```

`fail(rt, inv, type, message)` reports a failed invocation, `remaining_ms(inv)` the time left.
Build a static executable for the function's architecture (`eider build --target
x86_64-linux-musl` or `aarch64-linux-musl`), name it `bootstrap`, zip it, and create the
function with runtime `provided.al2023` and handler `bootstrap`. `examples/lambda-echo` is a
complete function.

### Signing directly

```eider
import core.sys
import std.time
import aws.sigv4

fn signed(at: time.Timestamp) -> sigv4.Request {
    let mut req = sigv4.request("GET", "/", "Action=GetCallerIdentity&Version=2011-06-15")
    req.headers.push(sigv4.Header(sys.lit("Host"), sys.lit("sts.us-east-1.amazonaws.com")))
    let p = sigv4.params(sys.lit("AKIDEXAMPLE"), sys.lit("secret"), List.new(), sys.lit("us-east-1"), sys.lit("sts"), at)
    sigv4.sign(req, p).request      // with X-Amz-Date and Authorization added
}
```

`sigv4.for_s3(p)` applies S3's rules, and `sigv4.presign(req, p)` makes a presigned URL's query.

eider-smithy has the XML reader and writer (`smithy.xml`) and the other encodings.

## Testing your service locally

[AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started.html)
runs the AWS APIs on your machine. Point the SDK at it through the environment, as with the
AWS CLI:

```sh
aws-emulator --telemetry off &
export AWS_CONFIG_FILE=~/.aws/emulator/9297/config
export AWS_SHARED_CREDENTIALS_FILE=~/.aws/emulator/9297/emulator_credentials
```

The emulator writes a config file with its `endpoint_url` and `ca_bundle`, and the keys it
accepts. `client.load()` reads them like any other profile; nothing in the code changes.

## SQS message checksums

SQS returns an MD5 with every message. `send_message`, `send_message_batch` and
`receive_message` compute their own and compare: the body, the attributes and, when sending,
the system attributes (`AWSTraceHeader`). A difference is an error (`Decode`, "MD5 mismatch
in ...") that names each message, or each batch entry by its id. This is on unless
`Config.with_message_checksums(false)`, as in AWS's Java and Go SDKs (the Go SDK compares
bodies only; botocore compares nothing). An answer without a checksum isn't an error.

The call is not repeated on a mismatch, since SQS has already accepted the message or handed
it out: sending again would put a second one in the queue, a batch's other entries are in the
queue too, and received messages come back once their visibility timeout is over. MD5 finds
accidental damage only; it is no protection against tampering.

### DynamoDB

`aws.dynamodb_item` turns a type with `std.serialization`'s derives into an item and back:

```eider
import std.serialization
import smithy.client
import aws.dynamodb
import aws.dynamodb_item

@[derive(Serialize, Deserialize)]
type User = { id: String, visits: i64, email: Option[String], tags: dynamodb_item.Set[String] }

fn save(c: dynamodb.Client, u: User) -> Result[dynamodb.PutItemOutput, client.Error] uses net, io, clock, threads, fs {
    let mut p = dynamodb.new_put_item_input(String.from("users"))
    p.item = dynamodb_item.to_item(u)?
    dynamodb.put_item(c, p)
}

fn user_of(item: dynamodb_item.Item) -> Result[User, client.Error] { dynamodb_item.from_item(item) }
```

An absent option is left out of the item, a `Set` is a DynamoDB set, and an attribute that doesn't fit is an error
that names it (`visits: expected an integer, found a string`).

`dynamodb_batch.write` and `get` take any number of items, send as many calls as it takes, and
send again what DynamoDB leaves unprocessed; if that can't be finished, the error holds what is
left. `dynamodb_transact.failed(e)` gives the items that stopped a transaction, each with its
reason. `dynamodbstreams_reader` reads a stream's changes across its shards, in order for each item, and
resumes from saved positions.

## Streaming

Bodies can be read and sent a piece at a time, so their size doesn't matter:

```
let body = streaming.from_file(sys.lit("db.dump"))?        // or from_bytes, once, source
s3.put_object_from(c, s3.new_put_object_request(bucket, key), body)?

let mut got = s3.open_get_object(c, s3.new_get_object_request(bucket, key))?
// got.head: the output's other members
while true {
    let piece = got.body.read(65536)?                      // a std.stream.Reader
    if piece.len() == 0 { break }
}
```

- `<operation>_from` exists for every operation of the REST protocols that takes a streamed blob. The size has to be
  known. A retry reads the body again from its start; one that can be read only once (`streaming.once`) isn't tried
  again. S3 gets the body signed in chunks, with its CRC-32 after them.
- Glacier's uploads, CloudSearch's documents and Lambda's `invoke_async` want the whole body's hash in the signature: the body is
  read twice, first for the hash, and can't be a `once`. For CodeArtifact the input has the hash (`asset_sha256`).
- `open_<operation>` exists for every operation of the REST protocols whose response is a streamed blob or an
  event stream (S3 Select, Lambda response streaming, Bedrock's `converse_stream`): it returns
  when the response's head is there. Read to the end, or `close`.
- The client's timeout then holds for each piece, not for the call as a whole.

### Event streams

The `...Stream` of an event stream gives its events with `next`, one at a time as they arrive.
CloudWatch Logs' `logs.start_live_tail` and `logs.get_log_object`, and Kinesis's
`subscribe_to_shard`, have only this form:

```
let mut input = logs.new_start_live_tail_request()
input.log_group_identifiers = List[arn]        // ARNs, without the trailing `:*`
let mut tail = logs.start_live_tail(c, input)?
while true {
    match tail.next()? {
        Some(logs.StartLiveTailResponseStream_sessionUpdate(u)) => { /* u.session_results */ }
        Some(_) => {}
        None => break                          // ended, or cancelled
    }
}
tail.close()
```

`next` waits up to the client's timeout for each read (CloudWatch sends an update every
second, with or without events); `next_by(deadline)` gives up sooner with an error that
`streaming.timed_out` recognises and leaves the stream open. To stop: `close` in the reading
task, or `tail.canceller().cancel()` from any other. An exception message, a damaged message
or a connection that drops inside one is an error. One message at a time is held (at most
16 MiB). A live tail is billed by the minute while it is open. In tests,
`Config.with_opener` gives the response in pieces in place of the network.

### Both ways at once

An operation with an event stream each way (Transcribe streaming, Polly's `start_speech_synthesis_stream`,
Bedrock's `invoke_model_with_bidirectional_stream`, Lex, Q Business, SageMaker) returns its `...Stream` as soon
as the request is on its way. `send` and `finish` send; `next` reads. Send from another task than the one
that reads: a service may stop taking events while its own aren't read.

```
let mut s = transcribe.start_stream_transcription(c, input)?
let tx = s.sender                              // sends on the same stream
let feeding = spawn(|| -> bool {
    for piece in audio {
        let e = transcribe.AudioStream_AudioEvent(transcribe.AudioEvent(Some(piece)))
        if tx.send(e).is_err() { return false }        // `next` has the service's reason
    }
    tx.finish().is_ok()
})
while true {
    match s.next()? {
        Some(transcribe.TranscriptResultStream_TranscriptEvent(t)) => { /* t.transcript */ }
        Some(_) => {}
        None => break
    }
}
```

- `output` has the output's other members, once the response's head is there. Some services send it only
  after the first event.
- A refused request is an error of `next` or `output`, not of the call that opened the stream. Nothing is sent
  again, except when no connection could be made.
- Each stream has an HTTP/2 connection of its own, which ends with it: at `close`, or when the last copy
  of the `...Stream` is dropped (a `sender` alone doesn't keep it).
- `Config.with_sender` and `with_opener` can't stand in for these: give `with_endpoint` an `http://` server
  that speaks HTTP/2 (`tests/two_way_test.ei` has one).

## What isn't there yet

- `iotdataplane`: its endpoint takes TLS 1.2 only, eider-http speaks TLS 1.3 (#16).
- Parallel parts in `aws.s3_transfer`.
- SigV4a (multi-region access points) and S3 Express directory buckets' session signing.

## How it's tested

- `aws.sigv4` passes every case of AWS's SigV4 test suite (aws-c-auth's
  `tests/aws-signing-test-suite/v4`, header and query forms: `tests/sigv4_suite_test.ei`) and
  reproduces the S3 reference's example signatures (`tests/sigv4_test.ei`).
- `aws.credentials` passes the profile-chain, ECS and IMDS cases the Rust SDK's tests use
  (`tests/credentials_suite_test.ei`, from smithy-rs at a pinned commit).
- The endpoint rules pass every service's own endpoint tests from its model, 1763 of them
  (`tests/endpoints_*_test.ei`); eider-smithy tests the engine itself.
- Every client request and response case of Smithy's AWS protocol tests runs against generated
  clients (`tests/protocol_*_test.ei`); `tests/s3_features_test.ei` and
  `tests/event_streams_test.ei` cover what those don't.
- `checks/protocols.ei` calls DynamoDB, SQS, STS, S3 and Lambda (one per wire protocol)
  against a local stand-in that checks each request and answers it, errors included.
- `examples/lambda-echo` runs against a stand-in of the Lambda runtime API.
- `live/` calls real AWS (or the emulator): every service, round trips with S3, DynamoDB, SQS,
  SNS, Secrets Manager, SSM, CloudWatch Logs and EventBridge, and the waiters. It creates only
  resources named `eider-aws-test-*` and deletes them. Not part of `scripts/test.sh`.

## Developing

```sh
sh scripts/build.sh     # fetch the dependencies, check every module
sh scripts/test.sh      # build, then run tests/*.ei against their .out files, and the checks
EIDER_TOOLCHAIN=../eider-lang sh scripts/test.sh   # the same, against an eider-lang checkout
sh scripts/generate.sh  # regenerate the services and protocol tests (eider-smithy's smithy-gen)
```

## Licence

Copyright 2026 klxdev. Licensed under the [Apache License, Version 2.0](LICENSE).
Material from other projects, such as test data and code generated from their definitions,
stays under its own licence.
