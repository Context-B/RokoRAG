# Installation documentation tracker

Current entry points are [Getting started](../GettingStarted.md),
[Windows prerequisites](WINDOWS_INSTALL_PREREQUISITES.md),
[Platform setup](PLATFORM_SETUP.md), [Native pairing](NATIVE_PAIRING.md), and
[release bundles](RELEASE_BUNDLES.md).

The previous DOC-INSTALL inventory referenced removed token/SPIRE workflows and
tests. It is superseded by [installer scenarios](INSTALLER_SCENARIOS.md).

Only protocol 3 with Windows Native and a separate Linux Docker host is supported.
Use `create-pairing-code.ps1` and Linux setup's code prompt. Do not use
`--pairing-token`, `--register`, or one-machine installation as acceptance evidence.
Current package versions come from `win-native/Directory.Packages.props`.
