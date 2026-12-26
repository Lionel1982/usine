<#
 USINE : le seul fichier a lancer est usine.cmd (double-clic), a la racine de <USINE_ROOT>.
   usine            demarre toute l'usine (tableau de bord, demandes, boucles de code de tous les projets) et ouvre le navigateur
                    si elle tourne deja : ouvre seulement le navigateur
   usine stop       arrete tout
   usine restart    arrete puis redemarre
   usine status     dit ce qui tourne
 15/12 : une boucle de code lancee seule (tache planifiee « Usine locale », scripts\usine-repo.cmd) prenait le verrou de
 l'usine et scripts\usine.cmd s'arretait sans rien afficher. Ce lanceur arrete ces morceaux isoles et lance l'usine complete.
#>
param([Parameter(Position=0)][ValidateSet('start','stop','status','restart')][string]$Action = 'start')
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$Racine = Split-Path -Parent $MyInvocation.MyCommand.Path
$HomeU  = if ($env:USINE_HOME) { $env:USINE_HOME } else { Join-Path $Racine '.home' }
$Exe    = Join-Path $Racine '.venv\Scripts\usine.exe'
$Url    = 'http://127.0.0.1:8765'
$Log    = Join-Path $HomeU 'usine.log'

function Repond {
  try { Invoke-WebRequest "$Url/api/overview" -UseBasicParsing -TimeoutSec 4 | Out-Null; $true } catch { $false }
}
function Ouvert { try { (Invoke-RestMethod "$Url/api/viewers" -TimeoutSec 4).open } catch { $false } }
function Ancetres {
  $ids = @(); $cur = $PID
  while ($cur -and $ids -notcontains $cur) { $ids += $cur; $cur = (Get-CimInstance Win32_Process -Filter "ProcessId=$cur" -ErrorAction SilentlyContinue).ParentProcessId }
  $ids
}
# tous les processus de CETTE usine (jamais le Studio, ComfyUI ou Ollama) : usine.exe et ses fenetres cmd de relance
function Morceaux {
  $moi = Ancetres
  Get-CimInstance Win32_Process | Where-Object {
    $c = $_.CommandLine
    $c -and ($moi -notcontains $_.ProcessId) -and $c -notmatch 'usine\.ps1|Get-CimInstance' -and (
      ($c -match 'usine\.exe' -and ($c -like "*$Racine*" -or $c -match '^"?\.venv\\Scripts\\usine\.exe')) -or
      # Some launches (notably manual recovery and older scheduled tasks) use
      # the interpreter directly. They are still Usine processes and must be
      # managed here, otherwise an orphan keeps port 8765 and serves another
      # USINE_HOME/database than this checkout.
      ($c -match 'python(?:\.exe)?"?\s+(-m\s+usine\.cli|.*usine\.cli\s+start)') -or
      $c -match 'scripts\\usine(-repo|-boucle)?\.cmd')
  }
}
function TouteLUsine { @(Morceaux | Where-Object { $_.CommandLine -match 'usine\.exe"?\s+start' }).Count -gt 0 }
function Arreter {
  Set-Content -Path (Join-Path $HomeU 'arret_voulu') -Value (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') -Encoding UTF8  # arret voulu : la garde ne relance pas
  $p = @(Morceaux)
  if (-not $p.Count) { Write-Host 'Rien a arreter.'; return }
  # d'abord les fenetres de relance (sinon elles relancent), ensuite l'usine
  foreach ($x in @($p | ? { $_.Name -eq 'cmd.exe' }) + @($p | ? { $_.Name -ne 'cmd.exe' })) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }
  for ($i = 0; $i -lt 10 -and @(Morceaux).Count; $i++) { Start-Sleep -Seconds 1 }
  Write-Host 'Usine arretee.' -ForegroundColor Green
}
function Etat {
  if (Repond) { Write-Host "Usine : EN MARCHE  ($Url)" -ForegroundColor Green } else { Write-Host 'Usine : tableau de bord absent' -ForegroundColor Yellow }
  @(Morceaux) | % { Write-Host ("  PID {0}  {1}" -f $_.ProcessId, $_.CommandLine.Substring(0, [Math]::Min(110, $_.CommandLine.Length))) }
}
function Echec($pourquoi) {
  Write-Host ''
  Write-Host "L'usine n'a pas demarre : $pourquoi" -ForegroundColor Red
  if (Test-Path $Log) { Write-Host "`nDernieres lignes du journal ($Log) :" -ForegroundColor Yellow; Get-Content $Log -Tail 25 -Encoding UTF8 | % { Write-Host "  $_" } }
  Write-Host "`nCopie ce message a Claude si tu ne vois pas la cause." -ForegroundColor Yellow
  exit 1
}
function Demarrer {
  Remove-Item (Join-Path $HomeU 'arret_voulu') -ErrorAction SilentlyContinue
  if (-not (Test-Path $Exe)) { Echec "programme introuvable : $Exe" }
  if ((Repond) -and (TouteLUsine)) { if (Ouvert) { Write-Host 'L''usine tourne deja et le tableau de bord est ouvert : retrouve son onglet.' -ForegroundColor Green } else { Write-Host 'L''usine tourne deja : ouverture du tableau de bord.' -ForegroundColor Green; Start-Process $Url }; return }
  $vieux = @(Morceaux)
  if ($vieux.Count) { Write-Host "Arret de $($vieux.Count) morceau(x) d'usine lance(s) a part (boucle seule ou tableau de bord seul)..."; Arreter }
  $o = Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess
  if ($o) { Echec "le port 8765 est pris par un autre programme (PID $o, $((Get-Process -Id $o -ErrorAction SilentlyContinue).ProcessName))." }
  Write-Host 'Demarrage de l''usine' -NoNewline
  Start-Process cmd.exe -ArgumentList '/c', 'title USINE - ne pas fermer (fermer = arreter l''usine) && scripts\usine.cmd' -WorkingDirectory $Racine -WindowStyle Minimized
  for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep -Seconds 2; Write-Host '.' -NoNewline
    if (Repond) { Write-Host ''; Write-Host "Usine demarree : $Url" -ForegroundColor Green; return }  # l'usine ouvre elle-meme le navigateur si besoin
    if ($i -gt 5 -and -not @(Morceaux).Count) { Echec 'le programme s''est arrete tout de suite.' }
  }
  Echec 'le tableau de bord ne repond toujours pas apres 3 minutes.'
}
switch ($Action) {
  'start'   { Demarrer }
  'stop'    { Arreter }
  'status'  { Etat }
  'restart' { Arreter; Demarrer }
}
