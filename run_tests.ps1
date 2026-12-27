# Runs odoo_rewind install/update + test suite in Odoo 20 (Docker).
# Usage:
#   Fresh DB:  powershell -File run_tests.ps1
#   Fast rerun: powershell -File run_tests.ps1 -KeepDb -Update
param(
    [string]$Db = "rewind_test",
    [string]$Modules = "odoo_rewind,sale_management,sale_stock",
    [string]$Tags = "/odoo_rewind",
    [switch]$KeepDb,
    [switch]$Update
)

$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$config = "C:\Users\User\Desktop\odoo-enterprise-docker\odoo20\config"

if (-not $KeepDb) {
    docker exec odoo20_db dropdb -U admin --if-exists $Db | Out-Null
}

$modFlag = if ($Update) { "-u" } else { "-i" }
$modList = if ($Update) { "odoo_rewind" } else { $Modules }

docker run --rm --network odoo20_net `
    -v odoo20_src:/opt/odoo:ro `
    -v "${config}:/etc/odoo:ro" `
    -v "${repo}:/mnt/rewind:ro" `
    local/odoo20-enterprise `
    -c /etc/odoo/odoo.conf `
    --addons-path=/opt/odoo/odoo/addons,/mnt/rewind `
    --data-dir=/tmp/odoo-data `
    --workers=0 --max-cron-threads=0 --http-port=8099 `
    -d $Db $modFlag $modList `
    --test-enable --test-tags $Tags `
    --stop-after-init --log-level=test
exit $LASTEXITCODE
