$S = 'C:\Users\Admin\AppData\Local\Temp\claude\a48a33c94874eca9\9a11d31a-1d91-4f36-a20e-fe30e275b3d9\scratchpad\tests_0312'
$repo = 'D:\Program Files\Contract_DL'
$envf = "$S\web.env"; $out = "$S\pg_group1.txt"
docker inspect riskdl_web -f '{{range .Config.Env}}{{println .}}{{end}}' | Where-Object { $_ -and $_ -notmatch '^(PATH|HOME|HOSTNAME|LANG|GPG_KEY|PYTHON_)' } | Set-Content -Encoding ascii $envf
$labels = [ordered]@{ 'contract.contracts'='contract.contracts'; 'ai.ai_summary'='ai.ai_summary'; 'test_summary_*'='ai.ai_extract.tests.test_summary_job ai.ai_extract.tests.test_summary_lab ai.ai_extract.tests.test_summary_limits'; 'contract.accounts'='contract.accounts'; 'contract.approvals'='contract.approvals'; 'contract.core shared'='contract.core shared' }
"commit $(git -C $repo rev-parse --short HEAD), PostgreSQL trong container riskdl-web-local, $(Get-Date -Format 'dd/MM/yyyy HH:mm')" | Set-Content -Encoding utf8 $out
foreach ($k in $labels.Keys) {
  $r = cmd /c "docker run --rm --network riskdl-net --env-file `"$envf`" -v `"${repo}:/app`" -w /app riskdl-web-local python manage.py test $($labels[$k]) --noinput 2>&1"
  Add-Content -Encoding utf8 $out ("$k | " + (($r | Select-String '^Ran \d+' | Select-Object -Last 1).Line) + " | " + (($r | Select-String '^(OK|FAILED)' | Select-Object -Last 1).Line))
}
$r = cmd /c "docker run --rm --network riskdl-net --env-file `"$envf`" -e DB_NAME=workflow_db -v `"$repo\workflow_service:/app`" -v `"$repo\shared:/app/shared`" -w /app riskdl-web-local python manage.py test --noinput 2>&1"
Add-Content -Encoding utf8 $out ("workflow_service | " + (($r | Select-String '^Ran \d+' | Select-Object -Last 1).Line) + " | " + (($r | Select-String '^(OK|FAILED)' | Select-Object -Last 1).Line))
Remove-Item $envf
