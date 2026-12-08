#!/bin/bash
cd /root/xiaoluo/webapp
export MEDIA_API_BASE=${MEDIA_API_BASE:-http://127.0.0.1:9200}
exec python3 -m uvicorn app:app --host 127.0.0.1 --port 8100 --no-server-header --proxy-headers --forwarded-allow-ips=127.0.0.1
