# Security policy

## Supported versions

Security fixes are released for the latest release only. Upgrade to the newest
version (or the `1` image tag for the current major line) to receive them.

## Reporting a vulnerability

**Do not open a public issue for security problems.**

Report them privately through GitHub:
[Report a vulnerability](https://github.com/giuseppe99barchetta/Google-Photos-Uploader/security/advisories/new)
(Security tab → "Report a vulnerability").

Please include:

- the affected version or image tag;
- what an attacker could do and how to reproduce it;
- any suggested fix, if you have one.

Never send real `AUTH_DATA`, tokens or personal photos; describe them or use
fake values.

You should receive a first reply within a week. Once a fix is released, the
advisory is published and you are credited unless you prefer otherwise.

## Scope

Relevant reports include, for example: exposure of `AUTH_DATA` or tokens in
logs, files or the image; deletion of local files that were not confirmed as
uploaded; access to files outside the watched folders; and problems in the
container image or its dependencies.

Issues in Google Photos itself or in the unofficial API it exposes are outside
this project's control.
