# DeviceKit - dev helper
#
# Usage:
#   .\dev.ps1              Start backend + frontend in this terminal
#   .\dev.ps1 backend      Start only the backend (in this window)
#   .\dev.ps1 frontend     Start only the frontend (in this window)
#   .\dev.ps1 test         Run backend tests (extra args go to pytest)
#   .\dev.ps1 test -k ai   e.g. only tests matching "ai"

param(
    [Parameter(Position = 0)]
    [ValidateSet('dev', 'backend', 'frontend', 'test')]
    [string]$Command = 'dev',

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$root = $PSScriptRoot
$interpreter = 'python'
if (!$env:VIRTUAL_ENV -and (Test-Path -LiteralPath "$root\backend\.venv\Scripts\python.exe")) {
    $interpreter = "$root\backend\.venv\Scripts\python.exe"
}

# Add ADB to PATH if not already available
if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    $adbDirs = @(
        'C:\Program Files (x86)\Android\android-sdk\platform-tools',
        "$env:LOCALAPPDATA\Android\Sdk\platform-tools"
    )
    foreach ($dir in $adbDirs) {
        if (Test-Path "$dir\adb.exe") {
            $env:PATH = "$env:PATH;$dir"
            break
        }
    }
}

switch ($Command) {
    'test' {
        Push-Location "$root\backend"
        try {
            python -m pytest tests/ @Rest
            exit $LASTEXITCODE
        }
        finally {
            Pop-Location
        }
    }
    'backend' {
        Set-Location "$root\backend"
        & $interpreter app.py
    }
    'frontend' {
        Set-Location "$root\frontend"
        npm run dev
    }
    'dev' {
        Write-Host 'Starting DeviceKit dev servers...'
        Write-Host ''
        Write-Host '  Backend  : http://localhost:7317'
        Write-Host '  Frontend : http://localhost:7318'
        Write-Host ''

        $backend = Start-Process -FilePath $interpreter -WorkingDirectory "$root\backend" -ArgumentList 'app.py' -NoNewWindow -PassThru
        try {
            for ($i = 0; $i -lt 30; $i++) {
                if ($backend.HasExited) { throw "Backend exited with code $($backend.ExitCode)" }
                try {
                    $null = Invoke-WebRequest -Uri 'http://127.0.0.1:7317/health' -TimeoutSec 2 -UseBasicParsing
                    break
                } catch {
                    Start-Sleep -Seconds 1
                }
            }
            Write-Host 'Press Ctrl+C to stop both servers.'
            npm.cmd --prefix "$root\frontend" run dev
        } finally {
            if (!$backend.HasExited) {
                if ($PSVersionTable.PSVersion.Major -ge 7) { $backend.Kill($true) }
                else { taskkill.exe /PID $backend.Id /T /F | Out-Null }
            }
            $backend.Dispose()
        }
    }
}
