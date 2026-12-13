<#
    First-run setup.

    The old setup did `pip install` and then printed a diagnostic saying Ollama
    was not responding — true, unhelpful, and a dead end for anyone who does not
    already know what Ollama is. This does the whole job: checks Python, installs
    the dependencies, installs and starts Ollama if it is missing, and pulls as
    many models as the user actually wants.

    Nothing is installed or downloaded without being told what it is and how big
    it is first. The model sets exist because pulling everything is 30 GB, which
    is not a reasonable default for someone who just wants to try it.
#>

# Continue, not Stop, on purpose. Under Windows PowerShell 5.1 a native
# program that writes anything to stderr — a pip notice, a harmless torch
# warning — becomes a terminating error when Stop is set and the stream is
# redirected. That killed an earlier version of this script halfway through
# installing PyTorch. Every step below checks its own result instead.
$ErrorActionPreference = 'Continue'
Set-Location -Path $PSScriptRoot

$MinPython = [version]'3.10'
$OllamaHost = 'http://127.0.0.1:11434'

# name, tag, gigabytes, what it is for
$Models = @(
    @{ Name = 'qwen3';            Tag = '8b';     GB = 5.2; Tier = 1; For = 'daily work: replies, tools, timers, apps' }
    @{ Name = 'qwen2.5vl';        Tag = '7b';     GB = 6.0; Tier = 2; For = 'reading the screen, pictures and scanned pages' }
    @{ Name = 'nomic-embed-text'; Tag = 'latest'; GB = 0.3; Tier = 3; For = 'searching the conversation record, if you turn it on' }
)

function Say    ([string]$m) { Write-Host "  $m" }
function Step   ([string]$m) { Write-Host ""; Write-Host "  $m" -ForegroundColor Cyan }
function Good   ([string]$m) { Write-Host "  $m" -ForegroundColor Green }
function Warn   ([string]$m) { Write-Host "  $m" -ForegroundColor Yellow }
function Bad    ([string]$m) { Write-Host "  $m" -ForegroundColor Red }

function Ask-YesNo ([string]$question, [bool]$default = $true) {
    $hint = if ($default) { '[Y/n]' } else { '[y/N]' }
    while ($true) {
        $answer = (Read-Host "  $question $hint").Trim().ToLower()
        if ($answer -eq '')          { return $default }
        if ($answer -in 'y','yes')   { return $true }
        if ($answer -in 'n','no')    { return $false }
    }
}

# Winget installs put things on the machine PATH, which this already-running
# shell will not see. Re-reading both scopes avoids telling the user to open a
# new window halfway through.
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function Have ([string]$command) {
    [bool](Get-Command $command -ErrorAction SilentlyContinue)
}

Write-Host ""
Write-Host "  J.A.R.V.I.S. — setup" -ForegroundColor Cyan
Write-Host "  HiggSoft Industries"
Write-Host ""
Say "This will check what is missing and offer to install it."
Say "Nothing is downloaded without asking first."

# ── Python ──────────────────────────────────────────────────────────────────
Step 'Python'
if (-not (Have 'python')) {
    Bad "Python is not installed."
    if ((Have 'winget') -and (Ask-YesNo 'Install Python 3.12 now?')) {
        winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
        Refresh-Path
    }
    if (-not (Have 'python')) {
        Bad "Install Python 3.12 from python.org, tick 'Add to PATH', then run this again."
        Read-Host "  Press Enter to close"
        exit 1
    }
}

# Built from the parts rather than formatted: a % or a slice inside a
# double-quoted argument trips the Windows PowerShell 5.1 parser, which is the
# interpreter setup.bat actually launches.
$raw = python -c "import sys; v = sys.version_info; print(str(v[0]) + '.' + str(v[1]))"
$pythonVersion = [version]$raw
if ($pythonVersion -lt $MinPython) {
    Bad "Python $pythonVersion is too old; $MinPython or newer is needed."
    Read-Host "  Press Enter to close"
    exit 1
}
Good "Python $pythonVersion"

# ── its own environment ─────────────────────────────────────────────────────
# Everything goes into .venv rather than the system Python. Installing into
# the system one used to drag other people's packages along with it — numpy
# went to 2.x and broke the pins of unrelated tools on the same machine.
Step 'Environment'
$Venv = Join-Path $PSScriptRoot '.venv'
$Py   = Join-Path $Venv 'Scripts\python.exe'

if (-not (Test-Path $Py)) {
    Say "Creating a private Python environment in .venv"
    python -m venv $Venv
    if (-not (Test-Path $Py)) {
        Bad "Could not create the environment."
        Read-Host "  Press Enter to close"
        exit 1
    }
}
Good "Using $Venv"
& $Py -m pip install --upgrade pip --quiet

# ── torch, chosen for this machine's GPU ────────────────────────────────────
# This has to happen before requirements.txt. silero-vad depends on torch, and
# left to itself pip fetches the CPU build from PyPI. Whisper decides whether
# to use the GPU by asking torch, so a CPU torch quietly drops recognition from
# CUDA float16 to CPU int8 — no error, just slower, which is the worst kind.
Step 'GPU'
$torchState = & $Py -W ignore -c "import importlib.util as u; print('none' if u.find_spec('torch') is None else ('cuda' if __import__('torch').cuda.is_available() else 'cpu'))" 2>$null

$hasNvidia = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
if ($hasNvidia) {
    $gpu = (nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Select-Object -First 1)
    Good "NVIDIA GPU: $gpu"
} else {
    Say "No NVIDIA GPU found. Speech recognition will run on the CPU."
}

if ($hasNvidia -and $torchState -ne 'cuda') {
    # cu128 specifically: RTX 50-series cards are compute capability 12.0 and
    # nothing older than CUDA 12.8 can drive them at all.
    Say "Installing PyTorch with CUDA support — about 2.8 GB, once."
    & $Py -m pip install torch --index-url https://download.pytorch.org/whl/cu128 --quiet
    if ($LASTEXITCODE -ne 0) {
        Warn "The CUDA build did not install; recognition will fall back to the CPU."
    }
} elseif (-not $hasNvidia -and $torchState -eq 'none') {
    & $Py -m pip install torch --index-url https://download.pytorch.org/whl/cpu --quiet
}

$torchState = & $Py -W ignore -c "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')" 2>$null
if ($torchState -eq 'cuda') { Good "PyTorch can use the GPU" }
elseif ($hasNvidia)         { Warn "PyTorch cannot see the GPU — recognition will be slower" }

# ── Python packages ─────────────────────────────────────────────────────────
Step 'Dependencies'
Say "Installing Python packages into .venv. A few minutes the first time."
& $Py -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) {
    Bad "Some packages failed to install. The lines above say which."
    Read-Host "  Press Enter to close"
    exit 1
}
Good "Packages installed"

# ── Ollama ──────────────────────────────────────────────────────────────────
Step 'Ollama'
Say "Ollama runs the language models on this machine. Without it the assistant"
Say "can hear and speak, but has nothing to think with."

if (-not (Have 'ollama')) {
    Warn "Ollama is not installed."
    if (-not (Have 'winget')) {
        Bad "winget is unavailable, so it cannot be installed automatically."
        Say "Install it from https://ollama.com/download, then run this again."
        Read-Host "  Press Enter to close"
        exit 1
    }
    if (-not (Ask-YesNo 'Install Ollama now? (about 700 MB)')) {
        Warn "Skipped. The assistant will start but will not be able to answer."
    } else {
        winget install --id Ollama.Ollama --exact --accept-package-agreements --accept-source-agreements
        Refresh-Path
        Start-Sleep -Seconds 3
        if (Have 'ollama') { Good "Ollama installed" } else {
            Bad "The installer ran but ollama is still not on PATH."
            Say "Close this window, open a new one and run setup again."
            Read-Host "  Press Enter to close"
            exit 1
        }
    }
} else {
    Good "Ollama is installed"
}

# ── is it actually serving? ─────────────────────────────────────────────────
function Ollama-Responding {
    try {
        $null = Invoke-RestMethod -Uri "$OllamaHost/api/tags" -TimeoutSec 4
        return $true
    } catch { return $false }
}

if (Have 'ollama') {
    if (-not (Ollama-Responding)) {
        Say "Starting Ollama…"
        Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden
        foreach ($i in 1..15) {
            Start-Sleep -Seconds 1
            if (Ollama-Responding) { break }
        }
    }
    if (Ollama-Responding) { Good "Ollama is running" }
    else { Warn "Ollama is installed but not responding. Start it from the Start menu, then run setup again." }
}

# ── models ──────────────────────────────────────────────────────────────────
if ((Have 'ollama') -and (Ollama-Responding)) {
    Step 'Models'

    $installed = @()
    try { $installed = (Invoke-RestMethod -Uri "$OllamaHost/api/tags").models.name } catch { }

    foreach ($m in $Models) {
        $m.Ref     = "$($m.Name):$($m.Tag)"
        $m.Present = $installed -contains $m.Ref
    }

    $missing = @($Models | Where-Object { -not $_.Present })
    if ($missing.Count -eq 0) {
        Good "Every model is already pulled"
    } else {
        $free = [math]::Round((Get-PSDrive C).Free / 1GB, 1)
        Say "Free space on C: $free GB"
        Write-Host ""

        $sets = @(
            @{ Key = '1'; Tier = 1; Label = 'Just enough to use it' }
            @{ Key = '2'; Tier = 2; Label = 'Recommended — adds vision' }
            @{ Key = '3'; Tier = 3; Label = 'Everything' }
        )
        foreach ($s in $sets) {
            $inSet = @($Models | Where-Object { $_.Tier -le $s.Tier -and -not $_.Present })
            $size  = [math]::Round(($inSet | Measure-Object -Property GB -Sum).Sum, 1)
            $s.Models = $inSet
            Write-Host ("  {0}) {1,-42} {2,5} GB" -f $s.Key, $s.Label, $size)
            foreach ($m in $inSet) { Write-Host ("       {0,-22} {1}" -f $m.Ref, $m.For) -ForegroundColor DarkGray }
        }
        Write-Host "  4) Nothing for now"
        Write-Host ""

        $choice = (Read-Host "  Which? [2]").Trim()
        if ($choice -eq '') { $choice = '2' }

        $chosen = @()
        $set = $sets | Where-Object { $_.Key -eq $choice }
        if ($set) { $chosen = $set.Models }

        if ($chosen.Count -eq 0) {
            Warn "No models pulled. You can run this again later, or 'ollama pull qwen3:8b' yourself."
        } else {
            $needed = [math]::Round(($chosen | Measure-Object -Property GB -Sum).Sum, 1)
            if ($free -lt ($needed + 5)) {
                Warn "That needs about $needed GB and only $free GB is free. Freeing some space first is wise."
                if (-not (Ask-YesNo 'Carry on anyway?' $false)) { $chosen = @() }
            }
            foreach ($m in $chosen) {
                Write-Host ""
                Say "Pulling $($m.Ref) — $($m.GB) GB. This can take a while; it resumes if interrupted."
                ollama pull $m.Ref
                if ($LASTEXITCODE -ne 0) {
                    Warn "$($m.Ref) did not finish. Run setup again to resume it."
                } else {
                    Good "$($m.Ref) ready"
                }
            }
        }
    }
}

# ── report ──────────────────────────────────────────────────────────────────
Step 'Checking everything'
& $Py jarvis.py --diagnose

Write-Host ""
Good "Setup complete. Start it with JARVIS.bat"
Write-Host ""
Read-Host "  Press Enter to close"
