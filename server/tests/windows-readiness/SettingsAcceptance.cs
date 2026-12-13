using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Use the real editor and profile journal with a private profile. Inject a
// failed restart to exercise rollback without stopping the installed service.
internal static class SettingsAcceptance
{
    internal static void Run(string directory)
    {
        // Exercise both whole-GiB boundaries at a one-MiB resolution.
        var sizing = PostgresMemory.Size(12288, 4, 1, 1, false, false, false, true);
        if (sizing.ReserveMiB != 9472 || sizing.Maximum != 2 || sizing.Suggested != 2)
            throw new Exception("The measured evaluation profile no longer matches the published sizing record.");
        foreach (var larger in new[] {
            PostgresMemory.Size(12288, 8, 1, 1, false, false, false, true),
            PostgresMemory.Size(12288, 4, 2, 1, false, false, false, true),
            PostgresMemory.Size(12288, 4, 1, 2, false, false, false, true),
            PostgresMemory.Size(12288, 4, 1, 1, true, true, false, true),
            PostgresMemory.Size(12288, 4, 1, 1, false, false, true, true) })
        {
            var constrained = larger with { TotalMiB = larger.ReserveMiB + 1024 };
            if (larger.ReserveMiB <= sizing.ReserveMiB || constrained.Suggested != 0 || constrained.Allows(1))
                throw new Exception("A larger workload failed to reserve memory or qualified for the evaluation exception.");
        }
        foreach (var (available, min, max) in new[] { (1023u, 2u, 0u), (1024u, 1u, 1u),
                     (2047u, 1u, 1u), (2048u, 2u, 2u) })
        {
            var range = sizing with { TotalMiB = sizing.ReserveMiB + available };
            if (range.Maximum != max || range.Minimum != min || range.Allows(1) != (max == 1) ||
                range.Allows(max + 1) || (max != 0 && !range.Allows(range.Suggested)))
                throw new Exception("Invalid PostgreSQL range at " + available + " MiB available.");
        }
        var document = new JsonObject
        {
            ["runtime"] = "wsl-containers", ["version"] = 2, ["stack"] = "test",
            ["observability"] = false, ["native_agent"] = true, ["insecure_local_development"] = false,
            ["settings"] = new JsonObject(),
            ["wsl_containers"] = new JsonObject { ["memory_mb"] = 11264u, ["cpu_count"] = 2, ["storage_path"] = directory },
            ["ingress"] = new JsonObject { ["hostname"] = "console.test", ["mode"] = "generated",
                ["revision"] = Guid.NewGuid().ToString("N"), ["version"] = 1 }
        };
        var upgrade = DeploymentProfile.Parse(document.ToJsonString()).Document;
        foreach (string? audio in new string?[] { null, "false", "true" })
        foreach (string device in new[] { "", "GPU-" + Guid.NewGuid() })
        {
            if (audio != null) upgrade["settings"]!["DOCLING_AUDIO_ENABLED"] = audio;
            upgrade["settings"]!["DOCLING_GPU_UUID"] = device;
            DeploymentProfile.EnableUpdateServices(upgrade);
            var parsed = DeploymentProfile.Parse(upgrade.ToJsonString());
            if (SetupInstallation.Resources.FromProfile(parsed).InstallAudio != (audio == "true") ||
                parsed.GpuFor("docling-audio") != device)
                throw new Exception("Upgrade changed the saved audio installation or device choice.");
        }
        var invalid = document.DeepClone().AsObject();
        invalid["wsl_containers"]!["postgres_memory_gib"] = 99;
        try { DeploymentProfile.Parse(invalid.ToJsonString()); throw new Exception("Out-of-range saved budget accepted."); }
        catch (InvalidDataException error) when (error.Message.Contains("PostgreSQL")) { }
        string original = document.ToJsonString();
        uint editedMemory = 0;
        Exception? uiFailure = null;
        var thread = new Thread(() =>
        {
            try
            {
                var window = new SetupWindow(false);
                WindowsHost Host(int gib) => new(4, (ulong)gib << 30, 0);
                var host = Host(16);
                if (host.DefaultMemoryMiB != 8192 || host.MaximumMemoryMiB != 12288 ||
                    Host(15).MaximumMemoryMiB != 7680 || Host(17).MaximumMemoryMiB != 12288 ||
                    Host(32).MaximumMemoryMiB != 23 * 1024)
                    throw new Exception("The advanced memory limit or default changed outside the intended range.");
                window.ShowSettingsEditor(new SetupRelease("test", "1.0", "test"), original, host);
                var controls = ((StackPanel)window.Fields.Children[0]).Children;
                var inputs = controls.OfType<Label>().Select(label => label.Target).OfType<TextBox>().ToArray();
                var choices = controls.OfType<ComboBox>().ToArray();
                if (window.Heading.Text != "Change RokoRAG settings" || inputs[0].Text != "11264" ||
                    inputs[1].Text != "2" || window.Next.IsEnabled || !window.Description.Text.Contains(directory))
                    throw new Exception("The editor did not open with the saved resources.");
                var memory = inputs[0];
                uint limit = host.MaximumMemoryMiB;
                memory.Text = "12289";
                if (window.Next.IsEnabled) throw new Exception("Save accepted more than 12 GiB on a 16 GiB host.");
                memory.Text = limit.ToString();
                memory.Select(0, 0);
                var insert = new TextCompositionEventArgs(Keyboard.PrimaryDevice,
                    new TextComposition(InputManager.Current, memory, "7")) { RoutedEvent = TextCompositionManager.PreviewTextInputEvent };
                memory.RaiseEvent(insert);
                if (memory.MaxLength != limit.ToString().Length + 1 || insert.Handled)
                    throw new Exception("A full memory value blocked insertion of the spare digit.");
                memory.SelectedText = "7";
                if (window.Next.IsEnabled) throw new Exception("An out-of-range intermediate memory value enabled Save.");
                memory.SelectAll();
                memory.SelectedText = "";
                if (window.Next.IsEnabled) throw new Exception("Invalid memory enabled Save.");
                string replacement = "12288";
                var paste = new DataObjectPastingEventArgs(new DataObject(DataFormats.UnicodeText, replacement), false, DataFormats.UnicodeText);
                memory.RaiseEvent(paste);
                if (paste.CommandCancelled) throw new Exception("A valid memory paste was rejected.");
                memory.SelectedText = replacement;
                editedMemory = uint.Parse(memory.Text);
                if (editedMemory != DeploymentProfile.MinimumMonitoringMemory && !window.Next.IsEnabled)
                    throw new Exception("A valid replacement memory value did not enable Save.");
                inputs[0].Text = "11264";
                inputs[1].Text = "";
                if (!window.Next.IsEnabled) throw new Exception("Selecting WSL default did not enable Save.");
                if (Environment.ProcessorCount >= 3)
                {
                    inputs[1].SelectedText = "3";
                    if (inputs[1].Text != "3" || !window.Next.IsEnabled)
                        throw new Exception("The processor field rejected a replacement count after clearing.");
                }
                inputs[1].Text = "2";
                if (window.Next.IsEnabled) throw new Exception("Reverting the edit kept Save enabled.");
                var audio = controls.OfType<CheckBox>().Single();
                audio.IsChecked = true;
                if (!window.Next.IsEnabled) throw new Exception("Adding audio did not enable Save.");
                audio.IsChecked = false;
                if (window.Next.IsEnabled) throw new Exception("Reverting audio kept Save enabled.");
                choices[0].SelectedItem = 8;
                if (!window.Next.IsEnabled) throw new Exception("A pipeline edit did not enable Save.");
                choices[0].SelectedItem = 4;
                if (window.Next.IsEnabled) throw new Exception("Reverting pipeline count kept Save enabled.");
                inputs[1].Text = "";
                var database = inputs[2];
                memory.Text = "12288";
                database.Text = "4";
                if (!window.Next.IsEnabled) throw new Exception("A valid explicit budget was rejected.");
                memory.Text = "11264";
                if (database.Text != "4" || window.Next.IsEnabled) throw new Exception("Invalid explicit budget was lost or accepted.");
                database.Text = "2";
                if (!window.Next.IsEnabled) throw new Exception("Correcting the budget did not enable Save.");
                database.Text = "1";
                if (window.Next.IsEnabled) throw new Exception("Evaluation budget was accepted when 2 GiB fit.");
                controls.OfType<Button>().Single(button => Equals(button.Content, "Use recommended budget"))
                    .RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (database.Text != "2" || !window.Next.IsEnabled) throw new Exception("Restoring the recommendation failed.");
                window.Fields.Children.Clear();
                var evaluation = document.DeepClone().AsObject();
                evaluation["observability"] = true;
                evaluation["wsl_containers"]!["memory_mb"] = sizing.ReserveMiB + 1024;
                window.ShowSettingsEditor(new SetupRelease("test", "1.0", "test"), evaluation.ToJsonString(), host);
                var evaluationFields = ((StackPanel)window.Fields.Children[0]).Children;
                var evalInputs = evaluationFields.OfType<Label>().Select(label => label.Target).OfType<TextBox>().ToArray();
                if (evalInputs[2].Text != "1" || !evaluationFields.OfType<TextBlock>().Any(t => t.Text.Contains("evaluation workloads only")))
                    throw new Exception("The evaluation limit or warning is missing.");
                evalInputs[0].Text = (sizing.ReserveMiB + 2048).ToString();
                if (evalInputs[2].Text != "2") throw new Exception("Automatic sizing did not advance to the normal minimum.");
                evalInputs[0].Text = (sizing.ReserveMiB + 1023).ToString();
                if (window.Next.IsEnabled) throw new Exception("A profile without a feasible budget enabled Save.");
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
        (saved with { Memory = editedMemory, Cpus = null, InstallAudio = true }).Apply(document);
        change.Prepare(original);
        change.Apply(document, null);
        var reopened = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(path));
        if (reopened.Memory != editedMemory || reopened.Cpus != null || !reopened.InstallAudio || File.Exists(journal) || starts != 1 ||
            reopened.PostgresGiB != null || (uint?)document["wsl_containers"]?["postgres_memory_gib"] != reopened.SelectedPostgresGiB)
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
