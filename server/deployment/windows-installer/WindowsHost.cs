using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

namespace RokoRAG.Setup;

// Shared by the inbox .NET Framework bootstrapper and the installed WPF wizard.
// Capture installed capacity separately from transient pressure observed by Windows.
internal sealed class WindowsHost
{
    internal readonly int Processors;
    internal readonly ulong MemoryBytes, AvailableBytes;
    internal WindowsHost(int processors, ulong memoryBytes, ulong availableBytes)
    {
        Processors = processors;
        MemoryBytes = memoryBytes;
        AvailableBytes = availableBytes;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct MemoryStatus
    {
        public uint Length, MemoryLoad;
        public ulong TotalPhysical, AvailablePhysical, TotalPageFile, AvailablePageFile,
            TotalVirtual, AvailableVirtual, AvailableExtendedVirtual;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GlobalMemoryStatusEx(ref MemoryStatus status);
    [DllImport("kernel32.dll")]
    static extern bool GetPhysicallyInstalledSystemMemory(out ulong kilobytes);
    [DllImport("kernel32.dll")]
    static extern bool IsProcessorFeaturePresent(uint feature);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool IsWow64Process2(IntPtr process, out ushort processMachine, out ushort nativeMachine);

    internal static WindowsHost Read()
    {
        var status = new MemoryStatus { Length = (uint)Marshal.SizeOf(typeof(MemoryStatus)) };
        if (!GlobalMemoryStatusEx(ref status))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "Setup could not read the available Windows memory.");
        // Firmware includes hardware-reserved RAM. VMs can also report stale firmware
        // capacity after dynamic allocation; in that case use the guest's visible RAM.
        ulong capacity = status.TotalPhysical;
        if (GetPhysicallyInstalledSystemMemory(out ulong kb) && kb >= capacity / 1024 &&
            kb - capacity / 1024 < 1024 * 1024)
            capacity = kb * 1024;
        return new WindowsHost(Environment.ProcessorCount, capacity, status.AvailablePhysical);
    }

    internal uint DefaultCpus => (uint)Math.Max(2, Processors / 2);
    ulong TotalMiB => MemoryBytes >> 20;
    internal uint DefaultMemoryMiB => TotalMiB >= 49152 ? 16384 :
        (uint)Math.Min(8192UL, TotalMiB / 2);
    internal int DefaultConcurrency => DefaultCpus >= 4 && DefaultMemoryMiB >= 8192 ? 2 : 1;
    internal uint MaximumMemoryMiB
    {
        get
        {
            ulong total = TotalMiB;
            ulong reserve = total switch { <= 32768 => 8192, <= 65536 => 12288, <= 131072 => 16384, <= 262144 => 24576, _ => 32768 };
            ulong remaining = total > reserve ? total - reserve : 0;
            // Retain the tiered Windows reserve and 2.5% virtualization overhead;
            // smaller evaluation guests can assign half their RAM to WSL.
            // Advanced settings allow 12 GiB starting at 16 GiB of host RAM.
            uint minimumCeiling = total >= 16384 ? 12288u : DefaultMemoryMiB;
            return Math.Max(minimumCeiling, (uint)Math.Min(uint.MaxValue, remaining * 39 / 40));
        }
    }

    internal void CheckCapacity()
    {
        if (Processors < 2) throw new InvalidOperationException($"Windows has {Processors} logical processor. Assign at least 2 processors to this PC or VM.");
        if (MemoryBytes < (12UL << 30)) throw new InvalidOperationException($"Windows has {MemoryBytes / (double)(1L << 30):0.##} GiB RAM. Control requires at least 12 GiB. Assign at least 16 GiB for a new evaluation installation.");
    }

    internal static void CheckPlatform(int build, string? edition, ushort machine, bool virtualization)
    {
        // Build 26100 identifies 24H2 and Server 2025. Server Core has a
        // distinct installation type and cannot host the graphical workflow.
        if (machine != 0x8664 || !(edition == "Client" && build >= 26100 || edition == "Server" && build == 26100))
            throw new InvalidOperationException($"Detected Windows {edition}, build {build}, native machine 0x{machine:X4}. Use x64 Windows 11 24H2 or later, or Windows Server 2025 with Desktop Experience.");
        if (!virtualization)
            throw new InvalidOperationException("Windows cannot use hardware virtualization. Enable it in firmware or expose nested virtualization to this VM.");
    }

    internal static WindowsHost Check()
    {
        var build = Environment.OSVersion.Version;
        var edition = Registry.GetValue(@"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion", "InstallationType", "") as string;
        // The x64 package can also run under ARM emulation. IsWow64Process2
        // is present on all supported builds. PF_VIRT_FIRMWARE_ENABLED is 21.
        ushort machine = 0;
        if (build.Build >= 26100 && !IsWow64Process2(new IntPtr(-1), out _, out machine))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "Setup could not determine the native processor architecture.");
        CheckPlatform(build.Build, edition, machine, IsProcessorFeaturePresent(21));
        var host = Read();
        host.CheckCapacity();
        return host;
    }
}

internal static class WindowsDisk
{
    internal const long MinimumFree = 30_000_000_000; // Product requirement in decimal GB.

    internal static long RequiredData(string stagingPath, string dataPath, long staging, long data) =>
        Math.Max(MinimumFree, checked(data + (string.Equals(Path.GetPathRoot(stagingPath), Path.GetPathRoot(dataPath),
            StringComparison.OrdinalIgnoreCase) ? staging : 0)));

    internal static void Require(string path, long bytes)
    {
        var drive = new DriveInfo(Path.GetPathRoot(path)!);
        if (drive.DriveType != DriveType.Fixed || !drive.IsReady)
            throw new IOException($"Choose an accessible local fixed drive instead of {drive.Name}.");
        long free = drive.AvailableFreeSpace;
        if (free < bytes)
            throw new IOException($"{drive.Name} has {free / 1e9:N2} GB free and needs {bytes / 1e9:N2} GB. Free another {Math.Ceiling((bytes - free) / 1e7) / 100:N2} GB or choose a different data drive.");
    }
}
