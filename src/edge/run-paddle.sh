#!/bin/sh
set -eu
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
runtime="$project_dir/runtime"
export HOME="$runtime/home"
export PYTHONHOME="$runtime/python/usr"
export PYTHONNOUSERSITE=1
export PYTHONPATH="$PYTHONHOME/lib/python3.7/site-packages:$runtime/packages:$runtime/ocr-packages"
export LD_LIBRARY_PATH="$PYTHONHOME/lib/aarch64-linux-gnu:/usr/local/cuda/lib64"
export OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=1
export OCR_DET_LIMIT="${OCR_DET_LIMIT:-1280}"
export OCR_CPU_THREADS="${OCR_CPU_THREADS:-2}"
export OCR_REC_BATCH_SIZE="${OCR_REC_BATCH_SIZE:-2}"
cd "$project_dir"
exec "$PYTHONHOME/bin/python3.7" -B "$@"
