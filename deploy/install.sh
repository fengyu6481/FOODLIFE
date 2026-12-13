#!/usr/bin/env bash
set -euo pipefail
release="$1"
id foodagent >/dev/null 2>&1 || useradd --system --home-dir /var/lib/food-agent --shell /usr/sbin/nologin foodagent
install -d -o foodagent -g foodagent -m 750 /var/lib/food-agent
python3 -m venv /opt/food-agent/venv-chat
/opt/food-agent/venv-chat/bin/pip install --disable-pip-version-check -r "$release/deploy/requirements-server.txt"
if [ ! -f /etc/food-agent.env ]; then
    install -m 600 "$release/.env.example" /etc/food-agent.env
fi
chown -R root:foodagent "$release"
chmod -R g+rX,o-rwx "$release"
ln -sfn "$release" /opt/food-agent/current
install -m 644 "$release/deploy/food-agent.service" /etc/systemd/system/food-agent.service
if [ -e /etc/nginx/sites-enabled/default ]; then
    mv /etc/nginx/sites-enabled/default /etc/nginx/default-site-before-food-agent
fi
install -m 644 "$release/deploy/nginx.conf" /etc/nginx/sites-available/food-agent
ln -sfn /etc/nginx/sites-available/food-agent /etc/nginx/sites-enabled/food-agent
nginx -t
systemctl daemon-reload
systemctl enable --now food-agent
systemctl restart food-agent
systemctl reload nginx
