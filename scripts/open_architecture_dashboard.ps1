param(
    [switch]$NoRefresh,
    [switch]$NoBrowser,
    [switch]$NoLauncher,
    [switch]$NoTunnels,
    [int]$LauncherPort = 18025,
    [int]$FallbackLauncherPort = 18026,
    [int]$CrmPrimaryPort = 8020,
    [int]$CrmFallbackPort = 18020,
    [int]$StoreLocalPort = 8010,
    [int]$StoreProxyPort = 8080,
    [int]$StoreTunnelPort = 18080,
    [string]$SshHost = "beike-server",
    [string]$LogDir = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$generator = Join-Path $scriptDir "generate_architecture_dashboard.py"
$dashboardHtml = Join-Path $repoRoot "docs\architecture-dashboard.html"

function Show-ErrorPopup {
    param([string]$Message)
    try {
        $ws = New-Object -ComObject WScript.Shell
        $null = $ws.Popup($Message, 0, "BeikeMicroservice 管理工作台", 16)
    } catch {
        Write-Error $Message
    }
}

function Resolve-PythonCommand {
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
    if ($pyLauncher) {
        return @{ Exe = $pyLauncher; PrefixArgs = @("-3") }
    }
    $venvPy = Join-Path $repoRoot "services\crm_connector\.venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        return @{ Exe = $venvPy; PrefixArgs = @() }
    }
    $pythonExe = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
    if ($pythonExe) {
        return @{ Exe = $pythonExe; PrefixArgs = @() }
    }
    return $null
}

if (-not $NoRefresh) {
    if (-not (Test-Path $generator)) {
        Show-ErrorPopup ("未找到看板生成脚本：{0}" -f $generator)
        exit 1
    }

    $pyCmd = Resolve-PythonCommand
    if ($null -eq $pyCmd) {
        Show-ErrorPopup "未找到可用的 Python 3 环境（py.exe / python.exe），无法刷新架构看板。"
        exit 1
    }

    $argList = @()
    $argList += $pyCmd.PrefixArgs
    $argList += $generator
    $argList += "--output"
    $argList += $dashboardHtml

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $pyCmd.Exe
    $psi.WorkingDirectory = $repoRoot
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.Arguments = (($argList | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' ')

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    $null = $proc.Start()
    $stdout = $proc.StandardOutput.ReadToEnd()
    $stderr = $proc.StandardError.ReadToEnd()
    $proc.WaitForExit()

    if ($proc.ExitCode -ne 0) {
        $detail = if ($stderr.Trim()) { $stderr.Trim() } elseif ($stdout.Trim()) { $stdout.Trim() } else { "未知错误" }
        Show-ErrorPopup ("刷新项目架构看板失败（退出码 {0}）：`n{1}" -f $proc.ExitCode, $detail)
        exit $proc.ExitCode
    }
}

if (-not (Test-Path $dashboardHtml)) {
    Show-ErrorPopup ("未找到生成的看板页面：{0}" -f $dashboardHtml)
    exit 1
}

function Test-PortListening {
    param([int]$Port)
    if ($Port -le 0) { return $false }
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return ($null -ne $conn)
}

function Invoke-LoopbackGet {
    param(
        [int]$Port,
        [string]$Path,
        [int]$TimeoutMs = 1200
    )
    if (-not (Test-PortListening -Port $Port)) {
        return $null
    }
    $uri = ("http://127.0.0.1:{0}{1}" -f $Port, $Path)
    $req = [System.Net.HttpWebRequest]::Create($uri)
    $req.Method = "GET"
    $req.Proxy = $null
    $req.AllowAutoRedirect = $false
    $req.Timeout = $TimeoutMs
    $req.ReadWriteTimeout = $TimeoutMs
    $resp = $null
    try {
        $resp = $req.GetResponse()
        $stream = $resp.GetResponseStream()
        $reader = New-Object System.IO.StreamReader($stream, [System.Text.Encoding]::UTF8)
        $body = $reader.ReadToEnd()
        $reader.Close()
        return @{ StatusCode = [int]$resp.StatusCode; Body = $body }
    } catch [System.Net.WebException] {
        $errResp = $_.Exception.Response
        if ($null -ne $errResp) {
            $code = [int]$errResp.StatusCode
            $errResp.Close()
            return @{ StatusCode = $code; Body = "" }
        }
        return $null
    } catch {
        return $null
    } finally {
        if ($null -ne $resp) { $resp.Close() }
    }
}

function Get-LoopbackHealthService {
    param(
        [int]$Port,
        [int]$TimeoutMs = 1200
    )
    $res = Invoke-LoopbackGet -Port $Port -Path "/api/v1/health" -TimeoutMs $TimeoutMs
    if ($null -eq $res -or $res.StatusCode -ne 200 -or -not $res.Body) {
        return $null
    }
    try {
        $json = $res.Body | ConvertFrom-Json
        if ($null -ne $json -and $json.service) {
            return [string]$json.service
        }
    } catch {
        return $null
    }
    return $null
}

function Test-WorkbenchLauncherReady {
    param([int]$Port, [datetime]$SourceChangedAt)
    if ($Port -le 0) { return $false }

    $listener = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $listener) { return $false }
    $process = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
    if ($null -eq $process -or $process.StartTime.ToUniversalTime() -lt $SourceChangedAt) {
        return $false
    }

    $healthRes = Invoke-LoopbackGet -Port $Port -Path "/health" -TimeoutMs 1200
    if ($null -eq $healthRes -or $healthRes.StatusCode -ne 200 -or -not $healthRes.Body) {
        return $false
    }
    try {
        $hJson = $healthRes.Body | ConvertFrom-Json
        if (-not ($hJson.ok -eq $true -and $hJson.service -eq "enterprise-launcher" -and $hJson.workbench -eq $true)) {
            return $false
        }
    } catch {
        return $false
    }

    $statusRes = Invoke-LoopbackGet -Port $Port -Path "/api/v1/workbench/services/status" -TimeoutMs 3500
    if ($null -eq $statusRes -or $statusRes.StatusCode -ne 200 -or -not $statusRes.Body) {
        return $false
    }
    try {
        $sJson = $statusRes.Body | ConvertFrom-Json
        if ($null -eq $sJson -or $null -eq $sJson.workbench -or $sJson.workbench.reachable -ne $true -or $null -eq $sJson.resolved) {
            return $false
        }
    } catch {
        return $false
    }

    $htmlRes = Invoke-LoopbackGet -Port $Port -Path "/docs/architecture-dashboard.html" -TimeoutMs 1500
    return ($null -ne $htmlRes -and $htmlRes.StatusCode -eq 200)
}

function Resolve-SshExecutable {
    $sshCmd = Get-Command ssh.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1
    if ($sshCmd) {
        return $sshCmd
    }
    $fallbackSsh = "$env:WINDIR\System32\OpenSSH\ssh.exe"
    if (Test-Path -LiteralPath $fallbackSsh) {
        return $fallbackSsh
    }
    return $null
}

function Ensure-WorkbenchTunnels {
    $crmStatus = "unavailable"
    $storeStatus = "unavailable"
    $pending = @()

    if ((Get-LoopbackHealthService -Port $CrmPrimaryPort) -eq "crm_connector") {
        $crmStatus = ("reused_{0}" -f $CrmPrimaryPort)
    } elseif (($CrmFallbackPort -gt 0) -and ((Get-LoopbackHealthService -Port $CrmFallbackPort) -eq "crm_connector")) {
        $crmStatus = ("reused_{0}" -f $CrmFallbackPort)
    } else {
        $crmTargetPort = 0
        if (-not (Test-PortListening -Port $CrmPrimaryPort)) {
            $crmTargetPort = $CrmPrimaryPort
        } elseif (($CrmFallbackPort -gt 0) -and (-not (Test-PortListening -Port $CrmFallbackPort))) {
            $crmTargetPort = $CrmFallbackPort
        }
        if ($crmTargetPort -gt 0) {
            $pending += @{
                Kind = "crm"
                LocalPort = $crmTargetPort
                RemotePort = 8020
                ExpectedService = "crm_connector"
                Process = $null
                Done = $false
                Status = "unavailable"
            }
        } else {
            $crmStatus = "port_conflict"
        }
    }

    if ((Get-LoopbackHealthService -Port $StoreLocalPort) -eq "store_media") {
        $storeStatus = ("reused_{0}" -f $StoreLocalPort)
    } elseif ((Get-LoopbackHealthService -Port $StoreProxyPort) -eq "store_media") {
        $storeStatus = ("reused_{0}" -f $StoreProxyPort)
    } elseif (($StoreTunnelPort -gt 0) -and ((Get-LoopbackHealthService -Port $StoreTunnelPort) -eq "store_media")) {
        $storeStatus = ("reused_{0}" -f $StoreTunnelPort)
    } elseif ($StoreTunnelPort -le 0) {
        $storeStatus = "disabled"
    } elseif (Test-PortListening -Port $StoreTunnelPort) {
        $storeStatus = ("port_conflict_{0}" -f $StoreTunnelPort)
    } else {
        $pending += @{
            Kind = "store"
            LocalPort = $StoreTunnelPort
            RemotePort = 8080
            ExpectedService = "store_media"
            Process = $null
            Done = $false
            Status = "unavailable"
        }
    }

    if ($pending.Count -gt 0) {
        $sshExe = Resolve-SshExecutable
        if (-not $sshExe -or -not $SshHost) {
            foreach ($item in $pending) {
                $item.Done = $true
                $item.Status = "ssh_unavailable"
            }
        } else {
            foreach ($item in $pending) {
                $forwardArg = "127.0.0.1:{0}:127.0.0.1:{1}" -f $item.LocalPort, $item.RemotePort
                $sshArgs = @(
                    "-N",
                    "-L", $forwardArg,
                    "-o", "BatchMode=yes",
                    "-o", "ExitOnForwardFailure=yes",
                    "-o", "ConnectTimeout=4",
                    "-o", "ServerAliveInterval=30",
                    "-o", "ServerAliveCountMax=3",
                    "-o", "LogLevel=ERROR",
                    $SshHost
                )
                try {
                    $item.Process = Start-Process -FilePath $sshExe -ArgumentList $sshArgs -WindowStyle Hidden -PassThru
                } catch {
                    $item.Done = $true
                    $item.Status = "ssh_unavailable"
                }
            }

            for ($i = 0; $i -lt 24; $i++) {
                $anyActive = $false
                foreach ($item in $pending) {
                    if ($item.Done) { continue }
                    if ((Get-LoopbackHealthService -Port $item.LocalPort -TimeoutMs 1200) -eq $item.ExpectedService) {
                        $item.Done = $true
                        $item.Status = ("started_{0}" -f $item.LocalPort)
                    } elseif ($null -eq $item.Process -or $item.Process.HasExited) {
                        $item.Done = $true
                        $item.Status = "ssh_unavailable"
                    } else {
                        $anyActive = $true
                    }
                }
                if (-not $anyActive) { break }
                Start-Sleep -Milliseconds 250
            }

            foreach ($item in $pending) {
                if (-not $item.Done) {
                    if ($null -ne $item.Process -and -not $item.Process.HasExited) {
                        Stop-Process -Id $item.Process.Id -Force -ErrorAction SilentlyContinue
                    }
                    $item.Status = "timeout"
                }
            }
        }

        foreach ($item in $pending) {
            if ($item.Kind -eq "crm") { $crmStatus = $item.Status }
            if ($item.Kind -eq "store") { $storeStatus = $item.Status }
        }
    }

    Write-Output ("TUNNEL_CRM: {0}" -f $crmStatus)
    Write-Output ("TUNNEL_STORE: {0}" -f $storeStatus)
}

function Format-WindowsCommandArg {
    param([AllowEmptyString()][string]$Value)
    if ($null -eq $Value -or $Value.Length -eq 0) {
        return '""'
    }
    $escaped = $Value -replace '(\\*)"', '$1$1\"'
    $escaped = $escaped -replace '(\\+)$', '$1$1'
    return ('"{0}"' -f $escaped)
}

function Ensure-EnterpriseLauncher {
    param(
        [int]$PrimaryPort,
        [int]$FallbackPort,
        [string]$DashboardFile
    )
    $launcherScript = Join-Path $scriptDir "enterprise_launcher.py"
    if (-not (Test-Path -LiteralPath $launcherScript)) {
        return 0
    }

    # The launcher loads its entry catalog and browser code when the process starts.
    $browserModuleDir = Join-Path $repoRoot "services\crm_connector\app\application"
    $launcherSources = @(
        $launcherScript
        (Join-Path $browserModuleDir "enterprise_entries.py")
        (Join-Path $browserModuleDir "workbench_browser.py")
    )
    $sourceChangedAt = Get-Item -LiteralPath $launcherSources |
        Sort-Object LastWriteTimeUtc -Descending |
        Select-Object -First 1 -ExpandProperty LastWriteTimeUtc

    $candidates = @($PrimaryPort)
    if ($FallbackPort -gt 0 -and $FallbackPort -ne $PrimaryPort) {
        $candidates += $FallbackPort
    }

    $venvPy = Join-Path $repoRoot "services\crm_connector\.venv\Scripts\python.exe"
    $resolvedLogDir = if ($LogDir) { $LogDir } else { Join-Path $repoRoot "run" }

    foreach ($candidatePort in $candidates) {
        if ($candidatePort -le 0) { continue }
        if (Test-PortListening -Port $candidatePort) {
            if (Test-WorkbenchLauncherReady -Port $candidatePort -SourceChangedAt $sourceChangedAt) {
                return $candidatePort
            }
            continue
        }

        if (-not (Test-Path -LiteralPath $venvPy)) {
            return 0
        }

        New-Item -ItemType Directory -Force -Path $resolvedLogDir | Out-Null
        $logFile = Join-Path $resolvedLogDir ("enterprise_launcher_{0}.log" -f $candidatePort)
        $launcherArgs = @(
            (Format-WindowsCommandArg $launcherScript),
            "--port", "$candidatePort",
            "--dashboard-path", (Format-WindowsCommandArg $DashboardFile),
            "--log-file", (Format-WindowsCommandArg $logFile)
        )
        $proc = Start-Process `
            -FilePath $venvPy `
            -ArgumentList $launcherArgs `
            -WorkingDirectory $repoRoot `
            -WindowStyle Hidden `
            -PassThru

        for ($i = 0; $i -lt 24; $i++) {
            Start-Sleep -Milliseconds 250
            if (Test-WorkbenchLauncherReady -Port $candidatePort -SourceChangedAt $sourceChangedAt) {
                return $candidatePort
            }
            if ($proc.HasExited) {
                break
            }
        }
        if (-not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    return 0
}

$openTarget = $dashboardHtml
if (-not $NoLauncher) {
    if (-not $NoTunnels) {
        Ensure-WorkbenchTunnels
    } else {
        Write-Output "TUNNEL_CRM: skipped"
        Write-Output "TUNNEL_STORE: skipped"
    }
    $activePort = Ensure-EnterpriseLauncher -PrimaryPort $LauncherPort -FallbackPort $FallbackLauncherPort -DashboardFile $dashboardHtml
    if ($activePort -gt 0) {
        $openTarget = ("http://127.0.0.1:{0}/docs/architecture-dashboard.html" -f $activePort)
    }
}

Write-Output ("ARCH_DASHBOARD_READY: {0}" -f $openTarget)
if (-not $NoBrowser) {
    Start-Process -FilePath $openTarget
}
