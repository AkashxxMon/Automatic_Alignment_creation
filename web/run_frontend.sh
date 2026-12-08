#!/usr/bin/env bash
# Frontend dev server on 127.0.0.1:5175 (proxies /api to the backend on 8020). Only needed while changing the frontend.
cd "$(dirname "$0")/frontend"
exec npm run dev
