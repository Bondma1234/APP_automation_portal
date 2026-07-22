param(
  [Parameter(Mandatory = $true)]
  [string]$AudioPath
)

$ErrorActionPreference = "Stop"
$resolved = (Resolve-Path -LiteralPath $AudioPath).Path
$extension = [System.IO.Path]::GetExtension($resolved).ToLowerInvariant()

if ($extension -eq ".wav") {
  Add-Type -AssemblyName System
  $player = New-Object System.Media.SoundPlayer $resolved
  $player.Load()
  $player.PlaySync()
  return
}

$mciCode = @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class VoiceTestMciAudio {
  [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
  private static extern int mciSendString(string command, StringBuilder buffer, int bufferSize, IntPtr hwndCallback);

  public static void Send(string command) {
    StringBuilder buffer = new StringBuilder(512);
    int result = mciSendString(command, buffer, buffer.Capacity, IntPtr.Zero);
    if (result != 0) {
      throw new Exception("MCI command failed (" + result + "): " + command);
    }
  }
}
"@

Add-Type $mciCode -ErrorAction SilentlyContinue
$alias = "voiceqa_" + [Guid]::NewGuid().ToString("N")
$escaped = $resolved.Replace('"', '""')

try {
  [VoiceTestMciAudio]::Send("open `"$escaped`" alias $alias")
  [VoiceTestMciAudio]::Send("play $alias wait")
} finally {
  try { [VoiceTestMciAudio]::Send("close $alias") } catch { }
}
