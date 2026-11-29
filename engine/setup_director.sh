#!/bin/bash
# One-time (and after a key rotation): copy the two API keys the 5HU photo director (remotion/direct.py) needs
# into root-only files in /root/.config/5hu. Nothing is printed except file sizes.
#   anthropic.key   <- n8n credential "Anthropic account" (vision: which photos are usable)
#   higgsfield.auth <- the Authorization header the 5HU workflow already uses for Higgsfield (image-to-video)
set -e
umask 077; mkdir -p /root/.config/5hu
C=$(docker ps --format '{{.Names}}' | grep -i n8n | head -1)
docker exec "$C" sh -c 'n8n export:credentials --id=3pYNdkLM3jdNYjyM --decrypted --output=/tmp/.c.json >/dev/null 2>&1; cat /tmp/.c.json; rm -f /tmp/.c.json' </dev/null \
  | python3 -c "import json,sys;d=json.load(sys.stdin);d=d[0] if isinstance(d,list) else d;open('/root/.config/5hu/anthropic.key','w').write(d['data']['apiKey'].strip())"
python3 - <<'P'
import json
w = json.load(open('/root/crypto-news-pipeline/n8n/workflow_5hu.json'))
v = [p['value'] for n in w['nodes'] if n['name'] == 'Image - Request' for p in n['parameters']['headerParameters']['parameters'] if p.get('name') == 'Authorization'][0]
open('/root/.config/5hu/higgsfield.auth', 'w').write(v.strip())
P
chmod 600 /root/.config/5hu/*
ls -la /root/.config/5hu | awk 'NR>1{print $1, $5, $9}'
