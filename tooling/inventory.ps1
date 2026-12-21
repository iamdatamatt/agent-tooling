# Run with the Settings pages open. Never invoke switches or read arbitrary edit fields.
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$config = [Console]::In.ReadToEnd() | ConvertFrom-Json
$result = @{}
function Find-Named($root, $name) {
    $root.FindFirst(4,[Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty,$name))
}
foreach ($app in 'ChatGPT','claude','Antigravity') {
    $windows = @(Get-Process $app -ErrorAction Ignore | Where-Object MainWindowHandle -ne 0)
    $result[$app] = @{status='open Settings to inspect'}
    if ($windows.Count -ne 1) {continue}
    $window = [Windows.Automation.AutomationElement]::FromHandle($windows[0].MainWindowHandle)
    if ($app -eq 'ChatGPT') {
        if (!(Find-Named $window 'Back to app')) {continue}
    } else {
        $window = Find-Named $window 'Settings'
        if (!$window -or $window.Current.ControlType.ProgrammaticName -ne 'ControlType.Window') {continue}
    }
    if ((Find-Named $window 'Cancel') -or (Find-Named $window 'Save changes')) {
        $result[$app].status = 'finish editing first'
        continue
    }
    $record = @{status='inspected'; panels=@{}}
    $result[$app] = $record
    foreach ($panel in $config.switches.$app.PSObject.Properties) {
        $title = $panel.Name
        $left = $window.Current.BoundingRectangle.X
        $nav = @($window.FindAll(4,[Windows.Automation.Condition]::TrueCondition) | Where-Object {
            $_.Current.Name -ceq $title -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Button' -and
            $_.Current.BoundingRectangle.X -lt $left+220
        })
        if ($nav.Count -ne 1) {$record.panels[$title] = $null; continue}
        $nav[0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
        Start-Sleep -Milliseconds 550
        $controls = @($window.FindAll(4,[Windows.Automation.Condition]::TrueCondition) | Where-Object {
            $_.Current.BoundingRectangle.X -ge $left+220
        })
        $values = @{}
        $record.panels[$title] = $values
        foreach ($label in $panel.Value) {
            $switches = @($controls | Where-Object {
                $_.Current.Name -ceq $label -and $_.GetCurrentPropertyValue([Windows.Automation.AutomationElement]::IsTogglePatternAvailableProperty)
            })
            $values[$label] = $null
            if ($switches.Count -eq 1) {
                $state = $switches[0].GetCurrentPropertyValue([Windows.Automation.TogglePattern]::ToggleStateProperty)
                if ($state -in 'On','Off') {$values[$label] = ($state -eq 'On')}
            }
        }
        foreach ($choice in $config.choices.$app.$title.PSObject.Properties) {
            $label = $choice.Name
            $box = @($controls | Where-Object {$_.Current.Name -ceq $label -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.ComboBox'})
            $values[$label] = $null
            if ($box.Count -eq 1) {
                $selected = @($box[0].FindAll(4,[Windows.Automation.Condition]::TrueCondition) | ForEach-Object {$_.Current.Name}) -join ' '
                if ($choice.Value -ccontains $selected) {$values[$label] = $selected}
            }
        }
        if ($app -eq 'claude' -and $title -eq 'Code' -and $config.branch_prefix) {
            $branch = @($controls | Where-Object {
                $_.Current.Name -eq 'Branch prefix' -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit'
            })
            $values['Branch prefix matches'] = $null
            if ($branch.Count -eq 1) {
                $prefix = $branch[0].GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
                $values['Branch prefix matches'] = $prefix -cin @($config.branch_prefix, $config.branch_prefix.TrimEnd('/'))
            }
        }
        if ($app -eq 'claude' -and $title -eq 'Your Claude') {
            $edit = @($controls | Where-Object {$_.Current.Name -eq 'Instructions for Claude' -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Edit'})
            if ($edit.Count -eq 1 -and $config.guidance) {
                $text = $edit[0].GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).Current.Value
                $record.guidance_matches = $text.Replace("`r`n","`n") -ceq $config.guidance
            }
        }
    }
}
$result | ConvertTo-Json -Depth 8 -Compress
