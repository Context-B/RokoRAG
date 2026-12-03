# Run with Windows PowerShell on an interactive test desktop with Setup closed.
# Exercise the inbox .NET Framework recovery form and its real Explorer handoff.
# Stop at the first install/upgrade choice so this check never applies packages.
param(
    [Parameter(Mandatory)][string]$Bootstrapper,
    [Parameter(Mandatory, ParameterSetName='Handoff')][string]$Bundle,
    [Parameter(Mandatory, ParameterSetName='Labels')][switch]$LabelsOnly
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, UIAutomationClient, UIAutomationTypes
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path $Bootstrapper).Path)
$formType = $assembly.GetType('RokoRAG.Bootstrap.MaintenanceWindow', $true)
if (!$LabelsOnly) { $bundlePath = (Resolve-Path $Bundle).Path }
if (!$LabelsOnly -and (Get-Process 'RokoRAG.Setup','RokoRAG.Bootstrapper' -ErrorAction SilentlyContinue | Where-Object MainWindowHandle -ne 0)) {
    throw 'Close the existing Setup window before running this interactive check.'
}

foreach ($fail in @($true, $false)) {
    if ($LabelsOnly -and !$fail) { return }
    $form = [Activator]::CreateInstance($formType, $true)
    $timer = New-Object Windows.Forms.Timer
    $timer.Interval = 100
    $state = @{ Clicked = $false; Error = $null }
    $until = [DateTime]::UtcNow.AddSeconds(40)
    $timer.Add_Tick({
        try {
            if ([DateTime]::UtcNow -gt $until) { throw 'Recovery did not finish within its timeout.' }
            $ui = [Windows.Automation.AutomationElement]::FromHandle($form.Handle)
            $labels = $ui.FindAll('Descendants', [Windows.Automation.Condition]::TrueCondition).Current.Name
            if ($LabelsOnly) {
                $form.Size = $form.MinimumSize
                $button = $form.ActiveControl
                if ($button -is [Windows.Forms.Button]) {
                    $bounds = $button.RectangleToScreen($button.ClientRectangle)
                    if (!$form.RectangleToScreen($form.ClientRectangle).Contains($bounds) -or
                        $button.Width -lt $button.GetPreferredSize([Drawing.Size]::Empty).Width) {
                        throw "Recovery button is clipped: $($button.Text)"
                    }
                }
            }
            if (!$state.Clicked) {
                if (!($labels -match 'opened as administrator') -or $labels -notcontains 'Reopen without administrator privileges' -or $labels -contains 'Advanced Setup') {
                    throw 'The first recovery screen must explain elevation before offering install choices.'
                }
                $state.Clicked = $true
                $form.ActiveControl.PerformClick()
            } elseif ($labels -contains 'Retry without administrator privileges') {
                if (!$fail -or !($labels -match 'File Explorer')) { throw "Unexpected recovery failure: $labels" }
                $form.Close()
            }
        } catch {
            $state.Error = $_
            $form.Close()
        }
    })
    try {
        $source = if ($fail) { Join-Path $env:TEMP ([guid]::NewGuid().ToString() + '.exe') } else { $bundlePath }
        $timer.Start()
        $opened = $formType.GetMethod('RecoverDesktopLaunch', [Reflection.BindingFlags]'NonPublic,Instance').Invoke($form, [string[]]@($source, ''))
        if ($state.Error) { throw $state.Error }
        if ($opened -eq $fail) { throw 'Recovery reported an incorrect handoff result.' }
    } finally {
        $timer.Dispose()
        $form.Dispose()
    }
}

# Only dismiss the new bootstrapper after observing its first choice screen.
$until = [DateTime]::UtcNow.AddSeconds(15)
do {
    $process = Get-Process 'RokoRAG.Bootstrapper' -ErrorAction SilentlyContinue | Where-Object MainWindowHandle -ne 0
    if ($process) {
        $ui = [Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)
        $labels = $ui.FindAll('Descendants', [Windows.Automation.Condition]::TrueCondition).Current.Name
        if ($labels -contains 'Install' -or $labels -contains 'Advanced Setup' -or $labels -contains 'Repair') {
            $null = $process.CloseMainWindow()
            Write-Output "Desktop handoff reached the packaged installer's choices: $($labels -join ' ')"
            return
        }
    }
    Start-Sleep -Milliseconds 200
} while ([DateTime]::UtcNow -lt $until)
throw 'The replacement bundle never presented its install or maintenance choices.'
