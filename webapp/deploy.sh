#!/bin/bash
# 小洛站一键部署：改完代码跑这个
set -e
cd /root/xiaoluo/webapp
python3 -m py_compile app.py
pm2 restart xiaoluo-web >/dev/null
sleep 2
curl -fsS -o /dev/null -w "本地: %{http_code}\n" http://127.0.0.1:8100/
curl -fsS -o /dev/null -w "公网: %{http_code}\n" https://app.daxiaoluo.top/
echo 部署完成
