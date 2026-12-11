param(
    [string]$ShortcutName = "BeikeMicroservice 管理工作台.lnk"
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$vbsLauncher = Join-Path $scriptDir "open_architecture_dashboard.vbs"
if (-not (Test-Path -LiteralPath $vbsLauncher)) {
    throw ("未找到静默启动脚本：{0}" -f $vbsLauncher)
}

$desktop = [Environment]::GetFolderPath("Desktop")
if (-not $desktop -or -not (Test-Path -LiteralPath $desktop)) {
    throw ("无法定位桌面目录：{0}" -f $desktop)
}

$shortcutPath = Join-Path $desktop $ShortcutName
$wscriptExe = Join-Path $env:WINDIR "System32\wscript.exe"
$arguments = ('//nologo "{0}"' -f $vbsLauncher)
$iconPath = Join-Path $env:WINDIR "System32\shell32.dll"
$iconIndex = 13
$description = "自动刷新并打开 BeikeMicroservice 管理工作台（架构、归档监控、客户地图管理、CRM/门店登录）"

# Use Unicode COM IShellLinkW + IPersistFile so Chinese shortcut names & descriptions
# work reliably even on Windows systems with a non-Chinese legacy ANSI code page.
$cs = @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

public static class UnicodeShortcutHelper {
    [ComImport]
    [Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink { }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("000214F9-0000-0000-C000-000000000046")]
    private interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cchMaxPath, IntPtr pfd, int fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cchMaxName);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cchMaxPath);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cchMaxPath);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cchIconPath, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, int dwReserved);
        void Resolve(IntPtr hwnd, int fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    public static void Save(
        string lnkPath,
        string targetPath,
        string arguments,
        string workingDirectory,
        string description,
        string iconPath,
        int iconIndex,
        int showCmd
    ) {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(targetPath);
        link.SetArguments(arguments);
        link.SetWorkingDirectory(workingDirectory);
        link.SetDescription(description);
        link.SetIconLocation(iconPath, iconIndex);
        link.SetShowCmd(showCmd);
        var file = (IPersistFile)link;
        file.Save(lnkPath, true);
        Marshal.ReleaseComObject(link);
    }

    public static string[] ReadBack(string lnkPath) {
        var link = (IShellLinkW)new ShellLink();
        var file = (IPersistFile)link;
        file.Load(lnkPath, 0);
        var path = new StringBuilder(1024);
        var args = new StringBuilder(2048);
        var wd = new StringBuilder(1024);
        var desc = new StringBuilder(1024);
        var icon = new StringBuilder(1024);
        int idx = 0;
        link.GetPath(path, path.Capacity, IntPtr.Zero, 0);
        link.GetArguments(args, args.Capacity);
        link.GetWorkingDirectory(wd, wd.Capacity);
        link.GetDescription(desc, desc.Capacity);
        link.GetIconLocation(icon, icon.Capacity, out idx);
        Marshal.ReleaseComObject(link);
        return new string[] { path.ToString(), args.ToString(), wd.ToString(), desc.ToString(), icon.ToString() + "," + idx };
    }
}
"@

if (-not ("UnicodeShortcutHelper" -as [type])) {
    Add-Type -TypeDefinition $cs -Language CSharp
}

[UnicodeShortcutHelper]::Save(
    $shortcutPath,
    $wscriptExe,
    $arguments,
    $repoRoot,
    $description,
    $iconPath,
    $iconIndex,
    1
)

$rb = [UnicodeShortcutHelper]::ReadBack($shortcutPath)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[PSCustomObject]@{
    ShortcutPath     = $shortcutPath
    Exists           = (Test-Path -LiteralPath $shortcutPath)
    SizeBytes        = (Get-Item -LiteralPath $shortcutPath).Length
    TargetPath       = $rb[0]
    Arguments        = $rb[1]
    WorkingDirectory = $rb[2]
    Description      = $rb[3]
    IconLocation     = $rb[4]
} | ConvertTo-Json -Depth 2
