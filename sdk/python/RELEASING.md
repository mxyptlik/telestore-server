# Publish a reviewed SDK release

The GitHub release contains the wheel, source distribution and SHA-256 checksum manifest. The publication workflow verifies the tagged SDK, runs its tests, checks the exact GitHub release assets and submits those assets to PyPI. It does not build different distributions during publication.

## One-time PyPI setup

The owner of the existing [telestore PyPI project](https://pypi.org/project/telestore/) can open its publishing settings and add a GitHub Actions Trusted Publisher with these values:

| Field | Value |
|---|---|
| Owner | `mxyptlik` |
| Repository | `telestore-python` |
| Workflow filename | `publish.yml` |
| Environment | `pypi` |

In the GitHub repository settings, configure the `pypi` environment for the `main` branch and enable a required release reviewer where available. See [PyPI's Trusted Publisher setup](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).

## Verify and publish

Open [SDK PyPI publication](https://github.com/mxyptlik/telestore-python/actions/workflows/publish.yml) in GitHub Actions and run it from `main`. Enter the release tag, for example `v0.2.1`, and leave publication disabled to verify the assets without uploading to PyPI. A change to the publication workflow also runs verification against the latest published GitHub release.

After verification and Trusted Publisher setup, run the same workflow with publication enabled. GitHub exchanges its workload identity for short-lived PyPI publishing credentials. The upload job uses the already checked distributions and publishes their provenance through the supported PyPA publishing action.

Confirm the published version and files on PyPI, then install that exact version in a clean environment and run an import smoke test.
