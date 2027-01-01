# Deploy Hangar CRM on your VPS

This guide is for a **new, empty CRM** on Ubuntu 26.04.1 LTS, accessed by a
public IPv4 address. It uses your existing Nginx installation, a separate
Gunicorn service, SQLite, and Ollama with `qwen3:4b` on the same VPS.

The CRM will use `https://YOUR_VPS_IP:8443/`. Port 8443 keeps it separate
from existing websites. Existing Nginx configuration still needs a small
change on port 80 for certificate validation. Do not remove or replace
existing sites.

## Before you start

- Have SSH access with sudo and a stable, public IPv4 address. Replace
  `YOUR_VPS_IP` everywhere with that address, without brackets.
- Keep your existing SSH session open while changing Nginx or firewall rules.
  Check which services and ports are already in use:

  ```sh
  sudo nginx -t
  sudo nginx -T
  sudo ss -ltnp
  sudo ufw status verbose
  free -h
  df -h
  ```

- Port 8443 must be free. Public port 80 must reach Nginx for Let's Encrypt
  validation and renewal. Allow 8443 in your VPS provider's firewall and, if
  active, the server firewall. Restrict 8443 to trusted client IPs where
  possible. Preserve SSH access and existing firewall rules; do not enable or
  reset a firewall without checking them. Never expose ports 8001 or 11434.
- The `qwen3:4b` download is about 2.5 GB; running it needs additional RAM
  and disk space alongside the OS and your existing services. CPU-only
  inference may be slow. Confirm VPS capacity before installing it; there is
  no guaranteed minimum for every workload.
- A trusted HTTPS certificate is essential: CRM accounts, API tokens, contact
  data and mailbox credentials must not be sent over public HTTP. This guide
  uses Let's Encrypt's IP certificates, which expire after **six days**.
  Automatic renewal and monitoring are mandatory.
- Run the commands on the VPS unless a step says otherwise. Do not publish
  your environment file, database, backups, media or encryption keys.

## 1. Install the application

Install the basic tools without replacing your existing Nginx or Gunicorn:

```sh
sudo apt update
sudo apt install -y git curl ca-certificates python3 python3-venv openssl
python3 --version
```

Python 3.12 or newer is required. Install `uv` using its
[official instructions](https://docs.astral.sh/uv/getting-started/installation/),
then check `uv --version`. The commands below assume `uv` is available on
your shell's PATH.

Create a dedicated service account and clone the repository:

```sh
sudo useradd --system --user-group --home-dir /srv/hangar-crm \
  --shell /usr/sbin/nologin hangar
sudo git clone https://github.com/julyuio/Hangar-CRM.git /srv/hangar-crm
cd /srv/hangar-crm
sudo cp config/settings.py.example config/settings.py
```

If the repository is private, configure Git authentication securely first.
The clone contains only committed and pushed changes. Your local working
copy currently has uncommitted changes, which will **not** appear on the VPS
unless you deliberately commit and push them or securely transfer the
intended source changes separately. Do not copy your local database, settings,
`.env`, keys, media, or virtual environment for this fresh installation.
Check the version with `git log -1 --oneline` on both machines.

Create the environment and install Gunicorn into it. Gunicorn is not in this
project's dependency manifest, so reinstall it after every `uv sync`:

```sh
cd /srv/hangar-crm
sudo "$(command -v uv)" sync --frozen
sudo "$(command -v uv)" pip install --python /srv/hangar-crm/.venv/bin/python 'gunicorn==23.0.0'
sudo mkdir -p /srv/hangar-crm/media
sudo chown root:hangar /srv/hangar-crm
sudo chmod 775 /srv/hangar-crm
sudo chown hangar:hangar /srv/hangar-crm/media
sudo chmod 750 /srv/hangar-crm/media
```

The service needs write access to the project directory for SQLite and its
journal files, and to `media` for uploads. This simple SQLite layout is best
suited to a small installation; plan for PostgreSQL if concurrency grows.

## 2. Configure secrets and production settings

Create a private configuration directory and generate a unique Django secret
and a separate mailbox encryption key. **Generate these on the VPS; do not
copy the examples or put secrets in Git.**

```sh
sudo install -d -o root -g hangar -m 750 /etc/hangar-crm
sudo sh -c 'umask 077; printf "DJANGO_SECRET_KEY=%s\n" "$(openssl rand -hex 48)" > /etc/hangar-crm/crm.env'
sudo sh -c 'umask 077; /srv/hangar-crm/.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" > /etc/hangar-crm/mailbox.key'
sudo chown root:hangar /etc/hangar-crm/crm.env /etc/hangar-crm/mailbox.key
sudo chmod 640 /etc/hangar-crm/crm.env /etc/hangar-crm/mailbox.key
sudo nano /etc/hangar-crm/crm.env
```

Keep the generated first line and append these lines, replacing the IP:

```ini
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=YOUR_VPS_IP,127.0.0.1
DJANGO_TIME_ZONE=UTC
MAIL_CREDENTIAL_KEY_FILE=/etc/hangar-crm/mailbox.key
ASSISTANT_ENABLED=1
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3:4b
OLLAMA_TIMEOUT=60
```

The file is read by systemd and by the maintenance commands below; keep each
setting in simple `NAME=value` form. You can set your own IANA time zone, such
as `Europe/London`. Retain both keys across restarts and back them up
separately and securely: losing the mailbox key requires users to reconnect
their mailboxes.

Edit `/srv/hangar-crm/config/settings.py`, appending the following to the
end of the copied example:

```python
# Trust this header only because Gunicorn is bound to loopback and Nginx
# overwrites it before forwarding requests.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
```

The example already makes session and CSRF cookies secure when `DEBUG=0`.
Do not expose Gunicorn directly, or allow an untrusted proxy to set the
forwarded-protocol header. Do not use `runserver` in production.

Initialize the empty database and static files. The maintenance command reads
the same environment as the service:

```sh
cd /srv/hangar-crm
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py migrate'
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py createsuperuser'
sudo mkdir -p /srv/hangar-crm/staticfiles
sudo chown hangar:hangar /srv/hangar-crm/staticfiles
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py collectstatic --noinput'
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py check --deploy'
```

Review the deployment-check warnings instead of ignoring them. For example,
HSTS is not enabled by this guide: it applies to the host, not just port 8443,
and could affect other websites sharing this IP.

## 3. Install and start Ollama

If Ollama is already installed, inspect its existing service and skip
reinstallation. Otherwise follow the
[official Linux installation instructions](https://docs.ollama.com/linux).
Inspect the installer before running it:

```sh
curl -fsSLo /tmp/ollama-install.sh https://ollama.com/install.sh
less /tmp/ollama-install.sh
sudo sh /tmp/ollama-install.sh
rm /tmp/ollama-install.sh
sudo systemctl enable --now ollama
ollama pull qwen3:4b
ollama list
curl --fail http://127.0.0.1:11434/api/tags
sudo ss -ltnp | grep 11434
```

The listener must be on loopback (`127.0.0.1`), not `0.0.0.0` or a public
address. If an existing Ollama service is public, change its `OLLAMA_HOST`
configuration and firewall policy before continuing, considering any other
applications that use it. The model stays on the VPS; prompts are sent to
that local Ollama service.

## 4. Start the CRM service

Create `/etc/systemd/system/hangar-crm.service`:

```ini
[Unit]
Description=Hangar CRM
After=network.target

[Service]
User=hangar
Group=hangar
WorkingDirectory=/srv/hangar-crm
EnvironmentFile=/etc/hangar-crm/crm.env
ExecStart=/srv/hangar-crm/.venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8001 --workers 2 --timeout 180
Restart=on-failure
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now hangar-crm
sudo systemctl status hangar-crm --no-pager
sudo journalctl -u hangar-crm -n 50 --no-pager
sudo ss -ltnp | grep 8001
```

Port 8001 must listen only on `127.0.0.1`. Two workers are a starting point,
not a sizing recommendation. AI requests can occupy workers for a while;
measure CPU, RAM and response times on your VPS.

## 5. Obtain an HTTPS certificate for the IP

This requires a **public** IP and inbound port 80. Do not use a private IP or
place the IP behind a proxy that prevents Let's Encrypt reaching this Nginx.
Use Certbot **5.4 or newer** with its webroot plugin and `shortlived` profile.
The Nginx plugin does not automatically install IP certificates.

If Certbot already exists, check its version and existing renewal setup before
changing anything. Otherwise install the snap as described in the
[official Certbot instructions](https://certbot.eff.org/instructions?os=snap&ws=other):

```sh
sudo apt install -y snapd
sudo snap install --classic certbot
/snap/bin/certbot --version
```

Create a challenge directory and add the following **location inside the
existing Nginx server block that answers HTTP requests to your IP on port
80**. Inspect `sudo nginx -T` to identify it; do not add another conflicting
default server or replace its other locations. If a location for this path
already exists, coordinate with its existing configuration instead.

```sh
sudo install -d -m 755 /var/www/hangar-acme/.well-known/acme-challenge
```

```nginx
location ^~ /.well-known/acme-challenge/ {
    root /var/www/hangar-acme;
    default_type text/plain;
    try_files $uri =404;
}
```

Test and reload Nginx only after `nginx -t` succeeds:

```sh
sudo nginx -t && sudo systemctl reload nginx
echo hangar-acme-check | sudo tee /var/www/hangar-acme/.well-known/acme-challenge/hangar-check
```

From a machine **outside the VPS**, visit
`http://YOUR_VPS_IP/.well-known/acme-challenge/hangar-check`. It must show
`hangar-acme-check`. Resolve routing, firewall or existing Nginx rules if it
does not. Then remove only the test file:

```sh
sudo rm /var/www/hangar-acme/.well-known/acme-challenge/hangar-check
```

Create `/usr/local/sbin/hangar-cert-reload`:

```sh
#!/bin/sh
set -e
/usr/sbin/nginx -t
/usr/bin/systemctl reload nginx
```

```sh
sudo chown root:root /usr/local/sbin/hangar-cert-reload
sudo chmod 755 /usr/local/sbin/hangar-cert-reload
```

First test issuance against the staging service; then request the real
certificate. Replace the IP and give Certbot your real email when prompted:

```sh
sudo /snap/bin/certbot certonly --dry-run --preferred-profile shortlived \
  --webroot --webroot-path /var/www/hangar-acme \
  --ip-address YOUR_VPS_IP --cert-name hangar-ip

sudo /snap/bin/certbot certonly --preferred-profile shortlived \
  --webroot --webroot-path /var/www/hangar-acme \
  --ip-address YOUR_VPS_IP --cert-name hangar-ip \
  --deploy-hook /usr/local/sbin/hangar-cert-reload
```

The real certificate is placed at
`/etc/letsencrypt/live/hangar-ip/fullchain.pem`, with its private key next to
it. Do not expose the private key. The deploy hook tests and reloads Nginx
after a successful renewal.

## 6. Add the separate Nginx HTTPS site

Create `/etc/nginx/sites-available/hangar-crm`, replacing the IP:

```nginx
server {
    listen 8443 ssl;
    server_name YOUR_VPS_IP;

    ssl_certificate /etc/letsencrypt/live/hangar-ip/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/hangar-ip/privkey.pem;

    location /static/ {
        alias /srv/hangar-crm/staticfiles/;
    }

    location / {
        proxy_pass http://127.0.0.1:8001;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 200s;
    }
}
```

Do **not** add an Nginx `/media/` alias: attachments are private and are
served through authenticated Django views. Nginx's default upload size may
need adjustment for your files; change it deliberately if you get HTTP 413.

```sh
sudo ln -s /etc/nginx/sites-available/hangar-crm /etc/nginx/sites-enabled/hangar-crm
sudo nginx -t && sudo systemctl reload nginx
```

If the test fails, fix the configuration before reloading. Existing sites
continue to use their existing server blocks. Do not remove their symlinks.

## 7. Check renewal and the deployed CRM

Confirm that the Certbot snap's renewal timer is enabled and scheduled:

```sh
systemctl list-timers --all | grep certbot
sudo /snap/bin/certbot renew --cert-name hangar-ip --dry-run --run-deploy-hooks
```

If no timer is active, configure and verify the Certbot renewal timer before
going live. Keep port 80, the challenge location, webroot, Certbot and the
deploy hook working continuously. Monitor certificate expiry and renewal
failures; a six-day certificate leaves little time to fix a problem.
`sudo /snap/bin/certbot certificates` shows expiry. A dry run verifies the
renewal path and hook, not future availability.

From outside the VPS, open `https://YOUR_VPS_IP:8443/`. Verify the browser
trusts the certificate **without a warning**, sign in, and check:

1. The dashboard and its CSS load; `DEBUG` is off.
2. Create and retrieve a test contact and a test attachment. An unauthenticated
   browser must not be able to download the attachment.
3. Ask the assistant a supported question; check Ollama and service logs if it
   fails or times out.
4. Existing websites still work, and ports 8001 and 11434 are not reachable
   from the internet.
5. Test renewal monitoring and backups, and create separate non-superuser
   accounts with only the permissions needed.

The app's reminder email backend defaults to the console; sending reminders
requires SMTP settings and a scheduler. See **Reminders** in
[Project_Spec.md](Project_Spec.md). User mailboxes also need their own IMAP
and SMTP settings; see **Connect email** there.

## 8. Backups and updates

An Excel export is **not** a backup. Back up the SQLite database and `media`
together, plus the Django secret and mailbox key separately. Backups contain
sensitive data: encrypt them, restrict access, keep an off-server copy, and
regularly test restoration.

For a consistent simple backup, schedule downtime, stop the CRM and any
other writers such as reminder jobs, then copy `db.sqlite3` and the `media`
directory together to protected storage. Restart the CRM after the copy and
verify it. Restore to a test environment first, with matching keys and code;
never overwrite the live database without a verified backup and a downtime
plan. The example database path is `/srv/hangar-crm/db.sqlite3`.

Before upgrading, take and verify a backup and plan downtime. Make sure the
intended changes are committed and pushed. During a maintenance window:

```sh
sudo systemctl stop hangar-crm
cd /srv/hangar-crm
sudo git pull --ff-only
sudo "$(command -v uv)" sync --frozen
sudo "$(command -v uv)" pip install --python /srv/hangar-crm/.venv/bin/python 'gunicorn==23.0.0'
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py migrate'
sudo -u hangar bash -c 'set -a; . /etc/hangar-crm/crm.env; set +a; /srv/hangar-crm/.venv/bin/python /srv/hangar-crm/manage.py collectstatic --noinput'
sudo systemctl start hangar-crm
sudo systemctl status hangar-crm --no-pager
```

Stop and investigate any failed command instead of continuing. Database
migrations can make rollback incompatible with old code; restore the matched
backup under a planned outage if needed. Recheck the application and existing
sites after updating.

## Troubleshooting

- **Certificate validation fails:** verify public port 80 and the exact
  challenge URL from outside. Inspect `sudo nginx -T`; another server block,
  redirect or proxy may be answering instead.
- **Browser certificate warning:** verify the URL uses the exact public IP and
  port, inspect expiry and Nginx's certificate paths, and check renewal logs.
  Do not bypass the warning or enter credentials.
- **502 Bad Gateway:** check `sudo systemctl status hangar-crm` and
  `sudo journalctl -u hangar-crm -n 100 --no-pager`; confirm loopback port
  8001 is listening.
- **403 CSRF or login problems:** use the HTTPS URL with the correct port;
  verify the Nginx `Host` and `X-Forwarded-Proto` settings, Django proxy
  setting, and browser cookies.
- **AI unavailable or slow:** check `sudo systemctl status ollama`,
  `sudo journalctl -u ollama -n 100 --no-pager`, `ollama list`, RAM and disk.
  The first model load can be slow. `OLLAMA_TIMEOUT` is per model call; the
  CRM may make more than one call per question.
- **Database locked:** SQLite permits limited concurrent writes. Inspect
  workload and logs; do not run multiple maintenance writers simultaneously.

### References

- [Let's Encrypt: IP address and short-lived certificates](https://letsencrypt.org/2026/03/11/shorter-certs-certbot.html)
- [Ollama Linux installation](https://docs.ollama.com/linux)
- [Qwen3 4B model](https://ollama.com/library/qwen3:4b)
