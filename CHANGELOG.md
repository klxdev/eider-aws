# Changelog

eider-aws's versions (semver). Before 1.0 the MAJOR.MINOR is the Eider toolchain's it goes
with (`eider` in eider.toml), the PATCH its own.

## 0.10.2

Works with Eider 0.10.3 and newer; 0.10.6 is recommended (it fetches this package much faster).

- **Fixed: API Gateway's (`apigateway`) lists and other nested results came back empty**, without an error: the
  requests didn't ask for the JSON the model describes.
- **Fixed: `s3control` didn't work**: the account was in the host name twice, for its 92 operations with
  an account.
- **Fixed: `glacier` didn't work**: its API version header was missing. An empty `account_id` is now `-`, the
  caller's own, and uploads send the tree hash (`aws.tree_hash`, also for `complete_multipart_upload`).
- Calls for users without AWS credentials (49: Cognito sign-up and sign-in, SSO, SSO OIDC, `sign-in` and STS with SAML or web
  identity) are sent without a signature and need no credentials.
- Bearer tokens: `with_bearer_token`, for CodeCatalyst and Account Access Runtime, which take nothing else, and for
  Bedrock and Agent Registry. Bedrock also takes an API key from `AWS_BEARER_TOKEN_BEDROCK`. **Breaking** for code that builds
  a `client.Config` record itself: it has a new field.
- `route53` takes the IDs it returns (`/hostedzone/Z...`).
- Copies from another region make their own presigned URL (`aws.cross_region`), as AWS's SDKs do: EC2 `copy_snapshot`, and
  the snapshot copies, replicas and backup replication of RDS, Neptune and DocumentDB, when the source is an ARN in another region.
- `<operation>_from` for the five operations left out: Glacier `upload_archive` and `upload_multipart_part`, CodeArtifact
  `publish_package_version`, CloudSearch `upload_documents` and Lambda `invoke_async`. Where the signature needs the body's hash, the
  body is read once for it before it is sent. `aws.sha256` hashes data in pieces, and so does `aws.tree_hash` now.
- **Fixed: CodeArtifact's `publish_package_version` didn't work**: its signature left out the hash header.
- Machine Learning's `predict` goes to the endpoint in its input.
- Live checks of 82 more services, one read-only call each (`scripts/live-lists.py . <dir> reads`), and
  `live/service_rules.ei`.
- Operations with an event stream each way, the ten that were left out: Transcribe streaming (four), Polly
  `start_speech_synthesis_stream`, Bedrock `invoke_model_with_bidirectional_stream`, SageMaker, Lex, Q Business and
  Connect Health. They return a `...Stream` that sends signed events while it reads the service's, over
  an HTTP/2 connection of its own (`aws.streaming`'s `Duplex`, `client.duplex`, `sigv4.events`).
- Event streams over rpcv2Cbor: Assurance `chat` and Context `agentic_retrieve_stream`. Every operation
  of the 459 services is now generated.
- `Events.initial_response`: the output members an RPC protocol sends before the events (`output` of
  Assurance's `ChatStream`).
- Needs eider-smithy 0.10.2.

## 0.10.1

Works with Eider 0.10.3 and newer. Eider 0.10.6 is recommended: it fetches this package in about
18 seconds the first time and 4 after that, and older versions take about two minutes, every time.

- **Breaking** for code that builds a `client.Config` record itself rather than with
  `client.load()` or the `with_` functions: the record has new fields.
- `aws.dynamodbstreams`: DynamoDB Streams (ListStreams, DescribeStream, GetShardIterator,
  GetRecords). Its `AttributeValue` is its own type, not `aws.dynamodb`'s.
- Live checks of DynamoDB and SQS values against real AWS (`live/dynamodb_full.ei`,
  `live/sqs_full.ei`).
- A client for every service in api-models-aws: 459, up from 12, with 20,937 of their
  20,949 operations. Left out are those with an input event stream (Transcribe streaming,
  Bedrock's bidirectional stream) and event streams over rpcv2Cbor. Most services have had one
  read-only call against AWS or none (#15). `iotdataplane` can't connect: its endpoint takes
  TLS 1.2 only (#16).
- CloudWatch Logs `start_live_tail`: events are delivered as they arrive, with `next`,
  `next_by`, `close` and a `canceller` for other tasks (`aws.streaming`); `get_log_object`
  works the same way. `client.open` and `Config.with_opener` are new.
- `open_<operation>` for the 46 REST operations with a streamed response, next to the ones that
  return it whole: the events of S3 `open_select_object_content`, Lambda
  `open_invoke_with_response_stream`, Bedrock's `open_converse_stream` and others one at a time as
  they arrive, and blobs (S3 `open_get_object`) as an `aws.streaming.Body`, a `stream.Reader`
  with no size limit. `head` holds the response's other members (eider-lang#286, #14).
- `<operation>_from`: request bodies read while they are sent (`aws.streaming`'s `from_file`,
  `from_bytes`, `once`, `source`), never held whole: S3 `put_object_from`, `upload_part_from`,
  `put_object_annotation_from` and `write_get_object_response_from`, and the five operations of
  other services whose payload need not be signed. S3 bodies are signed in chunks (`aws-chunked`,
  `sigv4.Chunks`) with their CRC-32 after them (eider-lang#286).
- `aws.dynamodb_item`: types with `std.serialization`'s derives as DynamoDB items and back, sets
  included, and items from DynamoDB's JSON (a Lambda stream event).
- `aws.dynamodb_batch`: BatchWriteItem and BatchGetItem for any number of items, sending again what
  DynamoDB leaves unprocessed.
- `aws.dynamodb_transact`: the reasons of a `TransactionCanceledException` as values.
- `aws.dynamodbstreams_reader`: a stream's changes from all its shards, parents before children,
  with positions to resume from.
- Timestream (`timestreamwrite`, `timestreamquery`): operations go to the endpoint the service's
  `DescribeEndpoints` gives, kept for as long as it says. They failed before.
- `Config.with_region` and `with_endpoint` take a `String` too, not only a literal.
- S3: a request with a checksum of the caller's (`checksum_sha256` and the others) no longer gets a
  CRC-32 besides, which S3 refuses.
- SQS: `send_message`, `send_message_batch` and `receive_message` check the MD5 checksums SQS
  returns (body, attributes, system attributes); a mismatch is an error.
  `Config.with_message_checksums(false)` turns it off.
- Needs eider-smithy 0.10.1 and eider-http 0.10.2, which fixes a hang in the HTTP/2 client.

## 0.10.0

Needs Eider 0.10.3 or newer (the endpoint rules use `std.regex`).

- `aws.s3_transfer`: multipart uploads and ranged downloads, from memory or a file (#14).
- S3: an error inside a `200` (copies, `CompleteMultipartUpload`) is an error, and a call to the
  wrong region is repeated in the bucket's region (#14).
- DynamoDB's `operationContextParams` are filled in; account-based endpoints are used when
  `AWS_ACCOUNT_ID_ENDPOINT_MODE` asks for them (#14).
- `aws.ec2` (869 operations; it adds about 25 s to the build of a program that imports it).
- S3 SelectObjectContent and Lambda InvokeWithResponseStream, their events read once the
  response has ended (`smithy.eventstream`).
- Protocol tests for ec2Query and rpcv2Cbor.
- Generated types: optional lists and maps are `Option`s (an empty one can be sent, and is told
  apart from an absent one), members with a `@default` are filled in, and `@sparse` collections
  of the JSON protocols hold `Option`s. Smithy's protocol test cases for these, left out before,
  now pass.
- Built on [eider-smithy](https://github.com/klxdev/eider-smithy): `aws.xml`, `aws.codec` and
  `aws.endpoints` moved there (`smithy.xml`, `smithy.codec`, `smithy.rules`), and
  `client.Error`, `client.Request` and `client.Response` are its `smithy.client` types (the
  `Credentials` error is now `Auth`). `client.invalid(msg)` makes an `Invalid` error.
- `aws.partitions`: AWS's partitions for the endpoint rules; the services' endpoint tests pass
  (#4, #8).
- `aws.sigv4`: Signature Version 4 signing in the `Authorization` header form (`sign`) and the
  query form (`presign`), with S3's rules (`for_s3`), session tokens, and the canonical request
  and string to sign returned for debugging. Passes AWS's SigV4 test suite and the S3
  reference's examples (#2).
- `aws.config`: the environment and the shared `config` and `credentials` files (profiles,
  `sso-session` and `services` sections), region, attempts, FIPS and dual-stack, per-service
  endpoint URLs (#4).
- `aws.credentials`: the default chain (environment, profile with assume-role chains, web
  identity, SSO, `credential_process`, the container endpoint, IMDSv2), cached and refreshed
  before expiry. Passes smithy-rs's profile, ECS and IMDS test cases (#3).
- `aws.client`: the call pipeline: endpoint resolution, signing, the user agent, standard
  retries with backoff and a retry quota, a credentials refresh on `ExpiredToken`, and
  `client.Error` with the error code parsed for each protocol (#5, #6).
- Service clients generated by eider-smithy's `smithy-gen` from AWS's Smithy models
  (`scripts/generate.sh`): STS, DynamoDB,
  S3, SQS, SNS, KMS, Secrets Manager, SSM, CloudWatch Logs, EventBridge and Lambda, with
  pagination, waiters and idempotency tokens. EC2 too (#7, #9-#11).
- `aws.lambda_runtime`: the Lambda runtime API for functions on `provided.al2023`, and
  `examples/lambda-echo` (#12).
