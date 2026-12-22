# sharing/Links.tla - public share links

Models `files/views.py` (`update_file_sharing`, `has_signed_share_access`) and the
sharing side of trash and restore in `core/recovery.py`. Rule: INV-SHR-001.
`tests/evaluation/test_sharing_machine.py` drives the real endpoints with the same
action names.

| Config | Purpose | Expect | Result (2026-12-22, 1 worker) |
|---|---|---|---|
| `Links.cfg` | the intended design | pass | 186,048 states / 73,260 distinct, depth 14, 10 s |
| `LinksS1.cfg` | finding S-1: changing or ending a share does not raise `share_version` | violation `RevokedLinkServesNothing` | trace of 4 states |
| `LinksStaleWrite.cfg` | a wrong S-1 fix that raises the version it read earlier | violation `RevokedLinkServesNothing` | trace of 7 states |
| `LinksStaleRecovery.cfg` | finding S-2: trash and restore did exactly that | violation `RevokedLinkServesNothing` | trace of 6 states |

Properties: `RevokedLinkServesNothing`, `ExpiredLinkServesNothing`,
`NotSharedServesNothing`, `CurrentLinkWorks` (guards against "safe because nothing
works"), `TypeOK`.

`Links.cfg` describes the code since the S-1 fix (`update_file_sharing` in
`files/views.py`); `LinksS1.cfg` is the code before it. A share request must,
in one database step, check that the file is not trashed, compare the old and new
settings, and raise `share_version` with `F('share_version') + 1` (or under a row lock).

**S-2 (fixed in `core/recovery.py`).** Trash and restore wrote "the version I read plus
one". A share changed twice while they ran had already raised it by two, so the version
moved backwards and a revoked link could match a later share. It could not happen before
S-1 is fixed, because share changes did not raise the version at all.

By design, a share **without** an expiry has no token: its link is the plain file URL.
Un-sharing closes it, and sharing the file without an expiry again opens the same URL.
