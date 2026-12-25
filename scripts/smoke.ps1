# MineVoice non-interactive smoke test for Windows 10/11
$ErrorActionPreference = "Stop"

Write-Host "== MineVoice Smoke Test =="

uv run minevoice --version
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

uv run minevoice --no-ui
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$py = @"
from minevoice.tools.catalog import build_default_registry

reg = build_default_registry()
errors = reg.validate_all_schemas()
assert not errors, f"Schema validation errors: {errors}"
status = reg.execute("get_system_status", {})
assert status.ok, status.error
listing = reg.execute("list_directory", {"path": "."})
assert listing.ok, listing.error
print(f"Verified {len(reg.list_tools())} tools successfully.")
"@

uv run python -c $py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Smoke test completed cleanly."
