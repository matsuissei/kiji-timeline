#!/bin/zsh
# ダブルクリックで起動します。終了するにはこのウィンドウを閉じてください。
cd "$(dirname "$0")"
exec python3 app.py
