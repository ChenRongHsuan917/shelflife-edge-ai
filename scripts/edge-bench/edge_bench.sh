#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
. ./jetson.env
out=edge-bench/out
rm -rf "$out"; mkdir -p "$out"
log="$out/tegrastats.log"
echo "需要 sudo 才讀得到功耗，請輸入 Nano 密碼（不會存檔）："
if sudo -v; then T="sudo tegrastats"; else T="tegrastats"; fi
$T --interval 1000 >> "$log" 2>&1 &
tp=$!
echo "### IDLE $(date +%s)" >> "$log"; sleep 15
echo "### START $(date +%s)" >> "$log"
export OCR_URL OCR_SHARED_KEY
python3 edge-bench/bench_client.py edge-bench/bench_photos "$out" || true
echo "### END $(date +%s)" >> "$log"
sudo kill "$tp" 2>/dev/null || kill "$tp" 2>/dev/null || true
sudo tegrastats --stop 2>/dev/null || true
echo "完成，結果在 ~/medicine-ocr/$out"
