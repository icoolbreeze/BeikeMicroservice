param(
    [int]$LocalPort = 8020,
    [int]$FallbackPort = 18020,
    [string]$RemoteHost = "beike-server",
    [int]$RemotePort = 8020,
    [switch]$NoBrowser,
    [switch]$DirectArchive
)

$ErrorActionPreference = "Stop"
$loopback = "127.0.0.1"
$scheme = "http"

function Get-DashboardUri {
    param([int]$Port)
    return ("{0}://{1}:{2}/archive" -f $scheme, $loopback, $Port)
}

function Test-PortListening {
    param([int]$Port)
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return ($null -ne $conn)
}

function Invoke-LoopbackGet {
    param([int]$Port, [string]$Path, [int]$TimeoutMs = 1500)
    if (-not (Test-PortListening -Port $Port)) {
        return $null
    }
    $uri = ("{0}://{1}:{2}{3}" -f $scheme, $loopback, $Port, $Path)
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

function Test-DashboardReady {
    param([int]$Port)
    $hRes = Invoke-LoopbackGet -Port $Port -Path "/api/v1/health" -TimeoutMs 1500
    if ($null -eq $hRes -or $hRes.StatusCode -ne 200 -or -not $hRes.Body) {
        return $false
    }
    try {
        $hJson = $hRes.Body | ConvertFrom-Json
        if ($hJson.service -ne "crm_connector") {
            return $false
        }
    } catch {
        return $false
    }
    $aRes = Invoke-LoopbackGet -Port $Port -Path "/archive" -TimeoutMs 2000
    return ($null -ne $aRes -and $aRes.StatusCode -eq 200 -and ($aRes.Body -match "archive"))
}

function Show-ErrorPopup {
    param([string]$Message)
    try {
        $ws = New-Object -ComObject WScript.Shell
        $null = $ws.Popup($Message, 0, "房源归档看板", 16)
    } catch {
        Write-Error $Message
    }
}

$targetPort = $LocalPort

# 1. Reuse existing healthy tunnel on LocalPort or FallbackPort
if (Test-DashboardReady -Port $LocalPort) {
    $targetPort = $LocalPort
} elseif ((Test-PortListening -Port $LocalPort) -and (Test-DashboardReady -Port $FallbackPort)) {
    $targetPort = $FallbackPort
} else {
    if (Test-PortListening -Port $LocalPort) {
        $targetPort = $FallbackPort
        if (Test-PortListening -Port $FallbackPort) {
            Show-ErrorPopup ("本机端口 {0} 与 {1} 均已被其他程序占用，无法建立看板 SSH 隧道。" -f $LocalPort, $FallbackPort)
            exit 1
        }
    }

    $sshExe = (Get-Command ssh.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1)
    if (-not $sshExe) {
        $sshExe = "$env:WINDIR\System32\OpenSSH\ssh.exe"
    }
    if (-not (Test-Path $sshExe)) {
        Show-ErrorPopup "未找到 ssh.exe，请先安装或启用 Windows OpenSSH 客户端。"
        exit 1
    }

    $forwardArg = "{0}:{1}:{0}:{2}" -f $loopback, $targetPort, $RemotePort
    $sshArgs = @(
        "-N",
        "-L", $forwardArg,
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        $RemoteHost
    )

    $proc = Start-Process -FilePath $sshExe -ArgumentList $sshArgs -WindowStyle Hidden -PassThru

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 400
        if ($proc.HasExited) {
            break
        }
        if (Test-DashboardReady -Port $targetPort) {
            $ready = $true
            break
        }
    }

    if (-not $ready) {
        if (-not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
        Show-ErrorPopup ("无法通过 SSH 连接到 {0} 并打开 {1} 端口的归档看板。请检查网络和 SSH 配置。" -f $RemoteHost, $RemotePort)
        exit 1
    }
}

$url = Get-DashboardUri -Port $targetPort
Write-Output ("DASHBOARD_READY: {0}" -f $url)
if (-not $NoBrowser) {
    $launchTarget = $url
    $archScript = Join-Path $PSScriptRoot "open_architecture_dashboard.ps1"
    if ((-not $DirectArchive) -and ($env:BEIKE_WORKBENCH_NO_LOOP -ne "1") -and (Test-Path -LiteralPath $archScript)) {
        $prevGuard = $env:BEIKE_WORKBENCH_NO_LOOP
        $env:BEIKE_WORKBENCH_NO_LOOP = "1"
        try {
            $wbOut = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $archScript -NoBrowser 2>$null
            $readyLine = ($wbOut | Where-Object { $_ -match "^ARCH_DASHBOARD_READY:\s*(https?://127\.0\.0\.1:\d+/docs/architecture-dashboard\.html)$" } | Select-Object -First 1)
            if ($readyLine -and ($readyLine -match "^ARCH_DASHBOARD_READY:\s*(https?://127\.0\.0\.1:\d+/docs/architecture-dashboard\.html)$")) {
                $launchTarget = ($Matches[1] + "#archive")
                Write-Output ("WORKBENCH_ARCHIVE_READY: {0}" -f $launchTarget)
            }
        } catch {
        } finally {
            if ($null -eq $prevGuard) {
                Remove-Item Env:\BEIKE_WORKBENCH_NO_LOOP -ErrorAction SilentlyContinue
            } else {
                $env:BEIKE_WORKBENCH_NO_LOOP = $prevGuard
            }
        }
    }
    Start-Process $launchTarget
}
