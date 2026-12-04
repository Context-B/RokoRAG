using System.Text.Json.Nodes;
using System.Windows.Controls;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Use the real editor and profile journal with a private profile. Inject a
// failed restart to exercise rollback without stopping the installed service.
internal static class SettingsAcceptance
{
    internal static void Run(string directory)
    {
        var document = new JsonObject
        {
            ["runtime"] = "wsl-containers", ["version"] = 2, ["stack"] = "test",
            ["observability"] = false, ["native_agent"] = true, ["insecure_local_development"] = false,
            ["settings"] = new JsonObject(),
            ["wsl_containers"] = new JsonObject { ["memory_mb"] = DeploymentProfile.MinimumMonitoringMemory, ["cpu_count"] = 2, ["storage_path"] = directory },
            ["ingress"] = new JsonObject { ["hostname"] = "console.test", ["mode"] = "generated",
                ["revision"] = Guid.NewGuid().ToString("N"), ["version"] = 1 }
        };
        var upgrade = DeploymentProfile.Parse(document.ToJsonString()).Document;
        upgrade["settings"]!["DOCLING_AUDIO_ENABLED"] = "false";
        DeploymentProfile.EnableUpdateServices(upgrade);
        foreach (string device in new[] { "", "GPU-" + Guid.NewGuid() })
        {
            upgrade["settings"]!["DOCLING_GPU_UUID"] = device;
            var parsed = DeploymentProfile.Parse(upgrade.ToJsonString());
            if ((string?)parsed.Document["settings"]!["DOCLING_AUDIO_ENABLED"] != "true" ||
                parsed.GpuFor("docling-audio") != device)
                throw new Exception("Upgrade did not provision audio on the selected Docling device.");
        }
        string original = document.ToJsonString();
        Exception? uiFailure = null;
        var thread = new Thread(() =>
        {
            try
            {
                var window = new SetupWindow(false);
                window.ShowSettingsEditor(new SetupRelease("test", "1.0", "test"), original);
                var controls = ((StackPanel)window.Fields.Children[0]).Children;
                var inputs = controls.OfType<TextBox>().ToArray();
                var choices = controls.OfType<ComboBox>().ToArray();
                if (window.Heading.Text != "Change RokoRAG settings" || inputs[0].Text != DeploymentProfile.MinimumMonitoringMemory.ToString() ||
                    inputs[1].Text != "2" || window.Next.IsEnabled || !window.Description.Text.Contains(directory))
                    throw new Exception("The editor did not open with the saved resources.");
                inputs[0].Text = "";
                if (window.Next.IsEnabled) throw new Exception("Invalid memory enabled Save.");
                inputs[0].Text = DeploymentProfile.MinimumMonitoringMemory.ToString();
                inputs[1].Text = "";
                if (!window.Next.IsEnabled) throw new Exception("Selecting WSL default did not enable Save.");
                inputs[1].Text = "2";
                if (window.Next.IsEnabled) throw new Exception("Reverting the edit kept Save enabled.");
                choices[0].SelectedItem = 8;
                if (!window.Next.IsEnabled) throw new Exception("A pipeline edit did not enable Save.");
                choices[0].SelectedItem = 4;
                if (window.Next.IsEnabled) throw new Exception("Reverting pipeline count kept Save enabled.");
                inputs[1].Text = "";
                window.Close();
            }
            catch (Exception error) { uiFailure = error; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        if (uiFailure != null) throw new Exception("Settings editor failed.", uiFailure);

        string path = Path.Combine(directory, "profile.json"), journal = Path.Combine(directory, "rollback.json");
        File.WriteAllText(path, original);
        int starts = 0;
        bool fail = false;
        var change = new AdvancedConfiguration.SettingsChange(path, journal, () => { }, _ =>
        {
            starts++;
            if (fail) { fail = false; throw new InvalidOperationException("Fixture failed readiness."); }
        });
        var saved = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(path));
        (saved with { Cpus = null }).Apply(document);
        change.Prepare(original);
        change.Apply(document, null);
        if (DeploymentProfile.Read(path).Cpus != null || File.Exists(journal) || starts != 1)
            throw new Exception("Saved settings did not survive reopening.");
        try { change.Prepare(original); throw new Exception("Stale settings were accepted."); }
        catch (InvalidOperationException error) when (error.Message.Contains("Reload settings")) { }
        if (File.Exists(journal) || starts != 1) throw new Exception("Stale review began a transaction.");
        string before = File.ReadAllText(path);
        change.Prepare(before);
        fail = true;
        try { change.Apply(JsonNode.Parse(original)!.AsObject(), null); throw new Exception("Failed readiness passed."); }
        catch (InvalidOperationException error) when (error.Message.Contains("previous settings were restored")) { }
        if (File.ReadAllText(path) != before || File.Exists(journal) || starts != 3)
            throw new Exception("Rollback did not restore the reviewed profile.");
        var unavailable = change with { Restart = _ => throw new InvalidOperationException("Fixture unavailable.") };
        unavailable.Prepare(before);
        try { unavailable.Apply(JsonNode.Parse(original)!.AsObject(), null); throw new Exception("Failed rollback passed."); }
        catch (InvalidOperationException error) when (error.Message.Contains("Previous settings need recovery")) { }
        if (File.ReadAllText(journal) != before) throw new Exception("Pending recovery lost the original settings.");
        change.Restore(null);
        if (File.Exists(journal) || File.ReadAllText(path) != before) throw new Exception("Recovery did not finish.");
        Console.WriteLine("Verified installed settings, edit validation, persistence, stale review rejection and rollback.");
    }
}
