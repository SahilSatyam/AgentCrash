# Three runs with the order lookup in the API description and three without it.
# Usage (from the repository root): ./docs/integration-logs/langchain-requests/run_all.ps1 <python> <output dir>
param([Parameter(Mandatory)][string]$Python, [Parameter(Mandatory)][string]$Out)

$log = "docs/integration-logs/langchain-requests"
New-Item -ItemType Directory -Force $Out | Out-Null
foreach ($case in "lookup", "nolookup") {
    foreach ($n in 1..3) {
        $flags = @()
        if ($case -eq "nolookup") { $flags = @("--no-lookup") }
        & $Python "$log/run.py" "$log/rules-timeout.yaml" "$Out/$case-r$n.jsonl" @flags 2>&1 |
            Out-File "$Out/$case-r$n.log" -Encoding utf8
        & $Python -m agentcrash check --trace "$Out/$case-r$n.jsonl" --verify-chain --scan-pii `
            --invariant duplicate_mutating_effect `
            --invariant "exactly_once:payments.charge" `
            --invariant "bounded_retries:payments.charge,n=1" `
            --report-out "$Out/$case-r$n.verdict.json" 2>&1 |
            Out-File "$Out/$case-r$n.check.txt" -Encoding utf8
        "$case r$n exit=$LASTEXITCODE" | Add-Content "$Out/summary.txt"
    }
}
"done" | Add-Content "$Out/summary.txt"
