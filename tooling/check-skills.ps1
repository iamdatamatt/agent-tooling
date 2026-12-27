# Read only the local skills panels. Never invoke skill switches or upload actions.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$expected = @($payload.skills)
if (!$expected.Count) { throw 'No expected skills.' }
function Get-AppWindow($name) {
    $procs = @(Get-Process $name -ErrorAction Ignore | Where-Object MainWindowHandle -ne 0)
    if ($procs.Count -ne 1) { throw "Open one $name window." }
    [Windows.Automation.AutomationElement]::FromHandle($procs[0].MainWindowHandle)
}
function Get-Buttons($window) {
    $window.FindAll(4,[Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Button
    ))
}
$chat = Get-AppWindow 'ChatGPT'
$buttons = @(Get-Buttons $chat | ForEach-Object {$_.Current.Name})
if (!($buttons -match '^Skills [0-9]+$')) { throw 'Open ChatGPT Settings > Plugins > Skills.' }
$enabled = @($buttons | Where-Object {$_ -ceq 'Disable skill'}).Count
$missing = @($expected | Where-Object {
    $prefix = $_.Replace('-', ' ') + ' '
    !($buttons | Where-Object {($_ + ' ').StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)})
})
$drift = $missing.Count -or $enabled -lt $expected.Count
"ChatGPT: $enabled enabled, $($missing.Count) missing labels"
if ($missing.Count) { $missing -join ', ' }
if ('agy' -notin $payload.clients) {
    if ($drift) { exit 1 }
    exit 0
}
$agy = Get-AppWindow 'Antigravity'
for ($i=0; $i -lt 50; $i++) {
    $all = @(Get-Buttons $agy)
    $more = @($all | Where-Object {$_.Current.Name -match '^See [0-9]+ more skills and rules$'})
    if ($more.Count -ne 1) {break}
    $more[0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 500
}
$names = @($all | Where-Object {$_.Current.Name -like 'More actions for *'} | ForEach-Object {$_.Current.Name.Substring(17)})
if (!$names.Count) { throw 'Open Antigravity Plugins > Installed and expand Skills & Rules.' }
$missing = @($expected | Where-Object {$_ -notin $names})
"Antigravity: $($expected.Count - $missing.Count)/$($expected.Count) shared skills listed"
if ($missing.Count) { $missing -join ', '; $drift = $true }
if ($drift) {exit 1}
