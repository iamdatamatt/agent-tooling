# Check only. Run with ChatGPT open and no unsaved settings. Uses the English UI.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$proc = @(Get-Process ChatGPT -ErrorAction Ignore | Where-Object MainWindowHandle -ne 0)
if ($proc.Count -ne 1) {throw 'Open ChatGPT and keep one main window visible.'}
$w = [Windows.Automation.AutomationElement]::FromHandle($proc[0].MainWindowHandle)
$inputs = [Console]::In.ReadToEnd() | ConvertFrom-Json
$shared = $inputs.shared
$spoken = $inputs.spoken
if (!$shared -or !$spoken) {throw 'Missing comparison text.'}
function Find-ChatControl($name) {
    $w.FindFirst(4,[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$name))
}
function Open-ChatControl($name) {
    $control = Find-ChatControl $name
    if (!$control) {throw "Cannot find $name. Check the app version and settings filter."}
    $control.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 650
}
if ((Find-ChatControl 'Cancel') -or (Find-ChatControl 'Save')) {throw 'Finish any active edits first.'}
$fromChat = !(Find-ChatControl 'Back to app')
if ($fromChat) {
    $menu = Find-ChatControl 'Open profile menu'
    if (!$menu) {throw 'Open Settings first.'}
    $menu.GetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
    Start-Sleep -Milliseconds 500
    Open-ChatControl 'Settings Ctrl+,'
    Start-Sleep -Milliseconds 700
}
if (!(Find-ChatControl 'Back to app') -or (Find-ChatControl 'Cancel') -or (Find-ChatControl 'Save')) {throw 'Start from the main Settings page.'}
$drift = 0
Open-ChatControl 'Personalization'
foreach ($name in 'ChatGPT','Codex','Skydive') {
    if ($name -eq 'Skydive') {
        if (!(Find-ChatControl 'Skydive')) {Write-Output 'Skydive unavailable. Start Skydive and recheck.'; $drift++; continue}
        Open-ChatControl 'Skydive'
        $edits = @($w.FindAll(4,[Windows.Automation.Condition]::TrueCondition) | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Button' -and $_.Current.Name -like 'Edit*'})
        if ($edits.Count -ne 1 -or !(Find-ChatControl 'Clear task memory')) {throw 'Skydive settings layout changed.'}
        Open-ChatControl $edits[0].Current.Name
        $field = $w.FindAll(4,[Windows.Automation.Condition]::TrueCondition) | Where-Object {$_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit' -and $_.Current.Name -eq 'Custom instructions'}
        $expected = $spoken
    } else {
        Open-ChatControl "Edit $name custom instructions"
        $id = if ($name -eq 'ChatGPT') {'chatgpt-custom-instructions'} else {'cloud-custom-instructions'}
        $field = $w.FindFirst(4,[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty,$id))
        $expected = $shared
    }
    if (!$field -or !(Find-ChatControl 'Cancel') -or !(Find-ChatControl 'Save')) {throw "Could not verify $name editor."}
    $actual = $field.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
    if ($actual.Replace("`r`n","`n") -ceq $expected) {"$name OK"} else {"$name DRIFT"; $drift++}
    if ($field.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value -cne $actual) {throw 'Edit in progress.'}
    Open-ChatControl 'Cancel'
}
Open-ChatControl 'Personalization'
if ($inputs.branch_prefix -or $inputs.pull_request) {
    Open-ChatControl 'Git'
    foreach ($spec in @(
        @{label='Branch prefix'; expected=$inputs.branch_prefix}
        @{label='Pull request instructions'; expected=$inputs.pull_request}
    )) {
        if (!$spec.expected) {continue}
        $fields = @($w.FindAll(4,[Windows.Automation.Condition]::TrueCondition) | Where-Object {
            $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit' -and $_.Current.Name -ceq $spec.label
        })
        if ($fields.Count -eq 1 -and $fields[0].GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value.Replace("`r`n","`n") -ceq $spec.expected) {
            "$($spec.label) OK"
        } else {
            "$($spec.label) DRIFT"; $drift++
        }
    }
}
if ($fromChat) {Open-ChatControl 'Back to app'}
if ($drift) {exit 1}
