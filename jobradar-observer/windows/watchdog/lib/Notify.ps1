# Telling the owner: a Windows notification (Windows PowerShell's app id, the way JobRadar's
# toasts work) that opens data\report.html when clicked, and that report page.

function Show-Notification([string]$Title, [string]$Body, [string]$ReportPath, [switch]$Long) {
  [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
  [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
  $attributes = ''
  if ($ReportPath) {
    $attributes += ' activationType="protocol" launch="' + [Security.SecurityElement]::Escape(([Uri]$ReportPath).AbsoluteUri) + '"'
  }
  if ($Long) { $attributes += ' duration="long"' }
  $xml = '<toast' + $attributes + '><visual><binding template="ToastGeneric"><text>' + [Security.SecurityElement]::Escape($Title) +
    '</text><text>' + [Security.SecurityElement]::Escape($Body) + '</text></binding></visual></toast>'
  $document = New-Object Windows.Data.Xml.Dom.XmlDocument
  $document.LoadXml($xml)
  $notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe')
  $notifier.Show([Windows.UI.Notifications.ToastNotification]::new($document))
}

function ConvertTo-HtmlText($Value) {
  return [System.Net.WebUtility]::HtmlEncode([string]$Value)
}

function Write-Report([string]$Path, [hashtable]$Data) {
  $m = $Data.Metrics
  if ($null -eq $m) { $m = @{} }
  $rows = @(
    @('Up', $(if ($null -ne $m.UptimeDays) { "$(Format-Number $m.UptimeDays 'N1') days" })),
    @('Kernel memory (non-paged pool)', $(if ($null -ne $m.NonPagedMB) { "$(Format-Number $m.NonPagedMB) MB" + $(if ($null -ne $m.NonPagedGrowthMBPerDay) { ", $(Format-Number $m.NonPagedGrowthMBPerDay) MB a day" }) })),
    @('Paged pool', $(if ($null -ne $m.PagedMB) { "$(Format-Number $m.PagedMB) MB" })),
    @('RAM in use', $(if ($null -ne $m.RamPercent) { "$(Format-Number $m.RamPercent) %" + $(if ($null -ne $m.AvailableMB) { ", $(Format-Number $m.AvailableMB) MB free" }) })),
    @('Memory committed', $(if ($null -ne $m.CommitPercent) { "$(Format-Number $m.CommitPercent) %" })),
    @('CPU, average since the last check', $(if ($null -ne $m.CpuPercent) { "$(Format-Number $m.CpuPercent 'N1') %" })),
    @('Disk C free', $(if ($null -ne $m.DiskFreeGB) { "$(Format-Number $m.DiskFreeGB) GB ($(Format-Number $m.DiskFreePercent) %)" })),
    @('Update waiting for a restart', $(if ($null -ne $m.PendingReboot) { $(if ($m.PendingReboot) { 'yes' } else { 'no' }) })),
    @('WSL', $Data.Wsl)
  ) | Where-Object { $null -ne $_[1] -and "$($_[1])" -ne '' }
  $table = ($rows | ForEach-Object { "<tr><th>$(ConvertTo-HtmlText $_[0])</th><td>$(ConvertTo-HtmlText $_[1])</td></tr>" }) -join "`n"
  $problems = @($Data.Problems)
  if ($problems.Count) {
    $problemList = '<ul class="problems">' + (($problems | ForEach-Object { "<li class=""$(ConvertTo-HtmlText $_.Level)"">$(ConvertTo-HtmlText $_.Text)</li>" }) -join '') + '</ul>'
  } else {
    $problemList = '<p class="ok">Nothing needs attention.</p>'
  }
  $cpu = (@($Data.CpuTop) | Where-Object { $_ } | ForEach-Object { "<li>$(ConvertTo-HtmlText $_.Name): $(Format-Number $_.Percent 'N1') %</li>" }) -join ''
  $leaks = (@($Data.Leaks) | Where-Object { $_ } | ForEach-Object { "<li>$(ConvertTo-HtmlText $_.Name): $(ConvertTo-HtmlText $_.Why)</li>" }) -join ''
  $services = (@($Data.Services) | Where-Object { $_ } | ForEach-Object { "<li class=""$(if ($_.up) { 'up' } else { 'down' })"">$(ConvertTo-HtmlText $_.name)</li>" }) -join ''
  $log = ConvertTo-HtmlText ((@($Data.LogLines) | Where-Object { $_ }) -join "`n")
  $now = ([datetime]$Data.Now).ToString('yyyy-MM-dd HH:mm')
  $title = ConvertTo-HtmlText $Data.Title
  $html = @"
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>JobRadar watchdog</title>
<style>
:root { --bg: #f4f5fb; --card: #ffffff; --ink: #1a1b2e; --muted: #5d607a; --edge: #dcdeee; --accent: #4b50d6; --warn: #b4235d; --ok: #0a7d63; }
@media (prefers-color-scheme: dark) { :root { --bg: #10111f; --card: #191a2c; --ink: #eceefa; --muted: #a0a3c4; --edge: #2a2b45; --accent: #8a8fff; --warn: #ffb3dc; --ok: #7cf0c8; } }
body { margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.6 'Segoe UI', system-ui, sans-serif; }
main { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 22px; margin: 0 0 4px; } h2 { font-size: 15px; color: var(--muted); margin: 24px 0 8px; font-weight: 600; }
.card { background: var(--card); border: 1px solid var(--edge); border-radius: 12px; padding: 12px 16px; }
.when { color: var(--muted); font-size: 13px; }
table { width: 100%; border-collapse: collapse; } th, td { text-align: left; padding: 6px 4px; border-bottom: 1px solid var(--edge); vertical-align: top; }
th { font-weight: 500; color: var(--muted); width: 45%; }
ul { margin: 0; padding-left: 20px; } li { margin: 4px 0; }
.problems .urgent, .problems .warning, .down { color: var(--warn); } .ok, .up { color: var(--ok); } .problems .info { color: var(--accent); }
pre { white-space: pre-wrap; font: 12px/1.5 Consolas, monospace; color: var(--muted); margin: 0; }
</style></head><body><main>
<h1>$title</h1><div class="when">JobRadar watchdog, $now</div>
<h2>Needs attention</h2><div class="card">$problemList</div>
<h2>This computer</h2><div class="card"><table>$table</table></div>
$(if ($cpu) { "<h2>Most CPU since the last check</h2><div class=""card""><ul>$cpu</ul></div>" })
$(if ($leaks) { "<h2>Memory or handles growing</h2><div class=""card""><ul>$leaks</ul></div>" })
$(if ($services) { "<h2>Services</h2><div class=""card""><ul>$services</ul></div>" })
<h2>Recent log</h2><div class="card"><pre>$log</pre></div>
</main></body></html>
"@
  Write-TextFile -Path $Path -Text $html
}
