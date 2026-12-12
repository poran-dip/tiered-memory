(
  set -o pipefail
  make -C workloads native || exit 1
  sudo -v || exit 1
  swapon --show
  if ! swapon --show --noheadings | grep -q .; then
    echo 'no active swap in wsl; stopping before the batch'
    exit 1
  fi

  logdir="results/native-d-over-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$logdir" || exit 1
  echo "saving logs to $logdir"

  while read -r workload size iters; do
    echo "starting $workload ($size MiB, $iters iterations)"
    sudo systemd-run --scope --quiet \
      -p MemoryMax=256M \
      -p MemorySwapMax=2G \
      /usr/bin/time -f 'total_wall_sec=%e' \
      "$PWD/workloads/build/native/$workload" \
      -s "$size" -i "$iters" -r 42 \
      </dev/null 2>&1 | tee "$logdir/$workload.log"

    status=$?
    echo "exit_status=$status" | tee -a "$logdir/$workload.log"
  done <<'RUNS'
hashjoin 448 1
chase 448 1
sort 448 1
kvdecode 448 2
hotcold 448 4
kvstore 512 1
RUNS
)
