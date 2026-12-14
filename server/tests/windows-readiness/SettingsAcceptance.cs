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
        // Setup must size the same replicas the renderer creates for every supported count.
        foreach (int slots in Enumerable.Range(1, 64))
        {
            var (replicas, workers) = PostgresMemory.ReplicaLayout(slots);
            if (replicas * workers != slots || workers != Enumerable.Range(1, 4).Where(n => slots % n == 0).Max())
                throw new Exception("Unexpected replica layout for " + slots + " slots.");
            var profile = PostgresMemory.Size(65536, 64, 1, slots, false, false, false, true);
            long expected = 1024 + 1536 + 1536 + 64 * 64 + 3072 +
                replicas * PostgresMemory.EmbeddingReplicaMiB + (slots - replicas) * PostgresMemory.AdditionalEmbeddingSlotMiB;
            if (profile.ReserveMiB != expected)
                throw new Exception("Setup charged the wrong number of replicas or shared slots.");
        }
        var unmonitored = PostgresMemory.Size(12288, 4, 1, 1, false, false, false, false);
        uint fixtureMiB = (uint)unmonitored.ReserveMiB + 3200;
        uint recommended = (unmonitored with { TotalMiB = fixtureMiB }).Suggested;
        var document = new JsonObject
        {
            ["runtime"] = "wsl-containers", ["version"] = 2, ["stack"] = "test",
            ["observability"] = false, ["native_agent"] = true, ["insecure_local_development"] = false,
            ["settings"] = new JsonObject(),
            ["wsl_containers"] = new JsonObject { ["memory_mb"] = fixtureMiB, ["cpu_count"] = 2, ["storage_path"] = directory },
            ["ingress"] = new JsonObject { ["hostname"] = "console.test", ["mode"] = "generated",
                ["revision"] = Guid.NewGuid().ToString("N"), ["version"] = 1 }
        };
        var upgrade = DeploymentProfile.Parse(document.ToJsonString()).Document;
        var approved = document.DeepClone().AsObject();
        approved["observability"] = true;
        approved["wsl_containers"]!["memory_mb"] = 12288u;
        approved["wsl_containers"]!["postgres_memory_mib"] = 2816u;
        var active = DeploymentProfile.Parse(approved.ToJsonString());
        var review = SetupInstallation.Resources.FromProfile(active);
        if (review.PostgresMiB != 2816 || !review.Budget.Allows(2816) || review.EmbeddingMiB != 2048)
            throw new Exception("An existing allocation was changed or accepted without checking the new reserve.");
        (review with { Memory = 16384, PostgresMiB = 2816 }).Apply(active.Document);
        if ((int?)active.Document["wsl_containers"]!["postgres_memory_sizing_version"] != PostgresMemory.SizingVersion)
            throw new Exception("The confirmed profile did not retain the reviewed sizing policy.");
        foreach (bool automatic in new[] { false, true })
        {
            var legacy = document.DeepClone().AsObject();
            legacy["wsl_containers"]!["postgres_memory_gib"] = 2;
            legacy["wsl_containers"]!["postgres_memory_auto"] = automatic;
            var migrated = DeploymentProfile.Parse(legacy.ToJsonString());
            var resources = SetupInstallation.Resources.FromProfile(migrated);
            var limits = migrated.Document["wsl_containers"]!.AsObject();
            if (limits.ContainsKey("postgres_memory_gib") || (uint?)limits["postgres_memory_mib"] != 2048 ||
                resources.PostgresMiB != (automatic ? null : 2048u))
                throw new Exception("Reading a legacy profile changed its active allocation or its sizing mode.");
            resources.Apply(migrated.Document);
            if ((uint?)limits["postgres_memory_mib"] != (automatic ? recommended : 2048u))
                throw new Exception("Applying reviewed resources lost the original sizing mode.");
        }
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
        invalid["wsl_containers"]!["postgres_memory_mib"] = 99000;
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
                    Host(32).MaximumMemoryMiB != 23961 || new WindowsHost(4, 32256UL << 20, 0).MaximumMemoryMiB != 23462)
                    throw new Exception("The advanced memory limit or default changed outside the intended range.");
                window.ShowSettingsEditor(new SetupRelease("test", "1.0", "test"), original, host);
                var controls = ((StackPanel)window.Fields.Children[0]).Children;
                var inputs = controls.OfType<Label>().Select(label => label.Target).OfType<TextBox>().ToArray();
                var choices = controls.OfType<ComboBox>().ToArray();
                if (window.Heading.Text != "Change RokoRAG settings" || inputs[0].Text != fixtureMiB.ToString() ||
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
                inputs[0].Text = fixtureMiB.ToString();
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
                database.Text = unmonitored.Maximum.ToString();
                if (!window.Next.IsEnabled) throw new Exception("A valid explicit budget was rejected.");
                memory.Text = fixtureMiB.ToString();
                if (database.Text != unmonitored.Maximum.ToString() || !window.Next.IsEnabled) throw new Exception("Advisory limit blocked a manual budget.");
                database.Text = "2815";
                if (!window.Next.IsEnabled) throw new Exception("Correcting the budget did not enable Save.");
                database.Text = "1024";
                if (!window.Next.IsEnabled) throw new Exception("The workload recommendation blocked a manual budget.");
                controls.OfType<Button>().Single(button => Equals(button.Content, "Use recommended budget"))
                    .RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (database.Text != recommended.ToString() || !window.Next.IsEnabled) throw new Exception("Restoring the recommendation failed.");
                CheckMemoryRecovery(window, document);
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
        (saved with { Memory = editedMemory, Cpus = null, InstallAudio = true, PostgresMiB = 884, EmbeddingMiB = 512 }).Apply(document);
        change.Prepare(original);
        change.Apply(document, null);
        var reopened = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(path));
        if (reopened.Memory != editedMemory || reopened.Cpus != null || !reopened.InstallAudio || File.Exists(journal) || starts != 1 ||
            reopened.PostgresMiB != 884 || reopened.EmbeddingMiB != 512 || (uint?)document["wsl_containers"]?["postgres_memory_mib"] != reopened.SelectedPostgresMiB)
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

    // Drive the real Advanced editor through a capacity error, a reversal and
    // a valid manual correction. Each assertion checks what the operator sees.
    static void CheckMemoryRecovery(SetupWindow window, JsonObject template)
    {
        var host = new WindowsHost(8, 64UL << 30, 0);
        var saved = new SetupInstallation.Resources(0, 2, "", "", Parsing: 1, Embedding: 1);
        foreach (bool manual in new[] { false, true })
        {
            saved = saved with { Memory = (uint)saved.Budget.ReserveMiB + 2186, PostgresMiB = manual ? 2186u : null };
            var profile = template.DeepClone().AsObject();
            profile["observability"] = true;
            saved.Apply(profile);
            window.Fields.Children.Clear();
            window.ShowSettingsEditor(new SetupRelease("test", "1.0", "test"), profile.ToJsonString(), host);
            var controls = ((StackPanel)window.Fields.Children[0]).Children;
            var fields = controls.OfType<Label>().Select(label => label.Target).OfType<TextBox>().ToArray();
            var budget = fields[2];
            var choices = controls.OfType<ComboBox>().ToArray();
            var audio = controls.OfType<CheckBox>().Single();
            void Check(SetupInstallation.Resources expected, bool changed)
            {
                if (controls[controls.IndexOf(choices[1]) + 1] is not TextBlock
                    { Text: "Parsing speed can be up to 20 times faster for documents with images.",
                      Visibility: Visibility.Visible, TextWrapping: TextWrapping.Wrap } note ||
                    System.Windows.Automation.AutomationProperties.GetHelpText(choices[1]) != note.Text)
                    throw new Exception("The Docling device selector must show its GPU guidance for either device choice.");
                var range = expected.Budget;
                bool feasible = range.Suggested > 0;
                string text = expected.PostgresMiB?.ToString() ?? (feasible ? range.Suggested.ToString() : "");
                bool valid = feasible && range.Allows(expected.SelectedPostgresMiB);
                string hint = System.Windows.Automation.AutomationProperties.GetHelpText(budget);
                var warnings = controls.OfType<TextBlock>().Where(block => block.Visibility == Visibility.Visible &&
                    block.Text.StartsWith("⚠")).ToArray();
                var expectedWarnings = new[] { range.Advice(expected.SelectedPostgresMiB).Trim(), range.EmbeddingWarning }
                    .Where(message => message.Length > 0).ToArray();
                if (!warnings.Select(block => System.Windows.Automation.AutomationProperties.GetName(block))
                        .SequenceEqual(expectedWarnings.Select(message => "Warning: " + message)) ||
                    warnings.Any(block => !Equals(block.Foreground, SystemColors.HotTrackBrush)))
                    throw new Exception("Advanced settings did not refresh the accessible blue memory warnings.");
                if (!hint.Contains($"Remaining after those budgets: {range.Maximum:N0} MiB") ||
                    budget.IsReadOnly || budget.Text != text || window.Next.IsEnabled != (valid && changed))
                    throw new Exception($"Advanced memory recovery at {range.Maximum} MiB: {hint}; entry '{budget.Text}', save={window.Next.IsEnabled}");
            }
            Check(saved, false);
            var pool = fields[3];
            pool.Text = saved.Budget.RecommendedEmbedding.ToString();
            Check(saved with { EmbeddingMiB = saved.Budget.RecommendedEmbedding }, true);
            foreach (uint amount in new uint[] { 0, 512, 2048 })
            {
                pool.Text = amount.ToString();
                Check(saved with { EmbeddingMiB = amount }, amount != saved.EmbeddingMiB);
                if (!System.Windows.Automation.AutomationProperties.GetHelpText(pool).Contains("2,048 MiB or more for local embedding in production") ||
                    controls.OfType<TextBlock>().Any(block => block.Text.StartsWith("⚠") && block.Text.Contains("for local embedding in production")) != (amount < 2048))
                    throw new Exception("The embedding recommendation must become ordinary guidance at 2,048 MiB.");
            }
            budget.Text = "884";
            Check(saved with { PostgresMiB = 884 }, true);
            if (manual) budget.Text = saved.PostgresMiB.ToString();
            else controls.OfType<Button>().Single(button => Equals(button.Content, "Use recommended budget"))
                .RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Check(saved, false);
            choices[4].SelectedItem = 2;
            Check(saved with { Embedding = 2 }, true);
            choices[4].SelectedItem = 1;
            Check(saved, false);
            choices[2].SelectedItem = 2;
            Check(saved with { Parsing = 2 }, true);
            choices[2].SelectedItem = 1;
            choices[0].SelectedItem = 8;
            Check(saved with { Pipelines = 8 }, true);
            choices[0].SelectedItem = 4;
            audio.IsChecked = true;
            Check(saved with { InstallAudio = true }, true);
            audio.IsChecked = false;
            var gpu = new ComboBoxItem { Content = "Test adapter", Tag = "GPU-" + Guid.NewGuid() };
            choices[3].Items.Add(gpu);
            choices[3].SelectedItem = gpu;
            Check(saved with { FastEmbedGpu = (string)gpu.Tag }, true);
            choices[3].SelectedIndex = 0;
            Check(saved, false);
            var parseGpu = new ComboBoxItem { Content = "Test adapter", Tag = gpu.Tag };
            choices[1].Items.Add(parseGpu);
            choices[1].SelectedItem = parseGpu;
            Check(saved with { DoclingGpu = (string)gpu.Tag }, true);
            choices[1].SelectedIndex = 0;
            Check(saved, false);

            // Reproduce the reported 884 MiB remainder in the real Advanced editor.
            fields[0].Text = "12288";
            pool.Text = "3980";
            choices[4].SelectedItem = 2;
            if (!System.Windows.Automation.AutomationProperties.GetHelpText(budget)
                    .Contains($"Remaining after those budgets: {884:N0} MiB") || !budget.IsEnabled)
                throw new Exception("The low-memory profile did not expose an editable PostgreSQL budget.");
            budget.Text = "884";
            Check(saved with { Memory = 12288, EmbeddingMiB = 3980, Embedding = 2, PostgresMiB = 884 }, true);
            pool.Text = saved.EmbeddingMiB.ToString();
            var roomy = saved with { Memory = (uint)saved.Budget.ReserveMiB + 8192, PostgresMiB = 8192 };
            fields[0].Text = roomy.Memory.ToString();
            budget.Text = "8192";
            choices[4].SelectedItem = 2;
            roomy = roomy with { Embedding = 2 };
            Check(roomy, true);
            budget.Text = (roomy.Budget.Maximum + 1).ToString();
            Check(roomy with { PostgresMiB = roomy.Budget.Maximum + 1 }, true);
            budget.Text = roomy.Budget.Maximum.ToString();
            Check(roomy with { PostgresMiB = roomy.Budget.Maximum }, true);
        }
    }
}
