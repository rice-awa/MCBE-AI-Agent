# Windows PowerShell 5.1+   .\start.ps1 [--port 25566] [--audit-port 9000]
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $venv = if ($env:VENV_DIR) { $env:VENV_DIR } else { '.venv' }
    $bin = if ($env:OS -eq 'Windows_NT') { 'Scripts/python.exe' } else { 'bin/python' }
    $python = Join-Path $venv $bin
    $index = if ($env:PIP_INDEX) { $env:PIP_INDEX } else { 'https://pypi.tuna.tsinghua.edu.cn/simple' }
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue

    $fresh = -not (Test-Path -LiteralPath $python -PathType Leaf)
    if ($fresh) {
        Write-Host "[start] 创建虚拟环境 $venv"
        if ($uv) {
            & $uv.Source venv --python 3.12 $venv
        } elseif (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
            py -3 -m venv $venv
        } else {
            python -m venv $venv
        }
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    }
    & $python -c 'import sys; sys.exit(sys.version_info < (3, 11))'
    if ($LASTEXITCODE) { throw "请使用 Python 3.11 或更高版本创建 $venv" }

    # 与 start.sh 共用依赖同步标记，安装成功后才写入。
    $stamp = Join-Path $venv '.requirements.sha256'
    $wanted = (Get-FileHash -LiteralPath requirements.txt -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($fresh -or !(Test-Path -LiteralPath $stamp) -or (Get-Content -LiteralPath $stamp -Raw) -ne $wanted) {
        Write-Host '[start] 正在同步依赖'
        if ($uv) {
            & $uv.Source pip install --python $python -r requirements.txt -i $index
        } else {
            & $python -m pip install -r requirements.txt -i $index
        }
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        Set-Content -LiteralPath $stamp -Value $wanted -Encoding Ascii -NoNewline
    }

    & $python -m config.initialization
    if ($LASTEXITCODE) { exit $LASTEXITCODE }

    $level = if ($env:LOG_LEVEL) { $env:LOG_LEVEL } else { 'INFO' }
    & $python cli.py serve --log-level $level --audit @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
