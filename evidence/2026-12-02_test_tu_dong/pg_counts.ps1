$S = 'C:\Users\Admin\AppData\Local\Temp\claude\a48a33c94874eca9\8ca95695-25fb-403c-adce-d1254b28c5a2\scratchpad'
$envf = "$S\w100\web.env"; $out = "$S\w100\pg_counts.txt"; $m2 = "$S\merge2"
docker inspect riskdl_web -f '{{range .Config.Env}}{{println .}}{{end}}' | Where-Object { $_ -and $_ -notmatch '^(PATH|HOME|HOSTNAME|LANG|GPG_KEY|PYTHON_)' } | Set-Content -Encoding ascii $envf
$labels = [ordered]@{ 'Quản lí hợp đồng'='contract.contracts'; 'Tóm tắt (ai_summary)'='ai.ai_summary'; 'Tóm tắt (ai_extract)'='ai.ai_extract.tests.test_summary_job ai.ai_extract.tests.test_summary_lab ai.ai_extract.tests.test_summary_limits'; 'ai_extract cả gói'='ai.ai_extract'; 'Phân tích rủi ro'='ai.analysis'; 'Kho luật'='ai.legal_kb'; 'Đánh giá AI'='ai.evaluation'; 'Người dùng, quản trị'='contract.accounts contract.administration'; 'Quy trình duyệt (web)'='contract.approvals'; 'Ký số, sổ cái'='blockchain.ledger'; 'Dùng chung'='contract.core shared' }
"" | Set-Content -Encoding utf8 $out
foreach ($k in $labels.Keys) {
  $r = cmd /c "docker run --rm --network riskdl-net --env-file `"$envf`" -v `"${m2}:/app`" -w /app riskdl-web-local python manage.py test $($labels[$k]) --noinput 2>&1"
  Add-Content -Encoding utf8 $out ("$k | " + (($r | Select-String '^Ran \d+' | Select-Object -Last 1).Line) + " | " + (($r | Select-String '^(OK|FAILED)' | Select-Object -Last 1).Line))
}
foreach ($svc in @(@('workflow_service','workflow_db'), @('blockchain_service','blockchain_db'))) {
  $r = cmd /c "docker run --rm --network riskdl-net --env-file `"$envf`" -e DB_NAME=$($svc[1]) -v `"$m2\$($svc[0]):/app`" -w /app riskdl-web-local python manage.py test --noinput 2>&1"
  Add-Content -Encoding utf8 $out ("$($svc[0]) | " + (($r | Select-String '^Ran \d+' | Select-Object -Last 1).Line) + " | " + (($r | Select-String '^(OK|FAILED)' | Select-Object -Last 1).Line) + " | " + (($r | Select-String 'Error' | Select-Object -First 1).Line))
}
Remove-Item $envf
