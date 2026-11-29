using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Microsoft.Win32;

namespace RokoRAG.Setup;

// File paths and the optional password exist only for the current import.
internal sealed record CertificateInput(string Certificate, string Key, string Trust, string Password, bool Pfx);

internal sealed class CertificateFields : StackPanel
{
    readonly ComboBox format;
    readonly TextBox certificate, key, trust;
    readonly PasswordBox password = new();

    internal CertificateFields(Window owner)
    {
        format = new ComboBox { ItemsSource = new[] { "PEM chain and private key", "PFX / PKCS #12" }, SelectedIndex = 0 };
        AddLabel("Certificate format", format);
        Children.Add(format);
        certificate = FileRow(owner, "Certificate chain or PFX", "Certificates|*.pem;*.crt;*.cer;*.pfx;*.p12|All files|*.*");
        key = FileRow(owner, "Private key", "Private key|*.pem;*.key|All files|*.*");
        trust = FileRow(owner, "Private CA bundle (optional)", "PEM certificates|*.pem;*.crt|All files|*.*");
        AddLabel("File password (optional)", password);
        Children.Add(password);
        format.SelectionChanged += (_, _) => key.IsEnabled = format.SelectedIndex == 0;
    }

    internal CertificateInput Read()
    {
        bool pfx = format.SelectedIndex == 1;
        if (string.IsNullOrWhiteSpace(certificate.Text) || (!pfx && string.IsNullOrWhiteSpace(key.Text)))
            throw new InvalidOperationException("Choose the certificate and its private key, or choose a PFX.");
        return new(certificate.Text.Trim(), pfx ? "" : key.Text.Trim(), trust.Text.Trim(), password.Password, pfx);
    }

    internal void ClearPassword() => password.Clear();

    void AddLabel(string title, Control control)
    {
        var label = new Label { Content = title, Target = control };
        AutomationProperties.SetLabeledBy(control, label);
        Children.Add(label);
    }

    TextBox FileRow(Window owner, string title, string filter)
    {
        var row = new DockPanel();
        var input = new TextBox();
        var browse = new Button { Content = "Browse…", Margin = new Thickness(6, 0, 0, 0) };
        DockPanel.SetDock(browse, Dock.Right);
        row.Children.Add(browse);
        row.Children.Add(input);
        AddLabel(title, input);
        Children.Add(row);
        input.IsEnabledChanged += (_, _) => browse.IsEnabled = input.IsEnabled;
        browse.Click += (_, _) =>
        {
            var dialog = new OpenFileDialog { Filter = filter, CheckFileExists = true, Title = title };
            if (dialog.ShowDialog(owner) == true) input.Text = dialog.FileName;
            browse.Focus();
        };
        return input;
    }
}
