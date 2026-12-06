<#
.SYNOPSIS
    Install the gemini-gpt-collab skill into Antigravity's global skills directory
    ($HOME\.gemini\config\skills\gemini-gpt-collab) so it is automatically discovered
    in every workspace on this machine.
#>
[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $HOME ".gemini\config\skills\gemini-gpt-collab")
)

$ErrorActionPreference = "Stop"

$SkillSource = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TargetParent = Split-Path -Path $TargetDir -Parent

if (-not (Test-Path $TargetParent)) {
    New-Item -ItemType Directory -Path $TargetParent -Force | Out-Null
}

if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
}

Copy-Item -Path $SkillSource -Destination $TargetDir -Recurse -Force

# Remove any Python __pycache__ folders from the installed copy.
Get-ChildItem -Path $TargetDir -Directory -Recurse -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force

Write-Host "Installed gemini-gpt-collab skill globally to: $TargetDir" -ForegroundColor Green
Write-Host "Verify SKILL.md: $(Join-Path $TargetDir 'SKILL.md')"
