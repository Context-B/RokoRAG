# Run the Windows deployment from a checkout

The development executor runs the RokoRAG application in a named WSL Containers session. Native remains a separately installed Windows service. Both can run on the same workstation. The current profile uses CPU Docling, local FastEmbed, a generated HTTPS certificate and protocol 3 Native pairing.

Apply imports the selected bundled images and fetches the other pinned images from their registries. The default Docling pipeline also downloads its verified OCR weights on first use.

Use a Windows x64 workstation with the .NET 10 SDK, WSL Containers 3.0.5 and an extracted RokoRAG Linux AMD64 application release. Start in the checkout root. The executor calls the existing Python release renderer and enrollment code from the server environment.

```powershell
uv sync --project server --locked --extra model-gateway
dotnet build server/deployment/windows
$project = 'server/deployment/windows'
$release = 'D:\releases\rokorag'
dotnet run --project $project -- configure --config deployment.json
dotnet run --project $project -- plan --config deployment.json --release $release
```

To use settings saved by setup.sh, add `--from path\to\settings.json` to `configure`. The guide writes a new version 2 file. It asks for the installation name, Console hostname and HTTPS port, storage directory and session memory, and selects the supported CPU features. If Windows reserves port 443, set `ingress.port` to a free port such as 9443 and include that port when opening Console. Review the saved settings and the plan before applying. The release provides the stack, image catalog and service configuration. Version 1 profiles continue to use the existing Swarm setup.

Run the following from an interactive terminal when a Native controller pairing is available for this installation. The first apply prompts for the pairing code and initial administrator. Native supports one active controller. Use an available instance or a deliberately scheduled cutover when another application owns the existing pairing.

```powershell
dotnet run --project $project -- apply --config deployment.json --release $release
```

For Claude through Cloudflare, enable the option in `configure` or set `MCP_ENABLED` and `MCP_CLAUDE_ENABLED` to `"true"`, `MCP_OPENAI_ENABLED` to `"false"`, and `MCP_IDENTITY_MODE` to `"native_single_user"` in the existing profile. Apply a release containing the Claude MCP and tunnel manager images, then complete the Cloudflare and Claude authorization steps in Console.

Once Native acknowledges the saved Cloudflare address, the running Windows deployer provisions the Personal sign-in client. To reconcile it immediately on an active installation, run this in another PowerShell window as the same Windows user.

```powershell
dotnet run --project server/deployment/windows -- reconcile-claude-signin --config deployment.json
```

Then return to **Chat clients**, resume the connection, and check sign-in before retrying Claude authorization.

Keep the foreground process open while using the application. Press Ctrl+C to close the session. To resume, apply the same profile and release as the same Windows user. The selected storage directory holds the virtual disk. The installation identity, certificate material, private service files and migration record live under `%LOCALAPPDATA%\RokoRAG\deployments\<installation>`. Preserve both locations. For a generated certificate, the public CA is `ingress\certificates\<revision>\ca.pem` beneath that state directory. Trust that CA on clients that need browser access and arrange for the configured hostname to resolve to the workstation.

Use `wslc --session <installation> container list --all` to inspect the active session. A failed migration stops startup before application workers run. Inspect its logs with `wslc --session <installation> logs <installation>-one-time-db-migrate`, correct the cause and rerun apply.

This first pass supports foreground development installations. Unattended startup, release upgrades, backup/export management and certificate lifecycle management are outside its current coverage. End-to-end qualification requires indexing a document and verifying both authorized retrieval and denied access through a paired Native instance.
