using RokoRAG.Deploy;

if (args.Length is not (3 or 5) || args[0] is not ("apply" or "plan" or "configure" or "reconcile-claude-signin") || args[1] != "--config" ||
    (args.Length == 5 && (args[0] == "reconcile-claude-signin" || args[3] != (args[0] == "configure" ? "--from" : "--release"))))
{
    Console.Error.WriteLine("Usage: rokorag-deploy configure --config NEW-PROFILE [--from SETUP-JSON]\n       rokorag-deploy apply|plan --config PROFILE [--release EXTRACTED-RELEASE]\n       rokorag-deploy reconcile-claude-signin --config PROFILE");
    return 2;
}
try
{
    var path = Path.GetFullPath(args[2]);

    var installed = PackageLayout.InstalledSource;
    string release = Path.GetFullPath(args.Length == 5 ? args[4] : installed ?? Path.GetDirectoryName(path)!);
    DirectoryInfo? source = new(installed ?? Environment.CurrentDirectory);
    while (source != null && !File.Exists(Path.Combine(source.FullName, "scripts", "deployment", "windows_plan.py")))
    {
        if (File.Exists(Path.Combine(source.FullName, "server", "scripts", "deployment", "windows_plan.py")))
        {
            source = new DirectoryInfo(Path.Combine(source.FullName, "server"));
            break;
        }
        source = source.Parent;
    }
    if (source == null) throw new DirectoryNotFoundException("Run from the RokoRAG checkout or server directory.");
    if (args[0] == "configure")
    {
        DeploymentProfile.Configure(path, args.Length == 5 ? args[4] : Path.Combine(source.FullName, "deployment", "swarm", "development.json"), source.FullName);
        return 0;
    }
    var installation = new Installation(DeploymentProfile.Read(path), path, release, source.FullName);
    if (args[0] == "reconcile-claude-signin")
    {
        bool ready = installation.ReconcileClaudeSignIn();
        Console.WriteLine(ready ? "Claude Personal sign-in is provisioned for the saved Cloudflare address."
            : "Claude Personal sign-in is waiting for Native to acknowledge the saved Cloudflare address and for identity setup to be complete.");
        return ready ? 0 : 1;
    }
    installation.Execute(args[0] == "apply");
    return 0;
}
catch (Exception error)
{
    Console.Error.WriteLine(error.Message);
    return 1;
}
