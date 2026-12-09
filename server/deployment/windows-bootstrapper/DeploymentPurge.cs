using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using RokoRAG.Setup;

namespace RokoRAG.Bootstrap;

// Runs from the downloaded bundle, including when the installed launcher or WSLC is missing.
internal static class DeploymentPurge
{
    static FileAttributes? Attributes(string path)
    {
        try { return File.GetAttributes(path); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    internal static void Check(string path)
    {
        for (string? part = Path.GetFullPath(path); part != null; part = Path.GetDirectoryName(part))
            if ((Attributes(part).GetValueOrDefault() & FileAttributes.ReparsePoint) != 0)
                throw new IOException("Linked uninstall target: " + part);
    }

    internal static void Files(string vendor, bool deleteExports)
    {
        string root = Path.Combine(vendor, "setup");
        string state = Path.Combine(vendor, "deployments", "rokorag");
        string exports = Path.Combine(state, "backup-exports");
        string recovery = Path.Combine(root, "recovery");
        var errors = new List<string>();
        void Attempt(string path, Action work)
        {
            try { Check(path); work(); }
            catch (Exception e) { errors.Add(path + ": " + e.Message); }
        }
        void Remove(string path)
        {
            Attempt(path, () =>
            {
                var attrs = Attributes(path);
                if (attrs == null) return;
                if ((attrs & FileAttributes.Directory) != 0)
                {
                    foreach (string child in Directory.GetFileSystemEntries(path)) Remove(child);
                    Directory.Delete(path);
                }
                else
                {
                    if ((attrs & FileAttributes.ReadOnly) != 0)
                        File.SetAttributes(path, attrs.Value & ~FileAttributes.ReadOnly);
                    File.Delete(path);
                }
            });
        }
        void Empty(string path)
        {
            Attempt(path, () => { if (Directory.Exists(path) && !Directory.EnumerateFileSystemEntries(path).Any()) Directory.Delete(path); });
        }
        void Disks(string dir)
        {
            Attempt(dir, () =>
            {
                if (!new DriveInfo(Path.GetPathRoot(dir)).IsReady) throw new IOException("Reconnect the storage drive.");
                foreach (string name in new[] { "storage.vhdx", "swap.vhdx" })
                {
                    string file = Path.Combine(dir, name);
                    Attempt(file, () =>
                    {
                        if ((Attributes(file).GetValueOrDefault() & FileAttributes.Directory) != 0)
                            throw new IOException("Expected a virtual disk file.");
                        Remove(file);
                    });
                }
                Empty(dir);
            });
        }
        void FromRecords(string record, string profile, string? snapshotId)
        {
            var locations = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            void Add(string path)
            {
                if (path.Length < 3 || !char.IsLetter(path[0]) || path[1] != ':' || path[2] != '\\' ||
                    !string.Equals(Path.GetFullPath(path),path,StringComparison.OrdinalIgnoreCase) ||
                    !string.Equals(Path.GetFileName(path),"rokorag",StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Invalid RokoRAG storage record: " + path);
                locations.Add(path);
            }
            int beforeRecords = errors.Count;
            Attempt(record, () => { if (Attributes(record) != null) Add(File.ReadAllText(record)); });
            Attempt(profile, () =>
            {
                if (Attributes(profile) == null) return;
                var data = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(profile));
                if ((string)data["stack"] != "rokorag") throw new IOException("Unexpected deployment name.");
                var settings = (Dictionary<string,object>)data["wsl_containers"];
                Add(Path.Combine((string)settings["storage_path"], "rokorag"));
            });
            // Either independently recorded path suffices after an interrupted write.
            if (locations.Count == 1 && errors.Count > beforeRecords)
                errors.RemoveRange(beforeRecords, errors.Count - beforeRecords);
            if (locations.Count > 1)
            {
                errors.Add($"Conflicting disk locations in {record} and {profile}: {string.Join(", ", locations)}");
                return;
            }
            foreach (string dir in locations)
                Disks(snapshotId == null ? dir : Path.Combine(Path.GetDirectoryName(dir), ".rokorag-recovery-" + snapshotId));
        }
        string storage = Path.Combine(state, "storage.txt");
        string profilePath = Path.Combine(root, "deployment.json");
        Disks(Path.Combine(vendor, "wsl", "rokorag"));
        FromRecords(storage, profilePath, null);
        Attempt(recovery, () =>
        {
            if (!Directory.Exists(recovery)) return;
            foreach (string snapshot in Directory.GetDirectories(recovery))
            {
                string id = Path.GetFileName(snapshot);
                if (!Guid.TryParseExact(id, "N", out _)) { Remove(snapshot); continue; }
                int before = errors.Count;
                FromRecords(Path.Combine(snapshot,"state","storage.txt"),Path.Combine(snapshot,"deployment.json"),id);
                if (before == errors.Count) Remove(snapshot);
            }
        });
        Empty(recovery);
        // Keep disk locators until every disk has been processed so offline volumes remain retryable.
        var retained = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            storage, profilePath, recovery, Path.Combine(root, "added-trust"),
            Path.Combine(root, "update.lock"), Path.Combine(root, "start.lock")
        };
        foreach (var folder in new[] { state, root })
            Attempt(folder, () =>
            {
                if (!Directory.Exists(folder)) return;
                foreach (string child in Directory.GetFileSystemEntries(folder))
                {
                    if (retained.Contains(child)) continue;
                    if (string.Equals(child, exports, StringComparison.OrdinalIgnoreCase) && !deleteExports)
                    {
                        Attempt(exports, () =>
                        {
                            foreach (string item in Directory.GetFileSystemEntries(exports))
                                if (Directory.Exists(item) || !item.EndsWith(".age",StringComparison.OrdinalIgnoreCase)) Remove(item);
                            Empty(exports);
                        });
                    }
                    else Remove(child);
                }
            });
        if (errors.Count != 0) throw new IOException(string.Join(Environment.NewLine,errors));
        Remove(storage);
        Remove(profilePath);
        Empty(state);
        Empty(Path.GetDirectoryName(state));
        Empty(Path.Combine(vendor,"wsl"));
        if (errors.Count != 0) throw new IOException(string.Join(Environment.NewLine,errors));
    }

    internal static void RemoveSelectedExport(string file)
    {
        // Only encrypted backup packages explicitly chosen in the file picker are external purge targets.
        Check(file);
        if (!file.EndsWith(".tar.age", StringComparison.OrdinalIgnoreCase))
            throw new IOException("Expected an exported RokoRAG backup: " + file);
        if (Attributes(file) != null) File.Delete(file);
    }

    internal static void RemoveUserIntegration()
    {
        using var user = WindowsIdentity.GetCurrent();
        dynamic scheduler = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service", true)!)!;
        scheduler.Connect();
        dynamic folder = scheduler.GetFolder("\\");
        string name = $"RokoRAG Start ({user.User!.Value})";
        try
        {
            if ((string)folder.GetTask(name).Definition.RegistrationInfo.Description ==
                "RokoRAG installer: start the evaluation installation at sign-in") folder.DeleteTask(name, 0);
        }
        catch (Exception e) when (e.HResult == unchecked((int)0x80070002)) { }
        using var run = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true);
        if (string.Equals(run?.GetValue("RokoRAGSetup") as string, "\"" + MaintenanceStop.Launcher + "\"",StringComparison.OrdinalIgnoreCase))
            run!.DeleteValue("RokoRAGSetup", false);
        string markers = Path.Combine(MaintenanceStop.Root,"added-trust");
        Check(markers);
        if (!Directory.Exists(markers)) return;
        using var store = new X509Store(StoreName.Root,StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadWrite);
        foreach (string marker in Directory.GetFiles(markers))
        {
            Check(marker);
            string thumb = Path.GetFileName(marker);
            if (thumb.Length != 40 || !thumb.All(Uri.IsHexDigit)) throw new IOException("Invalid certificate record: " + marker);
            foreach (var cert in store.Certificates.Find(X509FindType.FindByThumbprint,thumb,false)) store.Remove(cert);
            File.Delete(marker);
        }
        Directory.Delete(markers);
    }
}
