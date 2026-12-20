# Changelog

eider-aws's versions (semver). Before 1.0 the MAJOR.MINOR is the Eider toolchain's it goes
with (`eider` in eider.toml), the PATCH its own.

## Unreleased (0.10.0)

- `aws.xml`: an XML 1.0 reader into an element tree (names, attributes, text and CDATA,
  the predefined entities and character references, lines), lookups by local name (`child`,
  `children_named`, `path`), and a `Writer` that escapes text and attributes. DOCTYPEs are
  refused (#1).
- `aws.sigv4`: Signature Version 4 signing in the `Authorization` header form (`sign`) and the
  query form (`presign`), with S3's rules (`for_s3`), session tokens, and the canonical request
  and string to sign returned for debugging. Passes AWS's SigV4 test suite and the S3
  reference's examples (#2).
