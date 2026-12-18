# TeleStore documentation

Start with the [project overview](../README.md), then choose the guide for your task.

## Use or deploy TeleStore

| Task | Guide |
|---|---|
| Run the backend and web application | [Self-hosting](guides/SELF_HOSTING.md) |
| Prepare the Railway deployment | [Railway](guides/RAILWAY.md) |
| Integrate storage into a Python application | [Python SDK](../sdk/python/README.md) |
| Configure uploads, workers and staging | [Upload configuration](guides/UPLOAD_CONFIGURATION_GUIDE.md) |
| Configure file replicas and database recovery | [Backup and recovery](guides/BACKUP_RECOVERY.md) |
| Set up password-reset email | [Password recovery](guides/PASSWORD_RECOVERY.md) |
| Understand deployment feature switches | [Feature flags](guides/FEATURE_FLAGS.md) |
| Understand alerts and their limits | [Incident criteria](guides/INCIDENTS.md) |

## Contribute

- [Contribution workflow](../CONTRIBUTING.md)
- [Repository layout, tests and maintenance commands](development/REPOSITORY_LAYOUT.md)
- [Frontend development](../frontend/README.md)
- [Backend architecture](architecture/SYSTEM_DESIGN.md)
- [Download streaming](architecture/LARGE_DOWNLOAD_STREAMING_ARCHITECTURE.md)
- [Upload scheduling decisions](architecture/SCHEDULING_AND_UPLOAD_DECISIONS.md)
- [Owner monitoring implementation](../operations/README.md)
- [Internal authorization maintenance](development/PERMISSIONS.md)
- [Agent instructions](../AGENTS.md)

## Status and design records

[Current implementation status](planning/revamp/BUILD-STATUS.md) and [remaining work](planning/revamp/TODO.md) distinguish implemented features from proposals. [Planning records](planning/revamp/README.md) provide design context. Older [architecture snapshots](archive/documentation.md) and [repair reports](archive/REPAIR_RESULTS.md) are historical; current source, migrations and tests settle behavior.

Documentation and project code use the [MIT licence](../LICENSE), except separately licensed third-party materials such as the bundled fonts.
