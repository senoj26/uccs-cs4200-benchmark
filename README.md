# CS4200 column-sum benchmarks

`benchmark.py` drives the real QtRVSim command-line simulator using Python 3.10+
and its standard library. No Python packages or RISC-V compiler are required.
Obtain `qtrvsim_cli` from [QtRVSim](https://github.com/cvut/qtrvsim/releases)
(validated with the portable Windows v0.9.9 release and the Ubuntu Noble v0.9.9 release), then run:

```powershell
python benchmark.py --simulator "C:\path\to\qtrvsim_cli.exe"
```

On Linux, or if the CLI is on PATH:

```sh
python benchmark.py
```

The default experiment covers Part 3: 96 simulations, comprising sizes 8, 16,
32, 64, 128, and 256; all four implementations; and these direct-mapped caches:

| Data cache | Blocks | Bytes per block | Capacity |
|---|---:|---:|---:|
| baseline | 64 | 16 | 1 KiB |
| block_x4 | 64 | 64 | 4 KiB |
| blocks_x4 | 256 | 16 | 4 KiB |
| both_x2 | 128 | 32 | 4 KiB |

The instruction cache remains 64 blocks of 16 bytes (1 KiB). The implementations
are `column_sw` (`sum_columns.s`), `row_sw` (`sum_columns_row.s`), `column_hw`
(`sum_columns_hw.s`), and `row_hw` (`sum_columns_row_hw.s`). Hardware variants
retain the existing helper-call structure and use `add` inside `do_add`.

## Usage

The benchmark and assembly live in separate sibling repositories:

```text
repos/
  uccs-cs4200-benchmark/  # benchmark.py, tests, and benchmark results
  uccs-cs4200-project/    # the four sum_columns*.s source files
```

The default source directory is resolved relative to `benchmark.py`, so it works
regardless of the current working directory. For another layout or checkout,
pass the directory containing the four assembly files:

```sh
python benchmark.py --source-dir ../uccs-cs4200-project --sizes 8 --output benchmark-results/custom
```

Relative `--source-dir` paths are resolved from the current working directory;
absolute paths and `~` are also supported. Missing assembly files are reported
before output is created. The regression tests use the default sibling project
checkout. Default results remain in the benchmark repository's `benchmark-results/`
directory; relative `--output` paths are resolved from the current working directory.

Start with a small experiment, or generate reviewable inputs without a simulator:

```sh
python benchmark.py --sizes 8 16 --output benchmark-results/small
python benchmark.py --prepare-only --output benchmark-results/prepared
```

An experiment requires an empty output directory so results from different
settings cannot be mixed. Choose a fresh `--output` for each invocation.
`--prepare-only` generates inputs and command argument lists; it does not produce
measurements. Run a normal invocation into a fresh directory to collect results.

The default data consists of reproducible pseudorandom unsigned values in
0..255 (`--seed 4200`). This avoids data-sum overflow at every default size, while
exercising varying carry chains in software addition. Each size uses the same
matrix for all variants and caches. Input values affect the cost of software
addition, so repeat with other seeds or distributions when drawing conclusions.
For an overflow-heavy correctness and performance experiment:

```sh
python benchmark.py --sizes 8 --max-value 0xffffffff --output benchmark-results/overflow
```

`--read-time`, `--write-time`, and `--burst-time` set memory timing in simulated
cycles (defaults: 10, 10, and 2). The assignment does not prescribe these timings;
match your team's GUI settings and report them. Data-cache writes default to
write-through without allocation (`--write-policy wtna`); `wta` is also supported.
Write-back is excluded because QtRVSim's memory-range reporter reads backing
memory, which may omit dirty cached results. All comparisons use one write policy.
`--timeout` limits host seconds per simulation (300 by default), while
`--cycle-limit` bounds simulated cycles (1 billion by default).

## Measurement and correctness

Each simulation starts a fresh five-stage pipelined RV32I machine with forwarding
and cold caches. Where supported, the CLI explicitly selects always-not-taken
prediction; older CLI builds without the predictor switch use QtRVSim's default
disabled predictor. No L2 cache is enabled. CLI switches and the JSON schema are
based on the upstream [CLI source](https://github.com/cvut/qtrvsim/tree/master/src/cli).

Only the assembly harness is replaced; the `do_add` and `sum_columns` bodies are
copied unchanged from the repository. The initial interactive `ebreak` is removed
so the computation actually runs. A completion marker is set after the function
returns, followed by the final `ebreak`.

The `cycles` column used for speedups is an **estimated total cycle count**:

```text
cycles = core_cycles + i_stalled_cycles + d_stalled_cycles
```

QtRVSim's CPU counter advances once per pipeline step; cache memory accesses
complete synchronously, and cache penalties are reported separately. Consequently,
using the CPU counter alone would ignore the memory timing improvements of a
larger cache. This runner adds the two cache penalty counters, assuming those
penalties do not overlap. This is a serial-stall performance model, not a
cycle-accurate simulation of overlapping memory requests. `pipeline_stalls` is
already included in `core_cycles` and is not added again. The relevant upstream
implementations are `Core::step` in `src/machine/core.cpp` and
`Cache::get_stall_count` in `src/machine/memory/cache/cache.cpp`.

Counts include argument/stack setup, the function call and return, completion
marker, and final breakpoint handling. They are not isolated function-only timings
or Python wall-clock timings. The generated harness is the same across variants
for a given size. Matrix loading occurs before execution and does not warm the
caches or contribute simulated cycles. Instruction-cache cold misses and the
function's stack traffic do count.

The matrix, output, and stack occupy fixed addresses (`0x10000`, `0x80000`,
`0x90000`), independent of code length and size. These addresses make data-cache
conflicts reproducible; conclusions apply to this placement and workload.
The harness starts at QtRVSim's assembly entry address, `0x200`.

Every result is checked against a Python reference: all column sums modulo
2^32, the sticky unsigned overflow flag in `a0`, and a completion marker in `t6`.
The output buffer starts with sentinel values. Timeouts, cycle-limit termination,
nonzero CLI exits, malformed reports, or mismatches stop the experiment with an
error. Verified measurements are saved incrementally, and a failed run is marked
in the manifest; partial CSV files should not be described as a complete sweep.

## Outputs

The default destination is the ignored `benchmark-results/` directory:

- `results.csv`: modeled total cycles, raw core cycles, pipeline stalls,
  instruction/data cache hits, misses, miss rates
  (fractions from 0 to 1), cache stall cycles, and verified overflow status.
- `speedups.csv`: row versus column traversal, hardware versus software addition,
  each larger data cache versus baseline, and hardware with baseline cache versus
  software with each larger cache. Each row identifies both compared configurations.
- `manifest.json`: experiment settings, simulator version, absolute source paths,
  source hashes, run
  directories, and completion status.
- Per-run directories: generated `program.s`, `matrix.txt`, `command.json`, the
  original simulator `report.json`, checked `sums.txt`, and `simulator.log`.

Speedup always means **baseline cycles / candidate cycles**. Values above 1 mean
the candidate is faster. For `hardware_vs_larger_cache`, the baseline is software
with a 4 KiB cache and the candidate is hardware with a 1 KiB cache, holding traversal
order fixed. This directly supports Part 3's final hardware-versus-cache decision.

Use the CSV files for report tables or plots. Interpret cache misses alongside
cycles: row traversal adds output loads/stores, while column traversal can incur
more matrix-cache misses. Measurements determine which cost dominates. The runner
does not assume the row implementation wins or fabricate a recommendation.

Run the regression checks with:

```sh
python -m unittest -v
```

## Matplotlib graphs

After collecting results, install Matplotlib and run the separate plotting script:

```sh
python -m pip install matplotlib
python plot_results.py
```

For a custom experiment folder (the same path passed to the benchmark's `--output`):

```sh
python plot_results.py benchmark-results/small
```

The script reads `results.csv` and recalculates paired speedups using the existing
`benchmark.comparisons()` function. It leaves the measurements unchanged and
requires neither QtRVSim nor the assembly repository when plotting existing data.
`--prepare-only` output has no measured CSV and cannot be plotted.

It saves these figures as **PNG and PDF** in `RESULTS_DIR/graphs/`:

| Figure | What it compares |
|---|---|
| `cycles` | All four implementations, one panel per cache, log cycle scale |
| `traversal_speedup` | Column cycles / row cycles, separately for software and hardware addition |
| `addition_speedup` | Software cycles / hardware cycles, separately for each traversal |
| `cache_speedup` | 1 KiB cycles / 4 KiB cycles, one panel per implementation |
| `upgrade_comparison` | Hardware/1-KiB and software/4-KiB upgrades against the same software/1-KiB baseline |
| `data_cache_miss_rate` | Data-cache miss rates as percentages, one panel per cache |

For speedup plots, values above the dotted **1x** line favor the candidate.
In `upgrade_comparison`, the highest curve is the fastest upgrade relative to the
common baseline, within that traversal and size. Cycle labels explicitly retain
the runner's **estimated total cycles** definition (core plus serial cache stalls).

Partial experiments are labeled on every figure. Missing pairs create gaps instead
of invented points. Unverified rows, duplicate configurations, invalid cycle counts,
and invalid miss-rate fractions are rejected. A complete six-size sweep has 96 rows.
Run the script again after more measurements to refresh the figures.

Optional output settings:

```sh
python plot_results.py benchmark-results/small --output report-figures --formats png pdf svg
```

PNG is convenient for slides, while PDF/SVG retain vector lines and text for reports.
The plotting script uses Matplotlib's file-rendering backend and does not open windows.
