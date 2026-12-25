# WriteChainBlocks.ps1: the chain step per stop block, with resume.
#
# First requests the list of the blocks whose cache is still missing (PublicTransport_Prep/PT_Chains_Blocks/ToDo_List,
# written to batch_log\chain_blocks_todo.txt; a block counts as done when its <n>of<N>.done exists, which the model writes
# after the parquet of the block is complete) and then calculates them in portions of BatchSize blocks per GeoDmsRun. Each
# portion is a separate process, so that memory is freed between the portions; an interrupted or failed chain step continues
# at the next call with the first block without a cache. With ModelParameters/Advanced/PT_Chains_PerBlock FALSE the list
# holds instead the writer of the one cache (ChainGeneration_Single/Write) while that cache is missing.
#
# Call (by UpdateAll.cmd chains): WriteChainBlocks.ps1 -Exe <GeoDmsRun.exe> -Cfg <cfg\main.dms> -LogDir <batch_log>
#   -BatchSize  blocks per GeoDmsRun (default 0: 20 for the whole model, 1 for an OD pair). The blocks of a portion share
#               only the start-up, so the size makes little difference to the calculation time; a block that needs more
#               memory than the machine has pages whatever the portion size. An OD pair calculates each block in a
#               process of its own, because its blocks hold the stops near the origin, often busy ones, so that a block of
#               a pair can need far more memory than a block of the whole model.
#   -MaxBlocks  at most this many blocks in this call (0 = all; for testing)
#   -Tag        appended to the names of the log and console files (UpdateAll.cmd passes none: the chain cache is shared
#               by the public transport components, so its step carries no component)
#   -Status     a file to which every progress line is appended as well (UpdateAll.cmd: batch_log\UpdateAll_status.txt)
# Exit code 0 when all blocks have a cache (or MaxBlocks is reached), otherwise 1; a failed GeoDmsRun call also prints its
# error messages (ShowGeoDmsErrors.ps1).
param(
	[Parameter(Mandatory=$true)][string]$Exe,
	[Parameter(Mandatory=$true)][string]$Cfg,
	[Parameter(Mandatory=$true)][string]$LogDir,
	[int]$BatchSize = 0,
	[int]$MaxBlocks = 0,
	[string]$Tag = '',
	[string]$Status = ''
)
$ErrorActionPreference = 'Stop'
$todoFile = Join-Path $LogDir 'chain_blocks_todo.txt'
$todoItem = '/NetworkSetup/PublicTransport_Prep/PT_Chains_Blocks/ToDo_List'
$showErrors = Join-Path $PSScriptRoot 'ShowGeoDmsErrors.ps1'
function Say($m) { $l = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m; if ($Status -ne '') { Add-Content -Path $Status -Value $l }; $l }

function Get-ToDo {
	if (Test-Path $todoFile) { Remove-Item $todoFile }
	$p = Start-Process -FilePath $Exe -ArgumentList @("/L$LogDir\UpdateAll_chains_todo$Tag.log", $Cfg, '@statistics', $todoItem) -PassThru -Wait -WindowStyle Hidden -RedirectStandardOutput "$LogDir\UpdateAll_chains_todo$Tag.txt"
	if ($p.ExitCode -ne 0 -or -not (Test-Path $todoFile)) {
		& $showErrors -Path "$LogDir\UpdateAll_chains_todo$Tag.txt" | Out-Host   # Out-Host: the output of a function would otherwise become part of its result
		throw "the list of missing blocks was not made (exit $($p.ExitCode)), see $LogDir\UpdateAll_chains_todo$Tag.log"
	}
	return @(Get-Content $todoFile | Where-Object { $_.Trim() -ne '' })
}

$todo = @(Get-ToDo)   # @(): otherwise a list with one line (an OD pair with one block) becomes a string, and $todo[0..0] its first character
# The number of stop blocks is in the names of their writers, .../Block_<n>of<N>/Write, for an OD pair OD_Chains/PerBlock/Block_<n>of<N>/Write.
$nAll = if ($todo.Count -gt 0 -and $todo[0] -match 'of(\d+)/Write$') { [int]$Matches[1] } else { 0 }
if ($BatchSize -le 0) { $BatchSize = if ($todo.Count -gt 0 -and $todo[0] -match '/OD_Chains/') { 1 } else { 20 } }
# The signature is that of the whole cache folder, so the cache with the current signature is complete, missing or, after an
# interrupted run, partly there.
if ($todo.Count -eq 0) {
	Say 'chain step per block: the chain cache with the current signature is complete, nothing to calculate'
} elseif ($todo.Count -eq $nAll) {
	Say ("chain step per block: there is no chain cache with the current signature yet, all {0} stop blocks are calculated" -f $nAll)
} elseif ($nAll -gt 0) {
	Say ("chain step per block: the chain cache with the current signature is partly there, {0} of {1} stop blocks are done and the other {2} are calculated" -f ($nAll - $todo.Count), $nAll, $todo.Count)
} else {
	Say ("chain step per block: the chain cache with the current signature is not complete, {0} writers to calculate" -f $todo.Count)
}
if ($MaxBlocks -gt 0 -and $todo.Count -gt $MaxBlocks) { $todo = $todo[0..($MaxBlocks - 1)] }
$nb = [Math]::Ceiling($todo.Count / [double]$BatchSize)
$total = [Diagnostics.Stopwatch]::StartNew()
for ($b = 0; $b -lt $nb; $b++) {
	$part = $todo[($b * $BatchSize)..([Math]::Min(($b + 1) * $BatchSize, $todo.Count) - 1)]
	$items = @(); foreach ($it in $part) { $items += '@statistics'; $items += $it }
	$sw = [Diagnostics.Stopwatch]::StartNew()
	$out = Join-Path $LogDir ('UpdateAll_chains{0}_b{1:000}.txt' -f $Tag, ($b + 1))
	$p = Start-Process -FilePath $Exe -ArgumentList (@("/L$LogDir\UpdateAll_chains$Tag.log", $Cfg) + $items) -PassThru -Wait -WindowStyle Hidden -RedirectStandardOutput $out
	# the expected remaining time: the mean time of the portions so far times the portions still to go
	$left = [TimeSpan]::FromSeconds($total.Elapsed.TotalSeconds / ($b + 1) * ($nb - $b - 1))
	Say ("portion {0}/{1}: {2} blocks, exit {3}, {4:N0} s; about {5:%h} h {5:mm} min to go" -f ($b + 1), $nb, $part.Count, $p.ExitCode, $sw.Elapsed.TotalSeconds, $left)
	if ($p.ExitCode -ne 0) { Say "FAILED, see $out and $LogDir\UpdateAll_chains$Tag.log"; & $showErrors -Path $out; exit 1 }
}
$rest = @(Get-ToDo)
Say ("done: {0} blocks still without a cache" -f $rest.Count)
if ($rest.Count -eq 0 -or $MaxBlocks -gt 0) { exit 0 } else { exit 1 }
