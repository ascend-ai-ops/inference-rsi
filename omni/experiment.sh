#!/bin/bash
# Invoked under timeout in a new private directory. Never change another service.
set -eo pipefail
umask 077
d=$PWD
cd "$1" || exit 2
root=$PWD
arch=$2; cpus=$3; client=$4; card=$5; template=$6
exec 8>"$root/gilprobe/.inference-rsi.lock"
flock -n 8 || exit 73
trap 'code=$?; echo "$code" >"$d/exit.code"' EXIT
source /usr/local/Ascend/ascend-toolkit/set_env.sh
set -eo pipefail
export OMP_NUM_THREADS=2 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export PYTHONPATH=$d:$root/tokenpack:$root/ab:$root/native-site:$root/omni-compat:${PYTHONPATH:-}
model=$root/models/MiniCPM-o-4_5
py=$root/ab/py-pgo/bin/python
src=$root/gilprobe/$template
cp -rL "$src/sglang_omni" "$d/"
cp "$src/omni_meter.py" "$src/mode" "$d/"
printf N >"$d/variant"
grep -q "from live_switch import install" "$d/sglang_omni/models/minicpm_o/components/preprocessor.py"
cc -std=c11 -O3 -fPIC -shared -ffp-contract=off "$d/norm.c" -o "$d/norm.so"
envcheck() {
    python3 "$d/probe.py" "$root" "$arch" "$cpus" "$client" "$card" "$template" >"$d/card.json"
    grep -q '"state": "ready"' "$d/card.json"
}
envcheck
{
    uname -m; lscpu; npu-smi info; cc --version
    "$py" --version
    "$py" -c "import importlib.metadata as m; print({d.name:d.version for d in m.distributions() if d.name in ['torch','torch-npu','torch_npu','numpy','Pillow','sglang','transformers']})"
    printf 'service=%s client=%s template=%s\n' "$cpus" "$client" "$template"
    cd "$d"
    sha256sum *.py *.yaml *.so "$model/processing_minicpmo.py" "$model/config.json"
    find sglang_omni -name '*.py' -print0 | sort -z | xargs -0 sha256sum | sha256sum
} >"$d/metadata.txt"
taskset -c "$cpus" "$py" "$d/test_candidate.py" --device npu:0 --processor "$model/processing_minicpmo.py" >"$d/verification.txt"
envcheck
port=$(python3 -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1])")
setsid taskset -c "$cpus" "$py" -m sglang_omni.cli serve --model-path "$model" --config "$d/final.yaml" --host 127.0.0.1 --port "$port" >"$d/service.log" 2>&1 &
pid=$!
echo "$pid" >"$d/service.pid"
cleanup() {
    code=$?
    trap - EXIT TERM INT
    if kill -0 -- "-$pid" 2>/dev/null; then
        kill -TERM -- "-$pid" 2>/dev/null || :
        for _ in {1..25}; do kill -0 -- "-$pid" 2>/dev/null || break; sleep 1; done
        kill -KILL -- "-$pid" 2>/dev/null || :
    fi
    wait "$pid" 2>/dev/null || :
    echo "$code" >"$d/exit.code"
    exit "$code"
}
trap cleanup EXIT
trap 'exit 124' TERM INT
for _ in {1..360}; do
    kill -0 "$pid"
    if curl -fs --max-time 1 "http://127.0.0.1:$port/health" >/dev/null; then break; fi
    sleep 1
done
taskset -c "$client" venv/bin/python "$d/bench.py" --health-wait 3 --dir "$d" --url "http://127.0.0.1:$port" --root "$root" --rounds 8 --images assets
