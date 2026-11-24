# Installer acceptance scenarios

This replaces the obsolete pairing-token and SPIRE scenario inventory. Current
instructions are [Getting started](../install/install.md), [Platform setup](../install/platform-setup.md)
and [Native pairing](../operate/native-pairing.md). Test filenames containing `_v2` retain
historical names; the implemented protocol is 3.

| Scenario | Automated evidence | Live acceptance |
| --- | --- | --- |
| Fresh Windows Native and separate Linux installation | `tests/test_install_workflow_v2.py`, `tests/test_native_enrollment_v2.py` | Required on a clean service account and Linux host |
| Replayed enrollment and application replacement | Native `NativeTrustAuthorityTests` and `SinglePairingConfigurationTests` | Verify old access revoked and configuration retained |
| Renewal and interrupted maintenance | `tests/test_native_maintenance_v2.py` | Verify gateway credentials updated after interruption |
| Native, server and host restart | `tests/test_native_recovery.py` | Verify roots/chat hydration and authorized retrieval |
| Network outage and recovery | `tests/test_native_recovery.py` | Verify retry and no unauthorized access or data deletion |
| Release integrity and installation layout | `tests/test_release_bundle.py` | Verify matching Windows ZIP and Linux TAR |

Automated coverage is not a claim that these live scenarios passed. Record the
release, hosts, service account, steps and results in the acceptance evidence.
WSL and macOS installation remain deferred.
