// Windows setup helpers. Passwords are passed in memory, never through command lines.
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;
public static class RokoRuntimeSecurity {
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
