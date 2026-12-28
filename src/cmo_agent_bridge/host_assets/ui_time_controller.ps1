param(
    [Parameter(Mandatory = $true)]
    [ValidateRange(1, [int]::MaxValue)]
    [int]$ProcessId,

    [Parameter(Mandatory = $true)]
    [string]$ExpectedExecutable,

    [Parameter(Mandatory = $true)]
    [ValidateRange(0, [long]::MaxValue)]
    [long]$ExpectedCreateTimeUnixMs,

    [Parameter(Mandatory = $true)]
    [ValidateSet("get", "pause", "resume", "set-rate", "play-1x", "acknowledge-dialog")]
    [string]$Action,

    [ValidatePattern('^[0-9a-f]{64}$')]
    [string]$DialogId,

    [ValidateRange(-1, 5)]
    [int]$RateCode = -1,

    [string]$TraceId = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$script:FailureCode = "HOST_ERROR"
$script:FailureDetails = [ordered]@{}
$script:RunningTransitionAttempted = $false
$script:SafetyPauseRequired = $false
$script:ActionStatus = "not_attempted"
$script:Phase = "helper_start"
$script:Clock = [Diagnostics.Stopwatch]::StartNew()

function Write-Phase {
    param([Parameter(Mandatory = $true)][string]$Name)

    $script:Phase = $Name
    if ($TraceId) {
        $record = [ordered]@{
            trace_id = $TraceId
            phase = $Name
            elapsed_seconds = $script:Clock.Elapsed.TotalSeconds
            action_status = $script:ActionStatus
        }
        [Console]::Error.WriteLine("CMO_UI_TIME_TRACE " + ($record | ConvertTo-Json -Compress))
        [Console]::Error.Flush()
    }
}

function Write-JsonResult {
    param(
        [Parameter(Mandatory = $true)]
        [object]$Value
    )

    [Console]::Out.Write(($Value | ConvertTo-Json -Compress -Depth 8))
}

function Throw-UiFailure {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Code,

        [Parameter(Mandatory = $true)]
        [string]$Message,

        [hashtable]$Details = @{}
    )

    $script:FailureCode = $Code
    $script:FailureDetails = [ordered]@{}
    foreach ($key in $Details.Keys) {
        $script:FailureDetails[$key] = $Details[$key]
    }
    throw [InvalidOperationException]::new($Message)
}

try {
    Write-Phase "load_automation"
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    Add-Type @"
using System;
using System.Runtime.InteropServices;

// Query image and start time through the same read-only handle when .Path
// or .StartTime is unavailable to a non-elevated PowerShell process.
public sealed class CmoProcessIdentity
{
    public string Executable;
    public long StartMs;

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, int pid);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool QueryFullProcessImageName(
        IntPtr handle, uint flags, System.Text.StringBuilder name, ref uint size);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetProcessTimes(
        IntPtr handle, out long created, out long exited, out long kernel, out long user);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    public static CmoProcessIdentity Read(int pid)
    {
        const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
        IntPtr handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
        if (handle == IntPtr.Zero) throw new System.ComponentModel.Win32Exception();
        try
        {
            var path = new System.Text.StringBuilder(32768);
            uint size = (uint)path.Capacity;
            long created, exited, kernel, user;
            if (!QueryFullProcessImageName(handle, 0, path, ref size) ||
                !GetProcessTimes(handle, out created, out exited, out kernel, out user))
                throw new System.ComponentModel.Win32Exception();
            return new CmoProcessIdentity {
                Executable = path.ToString(),
                StartMs = new DateTimeOffset(DateTime.FromFileTimeUtc(created)).ToUnixTimeMilliseconds()
            };
        }
        finally { CloseHandle(handle); }
    }
}

public static class CmoForegroundWindow
{
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool IsWindow(IntPtr windowHandle);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetForegroundWindow(IntPtr windowHandle);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint GetWindowThreadProcessId(
        IntPtr windowHandle,
        out uint processId
    );

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool AttachThreadInput(
        uint attachThreadId,
        uint attachToThreadId,
        [MarshalAs(UnmanagedType.Bool)] bool attach
    );

    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();

    public static uint GetWindowProcessId(IntPtr windowHandle)
    {
        uint processId;
        return GetWindowThreadProcessId(windowHandle, out processId) == 0 ? 0 : processId;
    }

    public static uint GetWindowThreadId(IntPtr windowHandle)
    {
        uint processId;
        return GetWindowThreadProcessId(windowHandle, out processId);
    }

    public static bool IsWindowOwnedByProcess(IntPtr windowHandle, uint processId)
    {
        return windowHandle != IntPtr.Zero &&
            IsWindow(windowHandle) &&
            GetWindowProcessId(windowHandle) == processId;
    }

    private delegate bool EnumProc(IntPtr hwnd, IntPtr param);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool EnumWindows(EnumProc callback, IntPtr param);

    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr hwnd);

    // Filter by PID before asking UI Automation about any window.
    public static IntPtr[] VisibleWindows(uint processId)
    {
        var handles = new System.Collections.Generic.List<IntPtr>();
        if (!EnumWindows(delegate(IntPtr hwnd, IntPtr param) {
            if (IsWindowVisible(hwnd) && GetWindowProcessId(hwnd) == processId)
                handles.Add(hwnd);
            return true;
        }, IntPtr.Zero))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        return handles.ToArray();
    }

    public static bool TrySetForegroundWindowFromProcess(
        IntPtr targetWindow,
        uint expectedForegroundProcessId
    )
    {
        IntPtr currentForeground = GetForegroundWindow();
        if (!IsWindowOwnedByProcess(currentForeground, expectedForegroundProcessId))
        {
            return false;
        }
        return SetForegroundWindow(targetWindow);
    }
}
"@
}
catch {
    Write-JsonResult ([ordered]@{
        ok = $false
        code = "UI_AUTOMATION_UNAVAILABLE"
        message = $_.Exception.Message
        details = [ordered]@{}
    })
    exit 1
}

function Get-CmoProcessIdentity {
    param([Diagnostics.Process]$Process)

    try {
        $image = [string]$Process.Path
        if (-not [string]::IsNullOrWhiteSpace($image) -and [IO.Path]::IsPathRooted($image)) {
            return @{
                Executable = [IO.Path]::GetFullPath($image)
                StartMs = ([DateTimeOffset]::new($Process.StartTime.ToUniversalTime())).ToUnixTimeMilliseconds()
            }
        }
    }
    catch {
        # Some Windows installations do not expose MainModule to this helper.
    }
    try {
        $identity = [CmoProcessIdentity]::Read($Process.Id)
        if ([string]::IsNullOrWhiteSpace($identity.Executable) -or
            -not [IO.Path]::IsPathRooted($identity.Executable)) {
            throw 'Windows returned an empty or relative process image.'
        }
        $identity.Executable = [IO.Path]::GetFullPath($identity.Executable)
        return $identity
    }
    catch {
        Throw-UiFailure -Code "PROCESS_IDENTITY_UNAVAILABLE" `
            -Message "Cannot verify the CMO process image and start time. Check access and whether CMO and the bridge run at different privilege levels." `
            -Details @{ pid = $Process.Id; reason = $_.Exception.GetBaseException().Message }
    }
}

function Assert-ProcessIdentity {
    $matches = @(Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
    if ($matches.Count -ne 1) {
        Throw-UiFailure `
            -Code "PROCESS_IDENTITY_MISMATCH" `
            -Message "The selected CMO process no longer exists." `
            -Details @{ pid = $ProcessId; count = $matches.Count }
    }

    [Diagnostics.Process]$process = $matches[0]
    $process.Refresh()
    $expectedPath = [IO.Path]::GetFullPath($ExpectedExecutable)
    $observed = Get-CmoProcessIdentity -Process $process
    $actualPath = $observed.Executable
    $samePath = [string]::Equals($actualPath, $expectedPath, [StringComparison]::OrdinalIgnoreCase)
    $actualStartMs = $observed.StartMs
    if (-not $samePath -or $actualStartMs -ne $ExpectedCreateTimeUnixMs) {
        Throw-UiFailure `
            -Code "PROCESS_IDENTITY_MISMATCH" `
            -Message "The selected PID does not match the expected CMO process identity." `
            -Details @{
                pid = $ProcessId
                expected_executable = $expectedPath
                observed_executable = $actualPath
                expected_create_time_unix_ms = $ExpectedCreateTimeUnixMs
                observed_create_time_unix_ms = $actualStartMs
            }
    }
    return $process
}

function Get-TimeControlRoot {
    param([Parameter(Mandatory = $true)]$Root)

    # Searching every descendant of a busy map for each button can take seconds.
    # Use a sibling pair to locate the time strip, not window text or screen layout.
    Write-Phase "locate_time_controls"
    $id = [Windows.Automation.AutomationElement]::AutomationIdProperty
    $combo = [Windows.Automation.PropertyCondition]::new($id, "TimeComboBox")
    $anchor = $Root.FindFirst([Windows.Automation.TreeScope]::Descendants, $combo)
    if ($null -ne $anchor) {
        $parent = [Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($anchor)
        if ($null -ne $parent -and
            $parent.Current.ProcessId -eq $ProcessId -and
            -not [Windows.Automation.Automation]::Compare($Root, $parent)) {
            $one = [Windows.Automation.PropertyCondition]::new($id, "PlayButtonAt1Time")
            if ($null -ne $parent.FindFirst([Windows.Automation.TreeScope]::Children, $one)) {
                Write-Phase "time_controls_scoped"
                return $parent
            }
        }
    }
    # Other UI layouts retain the full search and the same uniqueness checks.
    Write-Phase "time_controls_full"
    return $Root
}

function Get-UniqueControl {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [Parameter(Mandatory = $true)]
        [string]$AutomationId,

        [Parameter(Mandatory = $true)]
        [Windows.Automation.ControlType]$ControlType
    )

    $condition = New-Object Windows.Automation.PropertyCondition(
        [Windows.Automation.AutomationElement]::AutomationIdProperty,
        $AutomationId
    )
    Write-Phase ("find_control:" + $AutomationId)
    $matches = $Root.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
    if ($matches.Count -ne 1) {
        Throw-UiFailure `
            -Code "CONTROL_AMBIGUOUS" `
            -Message "CMO did not expose exactly one required UI Automation control." `
            -Details @{ automation_id = $AutomationId; count = $matches.Count }
    }

    [Windows.Automation.AutomationElement]$element = $matches.Item(0)
    if (
        $element.Current.ProcessId -ne $ProcessId -or
        $element.Current.ControlType -ne $ControlType -or
        -not $element.Current.IsEnabled
    ) {
        Throw-UiFailure `
            -Code "CONTROL_INVALID" `
            -Message "The required CMO UI Automation control has an invalid identity or state." `
            -Details @{
                automation_id = $AutomationId
                observed_process_id = $element.Current.ProcessId
                observed_control_type = $element.Current.ControlType.ProgrammaticName
                is_enabled = $element.Current.IsEnabled
            }
    }
    return $element
}

function Get-RunControl {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [ValidateRange(1, 20)]
        [int]$RetryCount = 20
    )

    $playCondition = New-Object Windows.Automation.PropertyCondition(
        [Windows.Automation.AutomationElement]::AutomationIdProperty,
        "PlayButton"
    )
    $pauseCondition = New-Object Windows.Automation.PropertyCondition(
        [Windows.Automation.AutomationElement]::AutomationIdProperty,
        "PauseButton"
    )
    $condition = [Windows.Automation.OrCondition]::new(
        [Windows.Automation.Condition[]]@($playCondition, $pauseCondition)
    )
    $lastCount = 0
    for ($attempt = 0; $attempt -lt $RetryCount; $attempt++) {
        Write-Phase "find_run_control"
        $matches = $Root.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
        $lastCount = $matches.Count
        if ($matches.Count -eq 1) {
            [Windows.Automation.AutomationElement]$element = $matches.Item(0)
            if (
                $element.Current.ProcessId -ne $ProcessId -or
                $element.Current.ControlType -ne [Windows.Automation.ControlType]::Button -or
                -not $element.Current.IsEnabled
            ) {
                Throw-UiFailure `
                    -Code "CONTROL_INVALID" `
                    -Message "CMO's run-state control has an invalid identity or state." `
                    -Details @{
                        automation_id = [string]$element.Current.AutomationId
                        observed_process_id = $element.Current.ProcessId
                        observed_control_type = $element.Current.ControlType.ProgrammaticName
                        is_enabled = $element.Current.IsEnabled
                    }
            }
            return $element
        }
        if ($attempt -lt ($RetryCount - 1)) {
            Start-Sleep -Milliseconds 50
        }
    }
    Throw-UiFailure `
        -Code "CONTROL_AMBIGUOUS" `
        -Message "CMO did not expose a run-state control after its UI transition settled." `
        -Details @{
            automation_ids = @("PlayButton", "PauseButton")
            count = $lastCount
        }
}

function Import-DialogReader {
    if ('CmoDialog' -as [type]) { return }
    Add-Type -AssemblyName WindowsBase
    Add-Type -AssemblyName Accessibility
    Add-Type -Path (Join-Path $PSScriptRoot 'CmoDialog.cs') -ReferencedAssemblies @(
        'System.dll'
        [Windows.Automation.AutomationElement].Assembly.Location
        [Windows.Automation.AutomationElementIdentifiers].Assembly.Location
        [Windows.Rect].Assembly.Location
        [Accessibility.IAccessible].Assembly.Location
    )
}

function Read-CmoDialog {
    Write-Phase "inspect_dialog"
    try {
        Import-DialogReader
        return [CmoDialog]::Inspect($ProcessId, $ExpectedCreateTimeUnixMs)
    }
    catch {
        # Do not discard a verified pause or treat an unreadable notice as no notice.
        return @{
            type = "unknown"; title = "CMO dialog inspection unavailable"; id = $null
            text = $null; allowed_action = $null; message_count = 0
        }
    }
}

function Get-CmoTopLevelWindows {
    foreach ($handle in [CmoForegroundWindow]::VisibleWindows($ProcessId)) {
        try {
            $root = [Windows.Automation.AutomationElement]::FromHandle($handle)
            if ($null -ne $root) {
                $info = $root.Current
                @{
                    handle = $handle; root = $root
                    pid = $info.ProcessId; automation_id = $info.AutomationId
                    type = $info.ControlType; native_handle = $info.NativeWindowHandle
                    framework = $info.FrameworkId
                }
            }
        }
        catch {
            # A tooltip or combo popup can disappear between enumeration and UIA.
            if ([CmoForegroundWindow]::IsWindowOwnedByProcess($handle, $ProcessId)) { throw }
        }
    }
}

function Resolve-CmoMainWindow {
    param([IntPtr]$ExpectedHandle = [IntPtr]::Zero)

    # Windows can designate a transient CMO popup as the process's main HWND.
    # Do not filter on IsEnabled: a disabled main form signals a modal dialog.
    Write-Phase "window_context"
    $windows = @(Get-CmoTopLevelWindows)
    $forms = @($windows | Where-Object {
        $_.pid -eq $ProcessId -and
        $_.type -eq [Windows.Automation.ControlType]::Window -and
        $_.native_handle -eq $_.handle.ToInt64()
    })
    $main = @($forms | Where-Object { $_.automation_id -ceq "MainForm" })
    if ($main.Count -eq 0) {
        # The .NET UIA provider can expose WinForms with a blank AutomationId.
        # When several are open, only consider the form hosting the time combo.
        $main = @($forms | Where-Object { !$_.automation_id -and $_.framework -eq "WinForm" })
        if ($main.Count -gt 1) {
            $condition = [Windows.Automation.PropertyCondition]::new(
                [Windows.Automation.AutomationElement]::AutomationIdProperty, "TimeComboBox"
            )
            $main = @($main | Where-Object {
                $null -ne $_.root.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
            })
        }
    }
    if ($main.Count -ne 1) {
        $code = if ($main.Count -eq 0) { "WINDOW_NOT_FOUND" } else { "WINDOW_AMBIGUOUS" }
        Throw-UiFailure -Code $code `
            -Message "The selected CMO process did not expose exactly one visible MainForm." `
            -Details @{
                pid = $ProcessId; window_count = $windows.Count; main_form_count = $main.Count
                windows = @($windows | ForEach-Object {
                    @{ handle = $_.handle.ToInt64(); native_handle = $_.native_handle
                       automation_id = $_.automation_id; type = $_.type.ProgrammaticName
                       pid = $_.pid; framework = $_.framework }
                })
            }
    }
    $handle = $main[0].handle
    $root = $main[0].root
    if ($ExpectedHandle -ne [IntPtr]::Zero -and $handle -ne $ExpectedHandle) {
        Throw-UiFailure -Code "WINDOW_IDENTITY_MISMATCH" `
            -Message "CMO's main window changed during UI time control." `
            -Details @{
                original_window_handle = $ExpectedHandle.ToInt64()
                observed_window_handle = $handle.ToInt64()
            }
    }
    if (-not $root.Current.IsEnabled) {
        $blocked = @{
            pid = $ProcessId
            window_handle = $handle.ToInt64()
            window_title = [string]$root.Current.Name
            process_start_time_unix_ms = $ExpectedCreateTimeUnixMs
        }
        $blocked.dialog = Read-CmoDialog
        Throw-UiFailure `
            -Code "MODAL_WINDOW" `
            -Message "CMO's main window is disabled by a modal window; time control was not attempted." `
            -Details $blocked
    }

    return $main[0]
}

function Get-WindowContext {
    param([IntPtr]$ExpectedHandle = [IntPtr]::Zero)

    Write-Phase "process_identity"
    $process = Assert-ProcessIdentity
    $window = Resolve-CmoMainWindow -ExpectedHandle $ExpectedHandle
    $handle = $window.handle
    $root = $window.root
    $controls = Get-TimeControlRoot -Root $root
    $combo = Get-UniqueControl `
        -Root $controls `
        -AutomationId "TimeComboBox" `
        -ControlType ([Windows.Automation.ControlType]::ComboBox)
    $runControl = Get-RunControl -Root $controls
    return [ordered]@{
        process = $process
        root = $root
        controls = $controls
        run_control = $runControl
        combo = $combo
        handle = $handle
    }
}

function Get-StateClassification {
    param([AllowEmptyString()][string]$Text)

    if ([string]::IsNullOrWhiteSpace($Text)) {
        return $null
    }
    $normalized = [regex]::Replace($Text.Trim().ToLowerInvariant(), "\s+", " ")
    if (
        $normalized -match "^start(?:\s|/|$)" -or
        $normalized -match "^resume(?:\s|$)" -or
        $normalized.Contains("start progressing time")
    ) {
        return "paused"
    }
    if (
        $normalized -match "^pause(?:\s|/|$)" -or
        $normalized -match "^stop(?:\s|$)" -or
        $normalized.Contains("pause progressing time") -or
        $normalized.Contains("stop progressing time")
    ) {
        return "running"
    }
    return $null
}

function Get-RunState {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$RunControl
    )

    Write-Phase "read_run_state"
    $automationId = [string]$RunControl.Current.AutomationId
    $identityClassification = switch ($automationId) {
        "PlayButton" { "paused" }
        "PauseButton" { "running" }
        default { $null }
    }
    $observed = @(
        [string]$RunControl.Current.HelpText,
        [string]$RunControl.Current.Name,
        [string]$RunControl.Current.ItemStatus
    )
    $classifications = New-Object System.Collections.Generic.HashSet[string]
    if ($null -ne $identityClassification) {
        [void]$classifications.Add($identityClassification)
    }
    foreach ($text in $observed) {
        $classification = Get-StateClassification -Text $text
        if ($null -ne $classification) {
            [void]$classifications.Add($classification)
        }
    }
    if ($classifications.Count -ne 1) {
        Throw-UiFailure `
            -Code "STATE_UNKNOWN" `
            -Message "CMO's run-state control did not identify one unambiguous run state." `
            -Details @{
                automation_id = $automationId
                observed_text = $observed
                classifications = @($classifications)
            }
    }
    return @($classifications)[0]
}

function ConvertTo-RateCode {
    param([AllowEmptyString()][string]$Text)

    if ([string]::IsNullOrWhiteSpace($Text)) {
        return $null
    }
    $normalized = $Text.Trim().ToLowerInvariant().Replace([char]0x00D7, [char]0x0078)
    $normalized = [regex]::Replace($normalized, "[\s\(\)\[\]\{\}_\-/:]+", "")
    switch -Regex ($normalized) {
        "^(x1|1x|1)$" { return 0 }
        "^(x2|2x|2)$" { return 1 }
        "^(x5|5x|5)$" { return 2 }
        "^(x15|15x|15)$" { return 3 }
        "^(x30|30x|30|turbo|x30turbo|30xturbo|turbox30|turbo30x)$" { return 4 }
        "^(x150|150x|150|coarse|x150coarse|150xcoarse|coarsex150|coarse150x)$" {
            return 5
        }
        default { return $null }
    }
}

function ConvertAutomationIdTo-RateCode {
    param([AllowEmptyString()][string]$AutomationId)

    switch ($AutomationId) {
        "TimeItem1x" { return 0 }
        "TimeItem2x" { return 1 }
        "TimeItem5x" { return 2 }
        "TimeItem15x" { return 3 }
        "TimeItemTurbo" { return 4 }
        "TimeItemDoubleFlame" { return 5 }
        default { return $null }
    }
}

function Get-RateCode {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$ComboBox
    )

    Write-Phase "read_rate"
    $observed = New-Object System.Collections.Generic.List[string]
    $codes = New-Object System.Collections.Generic.HashSet[int]
    $selectionObject = $null
    if (
        $ComboBox.TryGetCurrentPattern(
            [Windows.Automation.SelectionPattern]::Pattern,
            [ref]$selectionObject
        )
    ) {
        $selection = ([Windows.Automation.SelectionPattern]$selectionObject).Current.GetSelection()
        if ($selection.Count -gt 1) {
            Throw-UiFailure `
                -Code "RATE_UNKNOWN" `
                -Message "CMO's TimeComboBox reported multiple selected rates." `
                -Details @{ selected_count = $selection.Count }
        }
        if ($selection.Count -eq 1) {
            $text = [string]$selection[0].Current.Name
            [void]$observed.Add($text)
            $code = ConvertAutomationIdTo-RateCode `
                -AutomationId ([string]$selection[0].Current.AutomationId)
            if ($null -eq $code) {
                $code = ConvertTo-RateCode -Text $text
            }
            if ($null -ne $code) {
                [void]$codes.Add([int]$code)
            }
        }
    }

    $valueObject = $null
    if (
        $ComboBox.TryGetCurrentPattern(
            [Windows.Automation.ValuePattern]::Pattern,
            [ref]$valueObject
        )
    ) {
        $text = [string]([Windows.Automation.ValuePattern]$valueObject).Current.Value
        [void]$observed.Add($text)
        $code = ConvertTo-RateCode -Text $text
        if ($null -ne $code) {
            [void]$codes.Add([int]$code)
        }
    }

    foreach ($text in @(
        [string]$ComboBox.Current.Name,
        [string]$ComboBox.Current.ItemStatus,
        [string]$ComboBox.Current.HelpText
    )) {
        [void]$observed.Add($text)
        $code = ConvertTo-RateCode -Text $text
        if ($null -ne $code) {
            [void]$codes.Add([int]$code)
        }
    }
    if ($codes.Count -ne 1) {
        Throw-UiFailure `
            -Code "RATE_UNKNOWN" `
            -Message "CMO's TimeComboBox did not identify one unambiguous time rate." `
            -Details @{ observed_text = @($observed); rate_codes = @($codes) }
    }
    return @($codes)[0]
}

function Get-InvokePattern {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Element,

        [Parameter(Mandatory = $true)]
        [string]$AutomationId
    )

    $patternObject = $null
    if (
        -not $Element.TryGetCurrentPattern(
            [Windows.Automation.InvokePattern]::Pattern,
            [ref]$patternObject
        )
    ) {
        Throw-UiFailure `
            -Code "PATTERN_UNAVAILABLE" `
            -Message "A required CMO button does not expose InvokePattern." `
            -Details @{ automation_id = $AutomationId }
    }
    return [Windows.Automation.InvokePattern]$patternObject
}

function Wait-RunState {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [Parameter(Mandatory = $true)]
        [ValidateSet("paused", "running")]
        [string]$ExpectedState
    )

    $lastObserved = $null
    $lastTransitionError = $null
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            $observedControl = Get-RunControl -Root $Root -RetryCount 1
            $lastObserved = Get-RunState -RunControl $observedControl
            if ($lastObserved -eq $ExpectedState) {
                return $lastObserved
            }
        }
        catch {
            if ($script:FailureCode -notin @("CONTROL_AMBIGUOUS", "STATE_UNKNOWN")) {
                throw
            }
            $lastTransitionError = $_.Exception.Message
        }
        Start-Sleep -Milliseconds 50
    }
    Throw-UiFailure `
        -Code "ACTION_NOT_OBSERVED" `
        -Message "CMO did not reach the requested run state after UI Automation invocation." `
        -Details @{
            expected_state = $ExpectedState
            observed_state = $lastObserved
            transition_error = $lastTransitionError
        }
}

function Ensure-RunState {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [Parameter(Mandatory = $true)]
        [ValidateSet("paused", "running")]
        [string]$ExpectedState
    )

    $runControl = Get-RunControl -Root $Root
    $current = Get-RunState -RunControl $runControl
    if ($current -eq $ExpectedState) {
        return
    }
    $invoke = Get-InvokePattern `
        -Element $runControl `
        -AutomationId ([string]$runControl.Current.AutomationId)
    $script:ActionStatus = "possibly_applied"
    Write-Phase ("invoke_run_state:" + $ExpectedState)
    $invoke.Invoke()
}

function Wait-TimeRate {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [Parameter(Mandatory = $true)]
        [ValidateRange(0, 5)]
        [int]$ExpectedRateCode
    )

    $lastObserved = $null
    $lastTransitionError = $null
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            $combo = Get-UniqueControl `
                -Root $Root `
                -AutomationId "TimeComboBox" `
                -ControlType ([Windows.Automation.ControlType]::ComboBox)
            $lastObserved = Get-RateCode -ComboBox $combo
            if ($lastObserved -eq $ExpectedRateCode) {
                return $lastObserved
            }
        }
        catch {
            if ($script:FailureCode -notin @("CONTROL_AMBIGUOUS", "RATE_UNKNOWN")) {
                throw
            }
            $lastTransitionError = $_.Exception.Message
        }
        Start-Sleep -Milliseconds 50
    }
    Throw-UiFailure `
        -Code "ACTION_NOT_OBSERVED" `
        -Message "CMO did not reach the requested time rate after UI Automation invocation." `
        -Details @{
            expected_rate_code = $ExpectedRateCode
            observed_rate_code = $lastObserved
            transition_error = $lastTransitionError
        }
}

function Get-ElementRuntimeKey {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Element
    )

    $runtimeId = $Element.GetRuntimeId()
    if ($null -eq $runtimeId -or $runtimeId.Count -eq 0) {
        Throw-UiFailure `
            -Code "CONTROL_INVALID" `
            -Message "A CMO rate item has no stable UI Automation runtime identity."
    }
    return [string]::Join(".", $runtimeId)
}

function Add-MatchingRateItems {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElementCollection]$Elements,

        [Parameter(Mandatory = $true)]
        [int]$ExpectedRateCode,

        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$ComboBox,

        [Parameter(Mandatory = $true)]
        [Collections.Generic.Dictionary[string, Windows.Automation.AutomationElement]]$Matches
    )

    foreach ($element in $Elements) {
        if ($element.Current.ProcessId -ne $ProcessId -or -not $element.Current.IsEnabled) {
            continue
        }
        $selectionItem = $null
        if (
            -not $element.TryGetCurrentPattern(
                [Windows.Automation.SelectionItemPattern]::Pattern,
                [ref]$selectionItem
            )
        ) {
            continue
        }
        # A same-process popup is not sufficient identity: it must belong to this combo.
        $container = ([Windows.Automation.SelectionItemPattern]$selectionItem).Current.SelectionContainer
        if (
            $null -eq $container -or
            -not [Windows.Automation.Automation]::Compare($container, $ComboBox)
        ) {
            continue
        }
        $code = ConvertAutomationIdTo-RateCode `
            -AutomationId ([string]$element.Current.AutomationId)
        if ($null -eq $code) {
            $code = ConvertTo-RateCode -Text ([string]$element.Current.Name)
        }
        if ($null -eq $code -or [int]$code -ne $ExpectedRateCode) {
            continue
        }
        $key = Get-ElementRuntimeKey -Element $element
        if (-not $Matches.ContainsKey($key)) {
            $Matches.Add($key, $element)
        }
    }
}

function Set-TimeRate {
    param(
        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Root,

        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$Controls,

        [Parameter(Mandatory = $true)]
        [Windows.Automation.AutomationElement]$ComboBox,

        [Parameter(Mandatory = $true)]
        [ValidateRange(0, 5)]
        [int]$ExpectedRateCode
    )

    $current = Get-RateCode -ComboBox $ComboBox
    if ($current -eq $ExpectedRateCode) {
        return
    }

    $expandObject = $null
    if (
        -not $ComboBox.TryGetCurrentPattern(
            [Windows.Automation.ExpandCollapsePattern]::Pattern,
            [ref]$expandObject
        )
    ) {
        Throw-UiFailure `
            -Code "PATTERN_UNAVAILABLE" `
            -Message "CMO's TimeComboBox does not expose ExpandCollapsePattern."
    }
    $expand = [Windows.Automation.ExpandCollapsePattern]$expandObject
    $matches = New-Object `
        "Collections.Generic.Dictionary[string,Windows.Automation.AutomationElement]"
    try {
        Write-Phase "expand_rate_list"
        if ($expand.Current.ExpandCollapseState -ne [Windows.Automation.ExpandCollapseState]::Expanded) {
            $expand.Expand()
            Start-Sleep -Milliseconds 75
        }

        Write-Phase "find_combo_rate_items"
        $comboElements = $ComboBox.FindAll(
            [Windows.Automation.TreeScope]::Descendants,
            [Windows.Automation.Condition]::TrueCondition
        )
        Add-MatchingRateItems `
            -Elements $comboElements `
            -ExpectedRateCode $ExpectedRateCode `
            -ComboBox $ComboBox `
            -Matches $matches

        if ($matches.Count -eq 0) {
            Write-Phase "find_process_popups"
            $processCondition = New-Object Windows.Automation.PropertyCondition(
                [Windows.Automation.AutomationElement]::ProcessIdProperty,
                $ProcessId
            )
            # Detached combo popups are desktop children. Never walk the desktop subtree.
            $processWindows = [Windows.Automation.AutomationElement]::RootElement.FindAll(
                [Windows.Automation.TreeScope]::Children,
                $processCondition
            )
            foreach ($window in $processWindows) {
                if ([Windows.Automation.Automation]::Compare($window, $Root)) {
                    continue
                }
                Write-Phase "find_popup_rate_items"
                $popupElements = $window.FindAll(
                    [Windows.Automation.TreeScope]::Descendants,
                    [Windows.Automation.Condition]::TrueCondition
                )
                Add-MatchingRateItems `
                    -Elements $popupElements `
                    -ExpectedRateCode $ExpectedRateCode `
                    -ComboBox $ComboBox `
                    -Matches $matches
            }
        }

        if ($matches.Count -ne 1) {
            Throw-UiFailure `
                -Code "CONTROL_AMBIGUOUS" `
                -Message "CMO did not expose exactly one selectable item for the requested time rate." `
                -Details @{ rate_code = $ExpectedRateCode; count = $matches.Count }
        }
        $target = @($matches.Values)[0]
        $selectionObject = $null
        if (
            -not $target.TryGetCurrentPattern(
                [Windows.Automation.SelectionItemPattern]::Pattern,
                [ref]$selectionObject
            )
        ) {
            Throw-UiFailure `
                -Code "PATTERN_UNAVAILABLE" `
                -Message "The selected CMO rate item does not expose SelectionItemPattern."
        }
        $script:ActionStatus = "possibly_applied"
        Write-Phase "select_rate"
        ([Windows.Automation.SelectionItemPattern]$selectionObject).Select()
        Start-Sleep -Milliseconds 75
    }
    finally {
        Write-Phase "collapse_rate_list"
        if ($expand.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::Expanded) {
            $expand.Collapse()
        }
    }

    # On resume the chosen rate must be in effect *before* starting time.
    if ($Action -eq "resume") {
        Write-Phase "verify_rate_before_resume"
        $null = Wait-TimeRate -Root $Controls -ExpectedRateCode $ExpectedRateCode
    }
}

function Get-Snapshot {
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Context
    )

    # Take one fresh observation after a command. The waiters return the values
    # they actually read, and retry only observation, never the button action.
    if ($Action -in @("pause", "resume", "play-1x")) {
        $expected = if ($Action -eq "pause") { "paused" } else { "running" }
        $state = Wait-RunState -Root $Context.controls -ExpectedState $expected
    }
    elseif ($Action -eq "set-rate") {
        $state = Get-RunState -RunControl (Get-RunControl -Root $Context.controls)
    }
    else {
        $state = Get-RunState -RunControl $Context.run_control
    }
    if ($Action -eq "play-1x") {
        $rate = Wait-TimeRate -Root $Context.controls -ExpectedRateCode 0
    }
    elseif ($Action -in @("resume", "set-rate") -and $RateCode -ge 0) {
        $rate = Wait-TimeRate -Root $Context.controls -ExpectedRateCode $RateCode
    }
    else {
        $rate = Get-RateCode -ComboBox $Context.combo
    }
    $multipliers = @(1, 2, 5, 15, 30, 150)
    $observed = Get-CmoProcessIdentity -Process $Context.process
    return [ordered]@{
        ok = $true
        pid = $ProcessId
        process_start_time_unix_ms = $observed.StartMs
        executable = $observed.Executable
        window_handle = $Context.handle.ToInt64()
        window_title = [string]$Context.root.Current.Name
        state = $state
        rate_code = [int]$rate
        rate_multiplier = [int]$multipliers[[int]$rate]
    }
}

function Wait-OriginalForeground {
    param(
        [Parameter(Mandatory = $true)]
        [IntPtr]$OriginalForeground,

        [Parameter(Mandatory = $true)]
        [uint32]$OriginalProcessId,

        [ValidateRange(1, 10)]
        [int]$RetryCount = 5
    )

    for ($attempt = 0; $attempt -lt $RetryCount; $attempt++) {
        $currentForeground = [CmoForegroundWindow]::GetForegroundWindow()
        $currentProcessId = [CmoForegroundWindow]::GetWindowProcessId($currentForeground)
        if (
            $currentForeground -eq $OriginalForeground -or
            ($currentProcessId -ne 0 -and $currentProcessId -eq $OriginalProcessId)
        ) {
            return $true
        }
        if ($currentProcessId -ne $ProcessId) {
            # The user selected another application while the CMO action was settling.
            return $false
        }
        if ($attempt -lt ($RetryCount - 1)) {
            Start-Sleep -Milliseconds 20
        }
    }
    return $false
}

function Restore-OriginalForeground {
    param(
        [Parameter(Mandatory = $true)]
        [IntPtr]$OriginalForeground,

        [Parameter(Mandatory = $true)]
        [uint32]$OriginalProcessId
    )

    if (
        $OriginalForeground -eq [IntPtr]::Zero -or
        $OriginalProcessId -eq 0 -or
        $OriginalProcessId -eq $ProcessId -or
        -not [CmoForegroundWindow]::IsWindowOwnedByProcess(
            $OriginalForeground,
            $OriginalProcessId
        )
    ) {
        return
    }

    $currentForeground = [CmoForegroundWindow]::GetForegroundWindow()
    if (-not [CmoForegroundWindow]::IsWindowOwnedByProcess($currentForeground, $ProcessId)) {
        # Never take focus back from an application the user selected during the action.
        return
    }

    # SetForegroundWindow may succeed when the UIA action temporarily made CMO foreground.
    # Do not trust its return value: verify which process actually owns the foreground.
    [void][CmoForegroundWindow]::TrySetForegroundWindowFromProcess(
        $OriginalForeground,
        [uint32]$ProcessId
    )
    if (
        Wait-OriginalForeground `
            -OriginalForeground $OriginalForeground `
            -OriginalProcessId $OriginalProcessId
    ) {
        return
    }

    $currentForeground = [CmoForegroundWindow]::GetForegroundWindow()
    if (-not [CmoForegroundWindow]::IsWindowOwnedByProcess($currentForeground, $ProcessId)) {
        return
    }

    [uint32]$helperThreadId = [CmoForegroundWindow]::GetCurrentThreadId()
    [uint32]$foregroundThreadId = [CmoForegroundWindow]::GetWindowThreadId($currentForeground)
    [uint32]$originalThreadId = [CmoForegroundWindow]::GetWindowThreadId($OriginalForeground)
    if ($helperThreadId -eq 0 -or $foregroundThreadId -eq 0 -or $originalThreadId -eq 0) {
        return
    }

    $attachedForeground = $false
    $attachedOriginal = $false
    $readyToRestore = $true
    try {
        if ($helperThreadId -ne $foregroundThreadId) {
            $attachedForeground = [CmoForegroundWindow]::AttachThreadInput(
                $helperThreadId,
                $foregroundThreadId,
                $true
            )
            $readyToRestore = $attachedForeground
        }
        if (
            $readyToRestore -and
            $helperThreadId -ne $originalThreadId -and
            $foregroundThreadId -ne $originalThreadId
        ) {
            $attachedOriginal = [CmoForegroundWindow]::AttachThreadInput(
                $helperThreadId,
                $originalThreadId,
                $true
            )
            $readyToRestore = $attachedOriginal
        }
        if (
            $readyToRestore -and
            [CmoForegroundWindow]::IsWindow($OriginalForeground)
        ) {
            # The native helper rechecks the current foreground owner immediately before
            # the focus-changing call, so a user switch aborts this fallback.
            [void][CmoForegroundWindow]::TrySetForegroundWindowFromProcess(
                $OriginalForeground,
                [uint32]$ProcessId
            )
        }
    }
    finally {
        if ($attachedOriginal) {
            [void][CmoForegroundWindow]::AttachThreadInput(
                $helperThreadId,
                $originalThreadId,
                $false
            )
        }
        if ($attachedForeground) {
            [void][CmoForegroundWindow]::AttachThreadInput(
                $helperThreadId,
                $foregroundThreadId,
                $false
            )
        }
    }

    # Foreground restoration is best-effort and must not obscure a verified time action.
    [void](Wait-OriginalForeground `
        -OriginalForeground $OriginalForeground `
        -OriginalProcessId $OriginalProcessId)
}

$originalForeground = [IntPtr]::Zero
$originalForegroundProcessId = [uint32]0
$context = $null
try {
    Write-Phase "capture_foreground"
    $originalForeground = [CmoForegroundWindow]::GetForegroundWindow()
    $originalForegroundProcessId = [CmoForegroundWindow]::GetWindowProcessId(
        $originalForeground
    )
    if ($Action -eq "acknowledge-dialog") {
        $null = Assert-ProcessIdentity
        Import-DialogReader
        Write-Phase "verify_dialog"
        $candidate = [CmoDialog]::Inspect($ProcessId, $ExpectedCreateTimeUnixMs)
        if (!$DialogId -or !$candidate -or !$candidate.allowed_action -or $candidate.id -cne $DialogId) {
            Throw-UiFailure -Code "DIALOG_CHANGED" -Message "Read the current CMO dialog again."
        }
        $script:ActionStatus = "possibly_applied"
        Write-Phase "acknowledge_dialog"
        try {
            $closed = [CmoDialog]::Acknowledge($ProcessId, $ExpectedCreateTimeUnixMs, $DialogId)
        }
        finally {
            Restore-OriginalForeground -OriginalForeground $originalForeground `
                -OriginalProcessId $originalForegroundProcessId
        }
        $null = Assert-ProcessIdentity
        $script:ActionStatus = "verified"
        Write-Phase "dialog_closed"
        Write-JsonResult ([ordered]@{
            ok = $true
            closed = $true
            dialog = $closed
        })
        exit 0
    }
    $context = Get-WindowContext
    $originalHandle = $context.handle
    # A notice can arrive between the host preflight and this helper process.
    $state = $null
    if ($Action -in @("resume", "play-1x", "set-rate")) {
        $state = Get-RunState -RunControl $context.run_control
    }
    if ($state -eq "paused") {
        $notice = Read-CmoDialog
        if ($notice) {
            Throw-UiFailure -Code "DIALOG_PENDING" -Message "Inspect the pending CMO dialog first." `
                -Details @{ dialog = $notice }
        }
    }
    switch ($Action) {
        "get" { }
        "pause" {
            Ensure-RunState -Root $context.controls -ExpectedState "paused"
        }
        "resume" {
            if ($RateCode -ge 0) {
                Set-TimeRate -Root $context.root -Controls $context.controls `
                    -ComboBox $context.combo -ExpectedRateCode $RateCode
            }
            if ($state -eq "paused") {
                $script:SafetyPauseRequired = $true
                $script:RunningTransitionAttempted = $true
            }
            Ensure-RunState -Root $context.controls -ExpectedState "running"
        }
        "set-rate" {
            if ($RateCode -lt 0) {
                Throw-UiFailure `
                    -Code "INVALID_ARGUMENT" `
                    -Message "set-rate requires a time rate code."
            }
            Set-TimeRate -Root $context.root -Controls $context.controls `
                -ComboBox $context.combo -ExpectedRateCode $RateCode
        }
        "play-1x" {
            if ($state -ne "running" -or (Get-RateCode -ComboBox $context.combo) -ne 0) {
                $playAtOne = Get-UniqueControl `
                    -Root $context.controls `
                    -AutomationId "PlayButtonAt1Time" `
                    -ControlType ([Windows.Automation.ControlType]::Button)
                $invoke = Get-InvokePattern -Element $playAtOne -AutomationId "PlayButtonAt1Time"
                $script:SafetyPauseRequired = ($state -eq "paused")
                $script:RunningTransitionAttempted = $true
                $script:ActionStatus = "possibly_applied"
                Write-Phase "invoke_play_1x"
                $invoke.Invoke()
            }
        }
    }

    if ($Action -eq "get") {
        Write-Phase "verify_read_identity"
    }
    else {
        Write-Phase "verify_action_context"
    }
    $null = Assert-ProcessIdentity
    $null = Resolve-CmoMainWindow -ExpectedHandle $originalHandle
    $verified = $context
    $snapshot = Get-Snapshot -Context $verified
    if ($snapshot.state -eq "paused") {
        $snapshot.dialog = Read-CmoDialog
    }
    if ($Action -eq "pause" -and $snapshot.state -ne "paused") {
        Throw-UiFailure `
            -Code "ACTION_NOT_OBSERVED" `
            -Message "CMO was not paused after the pause action."
    }
    if ($Action -eq "resume" -and $snapshot.state -ne "running") {
        Throw-UiFailure `
            -Code "ACTION_NOT_OBSERVED" `
            -Message "CMO was not running after the resume action."
    }
    if ($Action -eq "set-rate" -and $snapshot.rate_code -ne $RateCode) {
        Throw-UiFailure `
            -Code "ACTION_NOT_OBSERVED" `
            -Message "CMO did not retain the requested time rate."
    }
    if (
        $Action -eq "play-1x" -and
        ($snapshot.state -ne "running" -or $snapshot.rate_code -ne 0)
    ) {
        Throw-UiFailure `
            -Code "ACTION_NOT_OBSERVED" `
            -Message "CMO did not start running at 1x."
    }
    $script:ActionStatus = "verified"
    Write-Phase "snapshot_verified"
    if ($Action -ne "get") {
        Write-Phase "restore_foreground"
        Restore-OriginalForeground `
            -OriginalForeground $originalForeground `
            -OriginalProcessId $originalForegroundProcessId
    }
    Write-Phase "complete"
    Write-JsonResult $snapshot
}
catch {
    $primaryException = $_.Exception
    $primaryCode = $script:FailureCode
    $primaryDetails = [ordered]@{}
    foreach ($key in $script:FailureDetails.Keys) {
        $primaryDetails[$key] = $script:FailureDetails[$key]
    }
    $primaryDetails["phase"] = $script:Phase
    $primaryDetails["action_status"] = $script:ActionStatus
    $primaryDetails["action_may_have_applied"] = ($Action -ne "get" -and $script:ActionStatus -ne "not_attempted")
    if ($script:RunningTransitionAttempted -and $script:SafetyPauseRequired) {
        $primaryDetails["action_may_have_applied"] = $true
        $primaryDetails["safety_pause_attempted"] = $true
        try {
            $recovery = Get-WindowContext -ExpectedHandle $originalHandle
            Ensure-RunState -Root $recovery.controls -ExpectedState "paused"
            $recoveryState = Wait-RunState -Root $recovery.controls -ExpectedState "paused"
            $null = Assert-ProcessIdentity
            $null = Resolve-CmoMainWindow -ExpectedHandle $originalHandle
            $primaryDetails["safety_pause_verified"] = ($recoveryState -eq "paused")
            if ($recoveryState -eq "paused") {
                $primaryDetails["dialog"] = Read-CmoDialog
            }
        }
        catch {
            $primaryDetails["safety_pause_verified"] = $false
            $primaryDetails["safety_pause_error"] = $_.Exception.Message
            $primaryDetails["safety_pause_helper_code"] = $script:FailureCode
        }
    }
    if ($Action -ne "get" -and $null -ne $originalForeground -and $null -ne $context) {
        Write-Phase "restore_foreground_after_error"
        Restore-OriginalForeground `
            -OriginalForeground $originalForeground `
            -OriginalProcessId $originalForegroundProcessId
    }
    Write-JsonResult ([ordered]@{
        ok = $false
        code = $primaryCode
        message = $primaryException.Message
        details = $primaryDetails
    })
    exit 1
}
