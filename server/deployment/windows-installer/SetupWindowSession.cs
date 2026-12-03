using System;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Threading;

namespace RokoRAG.Setup;

// One UI owner per role and sign-in session. Both the bootstrapper and the
// wizard use the Setup role. The registered window message only requests focus.
internal sealed class SetupWindowSession : IDisposable
{
    readonly Mutex mutex;
    readonly string key;
    readonly bool control;
    IntPtr window;
    internal bool OwnsWindow { get; }

    internal static uint ActivateMessage { get; } = RegisterWindowMessage("ContextB.RokoRAG.ShowWindow");

    internal SetupWindowSession(bool control)
    {
        this.control = control;
        key = Key(control);
        mutex = new Mutex(false, @"Local\" + key);
        try { OwnsWindow = mutex.WaitOne(0); }
        catch (AbandonedMutexException) { OwnsWindow = true; }
    }

    static string Key(bool control)
    {
        using var identity = WindowsIdentity.GetCurrent();
        return $"ContextB.RokoRAG.{identity.User!.Value}.{(control ? "Control" : "Setup")}";
    }

    internal void Publish(IntPtr handle)
    {
        if (!OwnsWindow || handle == IntPtr.Zero || !SetProp(handle, key, new IntPtr(1)))
            throw new InvalidOperationException("Windows could not register the RokoRAG window.");
        window = handle;
    }

    internal static IntPtr FindVisible(string key)
    {
        IntPtr existing = IntPtr.Zero;
        EnumWindows((handle, _) =>
        {
            if (GetProp(handle, key) == IntPtr.Zero || !IsWindowVisible(handle)) return true;
            existing = handle;
            return false;
        }, IntPtr.Zero);
        return existing;
    }

    internal static bool ActivateExisting(bool control, bool returnToControl = false)
    {
        IntPtr existing = FindVisible(Key(control));
        if (existing == IntPtr.Zero || !PostMessage(existing, ActivateMessage, returnToControl ? new IntPtr(1) : IntPtr.Zero, IntPtr.Zero))
            return false;
        SetForegroundWindow(existing);
        return true;
    }

    internal void ActivateWhenReady(bool returnToControl)
    {
        // A second launch may arrive while the first is still building its UI.
        for (int attempt = 0; attempt < 40; attempt++)
        {
            if (ActivateExisting(control, returnToControl)) return;
            Thread.Sleep(100);
        }
    }

    public void Dispose()
    {
        if (window != IntPtr.Zero) RemoveProp(window, key);
        if (OwnsWindow) mutex.ReleaseMutex();
        mutex.Dispose();
    }

    delegate bool EnumWindow(IntPtr window, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindow callback, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern uint RegisterWindowMessage(string message);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool SetProp(IntPtr window, string name, IntPtr value);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr GetProp(IntPtr window, string name);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr RemoveProp(IntPtr window, string name);
}
