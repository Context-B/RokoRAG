using System.IO;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Security.Authentication;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;

namespace RokoRAG.Setup;

// Control owns installation discovery. The elevated helper performs each Keycloak mutation.
internal sealed class SignInRecovery : Window
{
    readonly MachineBroker broker;
    readonly StackPanel fields = new() { Margin = new Thickness(20) };
    readonly TextBox username = new();
    readonly ComboBox mode = new() { ItemsSource = new[] { "I lost my authenticator", "I forgot my password", "I lost both" } };
    readonly ComboBox devices = new();
    readonly PasswordBox password = new(), repeat = new();
    readonly TextBlock feedback = new() { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0,12,0,8) };
    readonly Button next = new() { Content = "Find account", IsDefault = true };
    readonly List<(string Id, string Label)> factors = [];
    JsonObject? account, pending;
    bool running, completed;
    string Mode => mode.SelectedIndex switch { 0 => "otp", 1 => "password", _ => "both" };

    internal static async Task Connect(MachineBroker broker)
    {
        var origin = SetupInstallation.ConsoleUri();
        var path = Path.Combine(SetupInstallation.Open().State, "identity-maintenance", "state.json");
        if (!File.Exists(path)) throw new InvalidOperationException("The installation maintenance credential is missing. Check identity maintenance before recovery.");
        var state = JsonNode.Parse(File.ReadAllText(path));
        if (state?["active"] is not JsonObject credential || (bool?)state["revoked"] == true)
            throw new InvalidOperationException("The installation maintenance credential is unavailable or revoked.");
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20));
        using var socket = new TcpClient();
        string certificate;
        try
        {
            await socket.ConnectAsync(IPAddress.Loopback, origin.Port, timeout.Token);
            using var tls = new SslStream(socket.GetStream());
            await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions { TargetHost = origin.Host }, timeout.Token);
            certificate = tls.RemoteCertificate!.GetCertHashString(HashAlgorithmName.SHA256);
        }
        catch (AuthenticationException)
        { throw new InvalidOperationException("Windows could not verify the Console certificate. Check its hostname, expiry and trust before recovery."); }
        catch (Exception error) when (error is IOException or SocketException or OperationCanceledException)
        { throw new InvalidOperationException("The local Console endpoint is unavailable. Start RokoRAG and wait for Running before recovery."); }
        await Task.Run(() => broker.Run(new { origin = origin.AbsoluteUri, credential, certificate }));
    }

    internal SignInRecovery(MachineBroker broker)
    {
        this.broker = broker;
        Title = "Recover administrator sign-in";
        Width = 500;
        SizeToContent = SizeToContent.Height;
        MaxHeight = SystemParameters.WorkArea.Height;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        Content = new ScrollViewer { Content = fields, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        Closing += (_, e) => e.Cancel = running;
        mode.SelectionChanged += (_, _) => { if (account != null) Draw(); };
        next.Click += async (_, _) => await Advance();
        Draw();
        Loaded += (_, _) => username.Focus();
    }

    void Field(string label, Control input)
    {
        fields.Children.Add(new Label { Content = label, Target = input });
        fields.Children.Add(input);
    }

    void Draw()
    {
        fields.Children.Clear();
        Field("RokoRAG administrator username", username);
        if (account != null && !completed)
        {
            Field("What do you need to recover?", mode);
            if (Mode != "password") Field("Lost authenticator", devices);
            if (Mode != "otp" && (bool?)pending?["passwordSet"] != true)
            {
                Field("Temporary password", password);
                Field("Confirm temporary password", repeat);
            }
        }
        fields.Children.Add(feedback);
        fields.Children.Add(next);
    }

    async Task Advance()
    {
        if (completed) { DialogResult = true; return; }
        if (running) return;
        running = true;
        fields.IsEnabled = false;
        try
        {
            string name = username.Text.Trim();
            if (name.Length == 0) throw new InvalidOperationException("Enter your RokoRAG username.");
            if (account == null)
            {
                var found = (await Task.Run(() => broker.Run(new { operation = "lookup", username = name }))).AsObject();
                pending = found["pending"] as JsonObject;
                foreach (var item in found["factors"]!.AsArray())
                {
                    string id = (string)item!["id"]!;
                    var label = (string?)item["label"];
                    factors.Add((id, $"{(string.IsNullOrWhiteSpace(label) ? "Authenticator" : label)} ({id})"));
                }
                devices.ItemsSource = factors.Select(x => x.Label).ToList();
                string? original = (string?)pending?["factor"];
                if (original != null && !factors.Any(f => f.Id == original))
                {
                    factors.Add((original, "Previously selected authenticator"));
                    devices.ItemsSource = factors.Select(x => x.Label).ToList();
                }
                devices.SelectedIndex = original != null ? factors.FindIndex(f => f.Id == original) : factors.Count == 1 ? 0 : -1;
                mode.SelectedIndex = (string?)pending?["mode"] switch { "password" => 1, "both" => 2, "otp" => 0, _ => factors.Count > 0 ? 0 : 1 };
                mode.IsEnabled = devices.IsEnabled = pending == null;
                username.IsReadOnly = true;
                account = found;
                next.Content = "Review recovery…";
                feedback.Text = "";
                if (pending != null)
                    feedback.Text = (bool?)pending["passwordSet"] == true ?
                        "The temporary password was set. Resume the remaining steps." :
                        "Resume the previous recovery. If the password outcome was uncertain, enter a new temporary password.";
                else if (found["lastCompleted"]?.GetValue<DateTimeOffset>() is DateTimeOffset last)
                    feedback.Text = $"Previous recovery completed {last.LocalDateTime:g}.";
                Draw();
                return;
            }
            string? factor = Mode == "password" || devices.SelectedIndex < 0 ? null : factors[devices.SelectedIndex].Id;
            if (Mode != "password" && factor == null) throw new InvalidOperationException("Select the lost authenticator.");
            if (Mode != "otp" && (bool?)pending?["passwordSet"] != true &&
                (password.Password.Length == 0 || password.Password != repeat.Password))
                throw new InvalidOperationException("Enter and confirm the same temporary password.");
            string changes = Mode switch { "otp" => "Replace the selected authenticator", "password" => "Set a temporary password",
                _ => "Set a temporary password and replace the selected authenticator" };
            if (MessageBox.Show(this, $"{changes} for {name}?" + (factor == null ? "" : $"\n\n{devices.SelectedItem}"),
                "Confirm administrator recovery", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes) return;
            var request = new { operation = "apply", username = name, mode = Mode, factor, password = Mode == "otp" ? null : password.Password };
            await Task.Run(() => broker.Run(request));
            password.Clear(); repeat.Clear();
            completed = true;
            next.Content = "Open Console";
            feedback.Text = Mode switch {
                "otp" => "Sign in with your existing password and enroll your replacement authenticator.",
                "password" => "Sign in with the temporary password and your existing authenticator, then choose a permanent password.",
                _ => "Sign in with the temporary password, choose a permanent password, and enroll your replacement authenticator." };
            Draw();
        }
        catch (Exception error) { feedback.Text = error.Message; }
        finally { fields.IsEnabled = true; running = false; }
    }
}
