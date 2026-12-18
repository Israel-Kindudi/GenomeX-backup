# GenX bootstrap key management

These scripts manage only the server master token and operator token. They do
not issue client license keys. The current backend does not support
`GENX_LICENSE_PEPPER`, so do not generate or install one with this workflow.

## Generate keys

Run from the production-v3 repository on the operator PC:

```powershell
python scripts\genx-keygen.py master --context "VPS production" --save
python scripts\genx-keygen.py operator --context "VPS production" --save
```

Generated values are stored in the per-user GenX key store with restricted
permissions and are not printed. The master token is 256 random bits; the
operator token is 192 random bits.

## Stage keys on the VPS

The backend loads `/home/administrator/genx_website/backend/.env` as its
systemd `EnvironmentFile`. The installer sends values over SSH stdin, updates
that file atomically, preserves other settings, and creates a restricted
backup. It never places secrets in SSH command arguments or output.

```powershell
python scripts\genx-keyset.py vps --kind master --kind operator --rotate
```

`--rotate` is required when a different value is already installed. A key
rotation also requires restarting processes that use the old value. The
current VPS user does not have passwordless backend-restart permission, so
after staging, run this command in the VPS terminal:

```bash
sudo systemctl restart genx-backend.service
```

Then open a new PowerShell window before starting the master publisher or
operator engine; existing processes keep their old environment. Use
`--restart` only when `sudo -n` restart permission has intentionally been
configured.

## Write an ignored local environment file

To write the latest values into `.env.local` in the current directory without
printing them:

```powershell
python scripts\genx-keyset.py env --kind master --kind operator --rotate
```

The file is merged atomically, restricted to the current user, and existing
settings are preserved. `--rotate` is required to replace different values.

Do not run key generation or installation merely to check configuration. The
current production backend already has `MASTER_TOKEN` and
`GENX_ENGINE_TOKEN` configured; changing either without coordinating the
publisher and engine will cause authentication failures.
