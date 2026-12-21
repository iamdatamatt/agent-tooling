# Run interactively as the Windows user who owns the Chrome profile.
# The secret is entered in a masked local control and never passed as an argument.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Visual review - connect Playwright to Chrome'
$form.ClientSize = New-Object System.Drawing.Size(570, 232)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.Font = New-Object System.Drawing.Font('Segoe UI', 10)
$label = New-Object System.Windows.Forms.Label
$label.SetBounds(18, 14, 534, 108)
$label.Text = "Open the Playwright extension in the Chrome profile for reviews.`r`nCopy PLAYWRIGHT_MCP_EXTENSION_TOKEN from Manage clients and paste its value below. Keep it out of chat.`r`n`r`nThis allows automatic connections. Windows protects the saved value for your account. Other programs running as you can also use it."
$field = New-Object System.Windows.Forms.TextBox
$field.UseSystemPasswordChar = $true
$field.SetBounds(18, 128, 534, 32)
$save = New-Object System.Windows.Forms.Button
$save.Text = 'Save locally'
$save.SetBounds(300, 180, 122, 34)
$cancel = New-Object System.Windows.Forms.Button
$cancel.Text = 'Cancel'
$cancel.SetBounds(432, 180, 120, 34)
$cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$form.AcceptButton = $save
$form.CancelButton = $cancel
$form.Controls.AddRange(@($label,$field,$save,$cancel))
$save.Add_Click({
  $value = $field.Text.Trim() -replace '^PLAYWRIGHT_MCP_EXTENSION_TOKEN=', ''
  if ($value.Length -lt 16 -or $value.Length -gt 1024 -or $value -match '\s') {
    [void][System.Windows.Forms.MessageBox]::Show('Paste only the token value from the extension.')
    return
  }
  $dir = Join-Path $env:LOCALAPPDATA 'VisualReview'
  [void][System.IO.Directory]::CreateDirectory($dir)
  $secure = ConvertTo-SecureString -String $value -AsPlainText -Force
  try {
    $encrypted = ConvertFrom-SecureString -SecureString $secure
    [System.IO.File]::WriteAllText((Join-Path $dir 'extension.dpapi'), $encrypted)
  } finally {
    $secure.Dispose()
    $field.Clear()
    $value = $null
  }
  $form.DialogResult = [System.Windows.Forms.DialogResult]::OK
})
$form.Add_Shown({ $form.Activate(); [void]$field.Focus() })
try {
  if ($form.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output 'Local Playwright credential saved.'
  } else { Write-Output 'Setup cancelled.' }
} finally { $form.Dispose() }
