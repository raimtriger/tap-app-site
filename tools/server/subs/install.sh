#!/bin/bash
# Установка tapapp-subs (расшифровка для аппки «Субтитры»).
# Запуск на сервере:
#   curl -fsSL https://raw.githubusercontent.com/raimtriger/tap-app-site/main/tools/server/subs/install.sh | bash
# Откат:
#   curl -fsSL https://raw.githubusercontent.com/raimtriger/tap-app-site/main/tools/server/subs/install.sh | bash -s uninstall
set -e
D=/opt/tapapp-subs
RAW=https://raw.githubusercontent.com/raimtriger/tap-app-site/main/tools/server/subs
MARK='# tapapp-subs'

find_conf() { for f in $(grep -RlE 'location[^{]*/tapapp/' /etc/nginx/sites-enabled /etc/nginx/conf.d /etc/nginx/nginx.conf 2>/dev/null | grep -v '\.bak'); do readlink -f "$f"; done | head -1; }

if [ "$1" = "uninstall" ]; then
  pm2 delete tapapp-subs 2>/dev/null || true; pm2 save >/dev/null 2>&1 || true
  C=$(for f in $(grep -Rl "$MARK" /etc/nginx/sites-enabled /etc/nginx/conf.d /etc/nginx/nginx.conf 2>/dev/null | grep -v '\.bak'); do readlink -f "$f"; done | head -1)
  if [ -n "$C" ]; then
    python3 - "$C" <<'PY'
import sys,re
p=sys.argv[1];s=open(p).read()
s=re.sub(r'\n[ \t]*# tapapp-subs.*?# /tapapp-subs\n','\n',s,flags=re.S)
open(p,'w').write(s)
PY
    nginx -t && systemctl reload nginx
  fi
  echo "Готово: tapapp-subs удалён (папка $D оставлена)"; exit 0
fi

echo "1/5 файлы"
mkdir -p $D
curl -fsSL "$RAW/server.js" -o $D/server.js

echo "2/5 ключ Ofox"
if [ ! -f $D/.env ] || ! grep -q '^OFOX_KEY=.\+' $D/.env; then
  ID=$(pm2 id ludus-bot 2>/dev/null | tr -dc 0-9)
  K=""; [ -n "$ID" ] && K=$(pm2 env "$ID" 2>/dev/null | grep '^OFOX_KEY' | awk '{print $2}')
  [ -z "$K" ] && K=$(grep -rhoE 'OFOX_KEY=[^ "]+' /root/ludus-bot/.env 2>/dev/null | head -1 | cut -d= -f2)
  if [ -z "$K" ]; then echo "ОШИБКА: не нашёл OFOX_KEY. Впиши вручную: echo OFOX_KEY=ключ >> $D/.env и запусти снова"; exit 1; fi
  touch $D/.env; grep -v '^OFOX_KEY=' $D/.env > $D/.env.tmp || true
  echo "OFOX_KEY=$K" >> $D/.env.tmp; mv $D/.env.tmp $D/.env
fi
chmod 600 $D/.env

echo "3/5 запуск"
pm2 delete tapapp-subs >/dev/null 2>&1 || true
pm2 start $D/server.js --name tapapp-subs --max-memory-restart 200M >/dev/null
pm2 save >/dev/null
sleep 1
curl -fsS http://127.0.0.1:3021/health || { echo; echo "ОШИБКА: сервис не отвечает, лог: pm2 logs tapapp-subs --lines 30"; exit 1; }
echo

echo "4/5 nginx"
C=$(find_conf)
if [ -z "$C" ]; then echo "ОШИБКА: не нашёл конфиг nginx с location /tapapp/"; exit 1; fi
if grep -q "$MARK" "$C"; then
  echo "уже настроен: $C"
else
  mkdir -p /root/nginx-backups; B="/root/nginx-backups/$(basename "$C").bak_subs_$(date +%Y%m%d%H%M%S)"; cp "$C" "$B"
  python3 - "$C" <<'PY'
import sys,re
p=sys.argv[1];s=open(p).read()
m=re.search(r'\n([ \t]*)location[^{\n]*/tapapp/',s)
ind=m.group(1)
blk=(f"\n{ind}# tapapp-subs\n{ind}location ^~ /tapapp-subs/ {{\n{ind}    proxy_pass http://127.0.0.1:3021/;\n"
     f"{ind}    proxy_set_header X-Real-IP $remote_addr;\n{ind}    client_max_body_size 25m;\n"
     f"{ind}    proxy_read_timeout 200s;\n{ind}    proxy_send_timeout 200s;\n{ind}    proxy_request_buffering on;\n{ind}}}\n{ind}# /tapapp-subs")
s=s[:m.start()]+blk+s[m.start():]
open(p,'w').write(s)
PY
  if nginx -t 2>/dev/null; then systemctl reload nginx; echo "добавлен в $C (копия: $B)"
  else cp "$B" "$C"; echo "ОШИБКА: nginx не принял правку, вернул как было"; nginx -t; exit 1; fi
fi

echo "5/5 проверка снаружи"
sleep 1
curl -fsS https://dl.tap-app.ru:8443/tapapp-subs/health && echo && echo "ГОТОВО ✅ Аппка «Субтитры» подключена" || echo "Снаружи не отвечает, пришли вывод: tail -5 /var/log/nginx/error.log"
