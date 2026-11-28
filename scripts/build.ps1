# Configure and build with clang-cl + Ninja. No Visual Studio IDE: only the VS 2022
# Build Tools' MSVC headers/libs, loaded from vcvars64.bat into this process.
#
#   powershell -File scripts/build.ps1 [-Rsx d3d12|null|vulkan] [-Config Release] [-Clean]
param(
    [ValidateSet("d3d12", "null", "vulkan")] [string]$Rsx = "d3d12",
    [string]$Config = "Release",
    [switch]$Clean
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "VS 2022 Build Tools with the C++ x64 toolset not found" }
$vcvars = Join-Path $vs "VC\Auxiliary\Build\vcvars64.bat"
cmd /c "`"$vcvars`" >nul && set" | ForEach-Object {
    if ($_ -match "^([^=]+)=(.*)$") { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], "Process") }
}

$llvm = "C:\Program Files\LLVM\bin"
$env:Path = "$llvm;" + [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
            [Environment]::GetEnvironmentVariable("Path", "User") + ";" + $env:Path
if (-not $env:VULKAN_SDK) { $env:VULKAN_SDK = [Environment]::GetEnvironmentVariable("VULKAN_SDK", "Machine") }

$build = Join-Path $root "build\$Rsx"
if ($Clean -and (Test-Path $build)) { Write-Host "removing $build"; Remove-Item -Recurse -Force $build }

$py = Join-Path $root ".venv\Scripts\python.exe"
cmake -S $root -B $build -G Ninja `
    "-DCMAKE_BUILD_TYPE=$Config" `
    "-DCMAKE_C_COMPILER=$llvm\clang-cl.exe" "-DCMAKE_CXX_COMPILER=$llvm\clang-cl.exe" `
    "-DCMAKE_LINKER=$llvm\lld-link.exe" `
    "-DPython3_EXECUTABLE=$py" `
    "-DBLACKLIST_RSX=$Rsx"
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cmake --build $build
exit $LASTEXITCODE
