using System;
using System.Globalization;
using System.Runtime.InteropServices;

namespace RokoRAG.Setup;

// Burn and the WPF wizard exchange screen pixels, since their layout units can
// differ on a scaled display. Clamp to the nearest available monitor if the
// display layout changes between the two processes.
internal static class SetupWindowPlacement
{
    internal const string Variable = "ROKORAG_SETUP_WINDOW_BOUNDS";

    [StructLayout(LayoutKind.Sequential)]
    struct Rect { internal int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    struct MonitorInfo { internal int Size; internal Rect Monitor, Work; internal uint Flags; }

    [DllImport("user32.dll")]
    static extern IntPtr MonitorFromRect(ref Rect bounds, uint flags);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfo info);

    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr window, IntPtr insertAfter, int x, int y, int width, int height, uint flags);

    internal static string Encode(int x, int y, int width, int height) =>
        string.Format(CultureInfo.InvariantCulture, "{0},{1},{2},{3}", x, y, width, height);

    internal static bool Restore(IntPtr window, string? value)
    {
        var fields = value?.Split(',');
        if (fields?.Length != 4) return false;
        var numbers = new int[4];
        for (int i = 0; i < fields.Length; i++)
            if (!int.TryParse(fields[i], NumberStyles.Integer, CultureInfo.InvariantCulture, out numbers[i])) return false;
        var (x, y, width, height) = (numbers[0], numbers[1], numbers[2], numbers[3]);
        if (width <= 0 || height <= 0 || (long)x + width > int.MaxValue || (long)y + height > int.MaxValue) return false;

        var bounds = new Rect { Left = x, Top = y, Right = x + width, Bottom = y + height };
        const uint nearestMonitor = 2;
        var info = new MonitorInfo { Size = Marshal.SizeOf<MonitorInfo>() };
        if (!GetMonitorInfo(MonitorFromRect(ref bounds, nearestMonitor), ref info)) return false;
        var area = info.Work;
        width = Math.Min(width, area.Right - area.Left);
        height = Math.Min(height, area.Bottom - area.Top);
        x = Math.Max(area.Left, Math.Min(x, area.Right - width));
        y = Math.Max(area.Top, Math.Min(y, area.Bottom - height));
        const uint keepZOrderAndFocus = 0x0004 | 0x0010;
        return SetWindowPos(window, IntPtr.Zero, x, y, width, height, keepZOrderAndFocus);
    }
}
