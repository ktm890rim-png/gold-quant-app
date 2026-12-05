# Windows VPS: MT5 gateway

Run the gateway on the **same Windows VPS and under the same Windows user/session
as the installed MT5 terminal**. Use a complete checkout of this repository, not
an existing trader from another project. This launcher does not start the terminal,
install dependencies, log in to Windows, or connect the Linux backend over a network.
See [the deployment runbook](../README.md) for the topology and current integration gap.

## Install and first paper run

Install the broker's 64-bit MT5 terminal and 64-bit Python 3.12. Open MT5 manually,
log in to a **demo** account, select the broker's exact symbol (including suffix),
and verify quotes/history. In PowerShell, from `C:\gold-quant-app`:

```powershell
py -3.12 -m venv .venv-gateway
& .\.venv-gateway\Scripts\python.exe -m pip install --upgrade pip
& .\.venv-gateway\Scripts\python.exe -m pip install -r .\backend\requirements.txt MetaTrader5
& .\.venv-gateway\Scripts\python.exe -c 'import MetaTrader5, pandas, numpy; print("dependencies OK")'

Remove-Item Env:GOLDQUANT_LIVE -ErrorAction SilentlyContinue
$env:GOLDQUANT_MASTER_LIVE_ENABLED = '0'
$env:GOLDQUANT_DRY_RUN = '1'
$env:GOLDQUANT_SYMBOL = 'XAUUSD'
$env:GOLDQUANT_TIMEFRAME = 'M5'
$env:GOLDQUANT_MT5_SERVER = '<broker demo server>'
$env:GOLDQUANT_MT5_LOGIN = '<demo account number>'
$env:GOLDQUANT_MT5_TERMINAL_PATH = 'C:\Program Files\MetaTrader 5\terminal64.exe'
# Prompt rather than putting a password in shell history or command arguments.
$secret = Read-Host 'MT5 password' -AsSecureString
$credential = New-Object System.Net.NetworkCredential('', $secret)
$env:GOLDQUANT_MT5_PASSWORD = $credential.Password
Remove-Variable credential, secret
$env:GOLDQUANT_STOP_FILE = 'C:\gold-quant-app\gateway.STOP'
$env:GOLDQUANT_PANIC_FILE = 'C:\gold-quant-app\gateway.PANIC'

& .\deploy\windows\Start-Gateway.ps1 -Once
# After reviewing the one-cycle output:
& .\deploy\windows\Start-Gateway.ps1
```

Use `-RepoRoot 'D:\apps\gold-quant-app'` and an absolute `-PythonPath` if paths
are different. No virtualenv activation or global execution-policy change is
required. If script policy blocks execution, use an organization-approved signed
script or a per-process policy allowed by your administrator.

The launcher defaults to paper and pins safe environment values before Python's
`.env` loader runs. It deliberately does **not** parse dotenv files; supply variables
to the launching process. Keep root/backend `.env` files safe as well. A paper run
can use stub quotes when MT5 is unavailable: exit code zero alone does not prove a
working broker connection. Inspect heartbeat, connected status, correct account,
bar freshness, and DRY_RUN mode. Default/all-strategy selection is not owner
approval: explicitly set `GOLDQUANT_STRATEGIES` to reviewed strategy keys.

## Environment and live approval

All variables and defaults are listed in [../README.md](../README.md). MT5 password
is an environment secret; never embed it in this script, task arguments, source,
logs, screenshots, or a container image. Restrict access to the Windows account.
The password remains plaintext in process memory/environment, so isolate this VPS.

Live startup requires **all** of these:

1. Owner has approved the account, strategies, risk settings and production readiness
   checklist in the deployment runbook. Record that approval outside source control.
2. Process environment has exactly `GOLDQUANT_LIVE=1`,
   `GOLDQUANT_MASTER_LIVE_ENABLED=1`, and `GOLDQUANT_DRY_RUN=0`.
3. Owner-authorized operator passes `-OwnerConfirmedLive` to the launcher.

The launcher rejects partial/ambiguous gate settings and checks live dependencies,
required connection environment variables and the terminal executable. It cannot
verify owner identity or broker connectivity in advance. `-OwnerConfirmedLive` is
an explicit operator attestation, not authentication or an API setting. Never add
that switch to the initial paper scheduled task. Restarting without fresh review
must use paper gates; task arguments are not evidence of new owner approval.

## Task Scheduler autostart (paper first)

Create a task named `GoldQuant Gateway Paper` in Windows Task Scheduler:

- **General:** select the dedicated MT5 Windows user; choose **Run only when user
  is logged on** so the gateway shares the interactive terminal session. Do not
  use SYSTEM or require highest privileges by default.
- **Trigger:** at logon for that user; delay 60 seconds to allow MT5 to initialize.
  Configure MT5 to start at that user's logon and verify it restores the intended
  demo account. A disconnected RDP session differs from logging off; test both.
- **Action/program:** `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`.
- **Arguments:** `-NoProfile -File "C:\gold-quant-app\deploy\windows\Start-Gateway.ps1" -RepoRoot "C:\gold-quant-app"`.
- **Start in:** `C:\gold-quant-app` (no quotes in this field).
- **Settings:** restart on failure every minute with a limited retry count;
  **Do not start a new instance** if already running. Disable a fixed runtime
  limit if continuous operation is intended. Enable task history.

An interactive prompt cannot supply a scheduled task password. Provision required
variables to the dedicated user environment via your approved secret provisioning
mechanism before that user logs on (or an approved secret-manager wrapper that
injects process environment). Do not put passwords in task XML/arguments. Existing
logon sessions/tasks may retain old environment values: log off/on or restart the
appropriate session after provisioning, and verify the task's actual mode.
User environment is persistent plaintext configuration, not a secret vault.

This is **logon autostart**, not unattended boot without a desktop. Do not enable
Windows auto-login as part of this runbook. Following a reboot, log in and verify
MT5 and gateway health. Test task start, failure restart, reboot recovery and
single-instance behavior on demo before requesting live operation. Automatic live
restart needs a separate owner-approved operating policy; keep the sample task paper.

## Firewall, observation and shutdown

`run_gateway.py` is a polling process, not an HTTP server. It needs **no new inbound
port**. Allow outbound broker connectivity required by your MT5 installation and
approved HTTPS/AI services only. Restrict RDP to VPN/administrator IPs. Do not open
8000 or invent a public gateway endpoint. A future backend/gateway bridge needs
private networking, authentication, encrypted transport and explicit firewall rules.

Review console output for heartbeat/reconnect, rejects, mode and account. Task
Scheduler history records task execution, not all application output; use approved
log collection with restricted ACLs and rotation, and check logs never contain secrets.
Stop the task before manually starting another copy. In a console use Ctrl+C or
create the configured STOP file; it stops the loop and does **not** close positions.
A PANIC file requests the gateway's panic workflow/close plan; verify actual broker
positions in MT5 and close manually if necessary. Do not assume a plan is a filled
close order. Remove stale STOP/PANIC files only after investigation and approval.
Stopping a process or disabling live gates does not liquidate broker positions.
