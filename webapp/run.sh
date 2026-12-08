#!/bin/bash
cd /root/xiaoluo/webapp && exec python3 -m uvicorn app:app --host 127.0.0.1 --port 8100
