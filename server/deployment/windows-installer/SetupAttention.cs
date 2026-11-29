using System;
using System.Runtime.InteropServices;

namespace RokoRAG.Setup;

// Use the normal taskbar attention cue when a decision is ready in the
// background. The installer never raises itself over another application.
internal static class SetupAttention
{
    [StructLayout(LayoutKind.Sequential)]
    struct FlashInfo
    {
        internal uint Size;
        internal IntPtr Window;
        internal uint Flags, Count, Timeout;
    }

    [DllImport("user32.dll")]
    static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    static extern bool FlashWindowEx(ref FlashInfo info);

    internal static void Request(IntPtr handle)
    {
        if (handle == IntPtr.Zero || handle == GetForegroundWindow()) return;
        const uint flashTaskbarOnly = 2;
        var info = new FlashInfo { Size = (uint)Marshal.SizeOf<FlashInfo>(), Window = handle, Flags = flashTaskbarOnly, Count = 3 };
        FlashWindowEx(ref info);
    }
}
