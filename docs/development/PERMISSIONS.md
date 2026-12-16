# Internal authorization maintenance

Permissions are server-enforced action IDs. `core/access.py` maps actions to protected methods internally; object ownership, CSRF, credential channel, feature and state checks still apply.

Only the authenticated current-user response returns the caller’s role and permission IDs. It includes no endpoint descriptors, other roles, internal service identities, Django model permission dump or tool definitions. Session/settings responses contain no permission catalogue. There is no permission screen or catalogue API.

Internal backup tokens authenticate automation on backup routes; they are not user roles and cannot identify as a user or enter owner monitoring. The owner backup UI requires an active superuser session. Existing staff recovery behavior is retained.

When adding a protected business endpoint, add its internal gate and test ownership and credential isolation. Do not add a corresponding permission UI. Owner controls perform real tasks; customer interfaces show personal storage actions.
