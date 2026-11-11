using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading.Tasks;
public static class RokoRuntimePipe {
    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern bool GetNamedPipeServerProcessId(IntPtr pipe, out uint pid);
    public static NamedPipeServerStream Server(string name) {
        var acl=new PipeSecurity();
        acl.SetAccessRuleProtection(true,false);
        acl.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid,null),PipeAccessRights.FullControl,AccessControlType.Deny));
        foreach(var sid in new[]{WindowsIdentity.GetCurrent().User,new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid,null),new SecurityIdentifier(WellKnownSidType.LocalSystemSid,null)})
            acl.AddAccessRule(new PipeAccessRule(sid,PipeAccessRights.FullControl,AccessControlType.Allow));
        return new NamedPipeServerStream(name,PipeDirection.InOut,1,PipeTransmissionMode.Byte,PipeOptions.Asynchronous,65536,65536,acl);
    }
    public static bool IsAdmin(NamedPipeServerStream pipe) {
        bool result=false;
        pipe.RunAsClient(()=> { using(var id=WindowsIdentity.GetCurrent()) result=id.IsSystem || new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator); });
        return result;
    }
    public static string ReadLine(Stream pipe, int timeout) {
        using(var output=new MemoryStream()) {
            byte[] b=new byte[65536];
            var timer=Stopwatch.StartNew();
            while(output.Length<64*1024*1024) {
                var read=pipe.ReadAsync(b,0,b.Length);
                int remaining=Math.Max(1,timeout-(int)timer.ElapsedMilliseconds);
                if(!read.Wait(remaining)) throw new TimeoutException("Runtime channel timed out.");
                if(read.Result==0) throw new IOException("Runtime channel closed.");
                int count=read.Result;
                if(b[count-1]==10) {
                    output.Write(b,0,count-1);
                    return Encoding.UTF8.GetString(output.ToArray());
                }
                output.Write(b,0,count);
            }
            throw new IOException("Runtime channel message too large.");
        }
    }
    public static void WriteLine(Stream pipe,string value) {
        byte[] bytes=Encoding.UTF8.GetBytes(value+"\n");
        if(!pipe.WriteAsync(bytes,0,bytes.Length).Wait(30000)) throw new TimeoutException("Runtime write timed out.");
    }
    // WSL parses its own options before forwarding Linux arguments. Quoting a
    // simple option such as "--list" makes WSL treat it as a Linux command.
    // Quote only arguments that need Windows argument escaping.
    public static string Quote(string value) {
        if(value.Length>0 && value.IndexOfAny(new[]{' ', '\t', '\r', '\n', '\v', '"'})<0) return value;
        var b=new StringBuilder("\""); int slash=0;
        foreach(char c in value) {
            if(c=='\\') { slash++; continue; }
            b.Append('\\',c=='"' ? slash*2+1 : slash); slash=0; b.Append(c);
        }
        b.Append('\\',slash*2); return b.Append('"').ToString();
    }
    public sealed class Result { public int code; public string stdout; public string stderr; }
    public static Result Run(string[] args,byte[] input,int timeout) {
        var quoted=Array.ConvertAll(args,Quote);
        var info=new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"System32","wsl.exe"),string.Join(" ",quoted)) {
            UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
            WorkingDirectory=Environment.GetFolderPath(Environment.SpecialFolder.UserProfile)
        };
        using(var p=Process.Start(info))
        using(var stdout=new MemoryStream())
        using(var stderr=new MemoryStream()) {
            var output=p.StandardOutput.BaseStream.CopyToAsync(stdout);
            var error=p.StandardError.BaseStream.CopyToAsync(stderr);
            var write=Task.Run(()=> { try { p.StandardInput.BaseStream.Write(input,0,input.Length); } finally { p.StandardInput.Close(); } });
            if(!p.WaitForExit(timeout)) { p.Kill(); throw new TimeoutException("WSL command timed out; inspect its state before retrying."); }
            if(!Task.WaitAll(new[]{output,error,write},30000)) throw new TimeoutException("WSL output did not close.");
            return new Result { code=p.ExitCode,stdout=Convert.ToBase64String(stdout.ToArray()),stderr=Convert.ToBase64String(stderr.ToArray()) };
        }
    }
}
