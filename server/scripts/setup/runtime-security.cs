// Windows setup helpers. Passwords are passed in memory, never through command lines.
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;
public static class RokoRuntimeSecurity {
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetNamedPipeServerProcessId(Microsoft.Win32.SafeHandles.SafePipeHandle pipe, out uint pid);

    // Talk directly to the verified SCM process. Running a different release's
    // host as administrator would also load that release's dependencies.
    public static string NativeCleanupRequest(int pid, string path, string operation) {
        if (operation != "status" && operation != "remove-installation-secrets")
            throw new ArgumentException("Unknown cleanup operation.");
        using (var process = System.Diagnostics.Process.GetProcessById(pid))
        using (var pipe = new System.IO.Pipes.NamedPipeClientStream(".", "RokoRAG.Agent.Registration." + pid,
            System.IO.Pipes.PipeDirection.InOut, System.IO.Pipes.PipeOptions.Asynchronous,
            System.Security.Principal.TokenImpersonationLevel.Identification)) {
            var handle = process.Handle; // Pin the process identity across connection and reply.
            if (!String.Equals(process.MainModule.FileName, path, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Unexpected Native process path for " + path);
            pipe.Connect(35000);
            uint server;
            if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out server) || server != pid || process.HasExited)
                throw new InvalidOperationException("Native registration pipe ownership changed.");
            var request = Encoding.UTF8.GetBytes("{\"operation\":\"" + operation + "\"}\n");
            pipe.Write(request, 0, request.Length);
            // Match the registration client's deadline and one-MiB response limit.
            var timer = System.Diagnostics.Stopwatch.StartNew();
            var buffer = new byte[4096];
            using (var data = new System.IO.MemoryStream()) {
                while (data.Length <= 1024 * 1024) {
                    var read = pipe.ReadAsync(buffer, 0, buffer.Length);
                    if (!read.Wait(Math.Max(0, 35000 - (int)timer.ElapsedMilliseconds)))
                        throw new TimeoutException("Timed out waiting for Native " + operation);
                    int size = read.Result;
                    if (size == 0 || process.HasExited) break;
                    data.Write(buffer, 0, size);
                    if (buffer[size-1] == 10 && data.Length <= 1024 * 1024)
                        return Encoding.UTF8.GetString(data.ToArray());
                }
            }
            throw new InvalidOperationException("Incomplete Native registration response.");
        }
    }
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool LogonUser(string user, string domain, IntPtr password, int type, int provider, out IntPtr token);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("userenv.dll", CharSet=CharSet.Unicode)]
    static extern int CreateProfile(string sid, string user, StringBuilder path, uint size);
    [StructLayout(LayoutKind.Sequential)] struct Attributes {
        public uint Length; public IntPtr Root, Name; public uint Flags; public IntPtr Security, Quality;
    }
    [StructLayout(LayoutKind.Sequential)] struct LsaString {
        public ushort Length, MaximumLength; public IntPtr Buffer;
    }
    [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr system, ref Attributes attr, uint access, out IntPtr policy);
    [DllImport("advapi32.dll")] static extern uint LsaAddAccountRights(IntPtr policy, byte[] sid, LsaString[] rights, uint count);
    [DllImport("advapi32.dll")] static extern uint LsaEnumerateAccountRights(IntPtr policy, byte[] sid, out IntPtr list, out uint count);
    [DllImport("advapi32.dll")] static extern uint LsaRemoveAccountRights(IntPtr policy, byte[] sid, byte all, LsaString[] rights, uint count);
    [DllImport("advapi32.dll")] static extern uint LsaFreeMemory(IntPtr buffer);
    [DllImport("advapi32.dll")] static extern uint LsaNtStatusToWinError(uint status);
    [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr policy);
    public static void Validate(string user, string domain, SecureString password) {
        IntPtr text = Marshal.SecureStringToGlobalAllocUnicode(password), token = IntPtr.Zero;
        try {
            if (!LogonUser(user, domain, text, 3, 0, out token)) throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally {
            if (token != IntPtr.Zero) CloseHandle(token);
            Marshal.ZeroFreeGlobalAllocUnicode(text);
        }
    }
    public static string EnsureProfile(string sid, string user) {
        var path = new StringBuilder(32768);
        int result = CreateProfile(sid, user, path, (uint)path.Capacity);
        if (result < 0 && result != unchecked((int)0x800700B7)) Marshal.ThrowExceptionForHR(result);
        return path.ToString();
    }
    public static void GrantRight(byte[] sid, string right) {
        ChangeRight(sid, right, false);
    }
    public static void RemoveRight(byte[] sid, string right) {
        if (HasRight(sid, right)) ChangeRight(sid, right, true);
    }
    public static bool HasRight(byte[] sid, string right) {
        var attr = new Attributes(); attr.Length = (uint)Marshal.SizeOf(attr);
        IntPtr policy, list; uint count;
        uint status = LsaOpenPolicy(IntPtr.Zero, ref attr, 0x800, out policy);
        if (status != 0) throw new Win32Exception((int)LsaNtStatusToWinError(status));
        try {
            status = LsaEnumerateAccountRights(policy, sid, out list, out count);
            if (status == 0xc0000034) return false; // SID has no policy entry.
            if (status != 0) throw new Win32Exception((int)LsaNtStatusToWinError(status));
            try {
                for (int i = 0; i < count; i++) {
                    var s = (LsaString)Marshal.PtrToStructure(IntPtr.Add(list, i * Marshal.SizeOf(typeof(LsaString))), typeof(LsaString));
                    if (String.Equals(Marshal.PtrToStringUni(s.Buffer, s.Length / 2), right, StringComparison.OrdinalIgnoreCase)) return true;
                }
                return false;
            } finally { LsaFreeMemory(list); }
        } finally { LsaClose(policy); }
    }
    static void ChangeRight(byte[] sid, string right, bool remove) {
        var attr = new Attributes(); attr.Length = (uint)Marshal.SizeOf(attr);
        IntPtr policy;
        uint status = LsaOpenPolicy(IntPtr.Zero, ref attr, 0x00000810, out policy);
        if (status != 0) throw new Win32Exception((int)LsaNtStatusToWinError(status));
        var value = new LsaString { Buffer=Marshal.StringToHGlobalUni(right),
            Length=(ushort)(right.Length*2), MaximumLength=(ushort)((right.Length+1)*2) };
        try {
            status=remove ? LsaRemoveAccountRights(policy, sid, 0, new[]{value}, 1)
                          : LsaAddAccountRights(policy, sid, new[]{value}, 1);
            if(status!=0) throw new Win32Exception((int)LsaNtStatusToWinError(status));
        } finally { Marshal.FreeHGlobal(value.Buffer); LsaClose(policy); }
    }
}
