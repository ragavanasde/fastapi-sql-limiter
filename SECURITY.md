# Security policy

## Supported versions

Security fixes are provided for the latest released minor version.

| Version | Supported |
| --- | --- |
| 0.3.x | Yes |
| Earlier versions | No |

## Reporting a vulnerability

Please use GitHub's
[private vulnerability reporting](https://github.com/ragavanasde/fastapi-sql-limiter/security/advisories/new)
instead of opening a public issue. Include the affected version, reproduction
steps, impact, and any suggested mitigation. Private vulnerability reporting
must be enabled in the repository's security settings before the first public
release.

Do not include live credentials or personal data in a report.

## Operational guidance

- Give the application database role only the permissions it needs.
- Keep the database URL in a secret manager or environment variable.
- The default key is the direct network peer. Behind a proxy, use a custom key
  function only after validating the proxy and its forwarding headers.
- Custom identities are SHA-256 hashed before storage, but applications should
  still avoid using raw secrets as identities. Hashing guessable values is
  pseudonymization, not anonymization.
- Database failures fail closed as sanitized HTTP 503 responses; they never
  silently disable rate limiting or masquerade as quota violations.
- Install schema DDL with an administrator and run the service with
  `create_schema=False` and least-privilege DML grants.
- Bound the total connection pool budget across all workers and replicas.
