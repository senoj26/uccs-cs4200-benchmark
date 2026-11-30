#!/usr/bin/env python3
"""Benchmark the four column-sum implementations using QtRVSim's CLI."""

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
DEFAULT_SOURCE_DIR = ROOT.parent / "uccs-cs4200-project"
MASK = 0xFFFFFFFF
MATRIX_BASE = 0x10000
OUTPUT_BASE = 0x80000
COMPLETED = 0x4200
VARIANTS = {
    "column_sw": "sum_columns.s",
    "row_sw": "sum_columns_row.s",
    "column_hw": "sum_columns_hw.s",
    "row_hw": "sum_columns_row_hw.s",
}


@dataclass(frozen=True)
class Cache:
    name: str
    blocks: int
    block_bytes: int

    def cli(self, write_policy):
        # QtRVSim takes words per block, rather than bytes.
        return f"lru,{self.blocks},{self.block_bytes // 4},1,{write_policy}"


CACHES = (
    Cache("baseline", 64, 16),
    Cache("block_x4", 64, 64),
    Cache("blocks_x4", 256, 16),
    Cache("both_x2", 128, 32),
)


class BenchmarkError(Exception):
    """An incomplete or invalid simulator measurement."""


def make_matrix(size, seed, max_value):
    """Identical data for every variant/cache, independent of execution order."""
    rng = random.Random((seed << 16) + size)
    return [rng.randint(0, max_value) for _ in range(size * size)]


def reference(values, rows, cols):
    sums = [0] * cols
    overflow = 0
    for row in range(rows):
        for col in range(cols):
            total = sums[col] + values[row * cols + col]
            overflow |= int(total > MASK)
            sums[col] = total & MASK
    return sums, overflow


def make_source(source, rows, cols):
    """Reuse the actual function bodies; replace only the standalone harness."""
    try:
        functions = source[source.index("\ndo_add:") : source.index("\n.data")]
    except ValueError as exc:
        raise BenchmarkError("Expected do_add: and .data in assembly source") from exc
    return f"""# Generated benchmark harness. Original function bodies follow.
.text
.org 0x200
.globl main
main:
        li sp, 0x91000
        la a0, test_array
        li a1, {rows}
        li a2, {cols}
        la a3, sum
        jal ra, sum_columns
        li t6, {COMPLETED}
        ebreak
halt:
        j halt
{functions}
.data
.org {MATRIX_BASE}
test_array:
        .space {max(4, rows * cols * 4)}
.org {OUTPUT_BASE}
sum:
        .word {', '.join(['0xa5a5a5a5'] * max(1, cols))}
.org 0x90000
stack:
        .space 4096
stack_top:
"""


def run_process(command, cwd, timeout):
    try:
        result = subprocess.run(
            command, cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BenchmarkError(f"Simulator timed out after {timeout:g} seconds") from exc
    except OSError as exc:
        raise BenchmarkError(f"Cannot run {command[0]}: {exc}") from exc
    return result


def parse_report(report, output_text, expected_sums, expected_overflow, console):
    # QtRVSim can exit successfully on a cycle limit or an unexpected exception.
    if "cycle limit" in console.lower() or "machine trapped:" in console.lower():
        raise BenchmarkError("Simulator stopped before completion; inspect simulator.log")
    try:
        cycles = int(report["cycles"]["cycles"])
        stalls = int(report["cycles"]["stalls"])
        registers = report["regs"]
        if int(registers["R31"], 0) != COMPLETED:
            raise BenchmarkError("Completion marker missing; kernel did not return")
        overflow = int(registers["R10"], 0)
        actual = [int(line, 0) for line in output_text.splitlines() if line.strip()]
        if actual != expected_sums or overflow != expected_overflow:
            raise BenchmarkError(
                f"Incorrect result: sums={actual}, overflow={overflow}; "
                f"expected sums={expected_sums}, overflow={expected_overflow}"
            )
        if cycles <= 0:
            raise BenchmarkError("Simulator reported a nonpositive cycle count")
        metrics = {"cycles": cycles, "core_cycles": cycles, "pipeline_stalls": stalls}
        for prefix, key in (("i", "i-cache"), ("d", "d-cache")):
            cache = report["caches"][key]
            hits, misses = int(cache["hit"]), int(cache["miss"])
            metrics.update({
                f"{prefix}_hits": hits,
                f"{prefix}_misses": misses,
                f"{prefix}_miss_rate": misses / (hits + misses) if hits + misses else 0,
                f"{prefix}_stalled_cycles": int(cache["stalled_cycles"]),
            })
        # QtRVSim advances the core synchronously without waiting for memory.
        # Apply its separately reported cache penalties using a serial-stall model.
        # Pipeline stalls are already included in core_cycles: do not add twice.
        metrics["cycles"] += metrics["i_stalled_cycles"] + metrics["d_stalled_cycles"]
        return metrics
    except (KeyError, TypeError, ValueError) as exc:
        raise BenchmarkError(f"Malformed QtRVSim report or memory dump: {exc}") from exc


def simulator_command(executable, args, cache, size, predictor_supported):
    command = [
        executable, "--asm", "--isa-variant", "RV32I", "--pipelined",
        "--hazard-unit", "forward", "--i-cache", "lru,64,4,1",
        "--d-cache", cache.cli(args.write_policy),
        "--read-time", str(args.read_time), "--write-time", str(args.write_time),
        "--burst-time", str(args.burst_time), "--cycle-limit", str(args.cycle_limit),
        "--dump-cycles", "--dump-cache-stats", "--dump-registers",
        "--dump-to-json", "report.json",
        "--load-range", f"{MATRIX_BASE},matrix.txt",
        "--dump-range", f"{OUTPUT_BASE},{size * 4},sums.txt",
    ]
    if predictor_supported:
        command += ["--branch-predictor", "always_not_taken,not_taken,0,0,0"]
    return command + ["program.s"]


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def comparisons(results):
    """Speedup is always baseline cycles / candidate cycles (>1 is faster)."""
    index = {(r["size"], r["cache"], r["variant"]): r for r in results}
    rows = []

    def compare(kind, size, base_cache, base_variant, new_cache, new_variant):
        base = index.get((size, base_cache, base_variant))
        new = index.get((size, new_cache, new_variant))
        if base is not None and new is not None:
            rows.append({
                "comparison": kind, "size": size,
                "baseline_cache": base_cache, "baseline_variant": base_variant,
                "candidate_cache": new_cache, "candidate_variant": new_variant,
                "baseline_cycles": base["cycles"], "candidate_cycles": new["cycles"],
                "speedup": base["cycles"] / new["cycles"],
            })

    for size in sorted({r["size"] for r in results}):
        for cache in CACHES:
            for addition in ("sw", "hw"):
                compare("row_vs_column", size, cache.name, f"column_{addition}",
                        cache.name, f"row_{addition}")
            for order in ("column", "row"):
                compare("hardware_vs_software", size, cache.name, f"{order}_sw",
                        cache.name, f"{order}_hw")
            if cache.name != "baseline":
                for variant in VARIANTS:
                    compare("larger_cache_vs_baseline", size, "baseline", variant,
                            cache.name, variant)
                for order in ("column", "row"):
                    compare("hardware_vs_larger_cache", size, cache.name, f"{order}_sw",
                            "baseline", f"{order}_hw")
    return rows


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR,
                        help="assembly source directory (default: sibling uccs-cs4200-project)")
    result.add_argument("--simulator", default="qtrvsim_cli", help="QtRVSim CLI executable path")
    result.add_argument("--sizes", nargs="+", type=int, default=[8, 16, 32, 64, 128, 256])
    result.add_argument("--seed", type=int, default=4200)
    result.add_argument("--max-value", type=lambda s: int(s, 0), default=255,
                        help="largest random unsigned element; accepts 0xffffffff")
    result.add_argument("--output", type=Path, default=ROOT / "benchmark-results")
    result.add_argument("--read-time", type=int, default=10)
    result.add_argument("--write-time", type=int, default=10)
    result.add_argument("--burst-time", type=int, default=2)
    result.add_argument("--write-policy", choices=["wtna", "wta"], default="wtna",
                        help="write-through policy (ensures memory dumps are current)")
    result.add_argument("--cycle-limit", type=int, default=1_000_000_000)
    result.add_argument("--timeout", type=float, default=300,
                        help="host seconds allowed per simulation")
    result.add_argument("--prepare-only", action="store_true",
                        help="generate sources, inputs, and commands without running QtRVSim")
    return result


def main(argv=None):
    arg_parser = parser()
    args = arg_parser.parse_args(argv)
    if not args.sizes or any(size < 1 or size > 256 for size in args.sizes):
        arg_parser.error("sizes must be between 1 and 256")
    if not 0 <= args.max_value <= MASK or args.seed < 0:
        arg_parser.error("max-value must be unsigned 32-bit and seed must be nonnegative")
    if min(args.read_time, args.write_time, args.burst_time, args.cycle_limit, args.timeout) <= 0:
        arg_parser.error("timings, cycle-limit, and timeout must be positive")
    args.sizes = sorted(set(args.sizes))
    args.source_dir = args.source_dir.expanduser().resolve()
    missing = [filename for filename in VARIANTS.values()
               if not (args.source_dir / filename).is_file()]
    if missing:
        arg_parser.error(
            f"assembly sources missing in {args.source_dir}: {', '.join(missing)}; "
            "use --source-dir PATH to select the project checkout"
        )
    executable = shutil.which(args.simulator)
    if not executable and not args.prepare_only:
        arg_parser.error("QtRVSim CLI not found; use --simulator PATH or --prepare-only")
    executable = str(Path(executable).resolve()) if executable else args.simulator
    output = args.output.resolve()
    # A fresh directory prevents mixing results from different experiments.
    if output.exists() and any(output.iterdir()):
        arg_parser.error(f"output directory is not empty: {output}; choose a new --output")
    output.mkdir(parents=True, exist_ok=True)
    try:
        help_text, version = "", "not probed (prepare-only)"
        if not args.prepare_only:
            probe = run_process([executable, "--help"], ROOT, 15)
            if probe.returncode:
                raise BenchmarkError(f"QtRVSim --help failed: {probe.stderr}")
            help_text = probe.stdout + probe.stderr
            for flag in ("--dump-to-json", "--cycle-limit", "--burst-time", "--isa-variant"):
                if flag not in help_text:
                    raise BenchmarkError(f"QtRVSim CLI lacks {flag}; use a newer CLI build")
            probe = run_process([executable, "--version"], ROOT, 15)
            version = (probe.stdout + probe.stderr).strip()
        sources = {name: (args.source_dir / filename).read_text(encoding="utf-8")
                   for name, filename in VARIANTS.items()}
        manifest = {
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "simulator": executable, "simulator_version": version,
            "settings": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
            "measurement": "cold-start core cycles + i-cache stalls + d-cache stalls; includes harness",
            "timing_model": "additive cache penalties, no overlap; pipeline stalls already in core cycles",
            "instruction_cache": {"blocks": 64, "block_bytes": 16, "associativity": 1},
            "data_caches": [vars(cache) for cache in CACHES],
            "source_paths": {name: str(args.source_dir / filename)
                             for name, filename in VARIANTS.items()},
            "source_sha256": {name: hashlib.sha256(text.encode()).hexdigest()
                              for name, text in sources.items()},
            "status": "prepared" if args.prepare_only else "running",
            "runs": [],
        }
        manifest_path = output / "manifest.json"

        def save_manifest():
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        save_manifest()
        results = []
        for size in args.sizes:
            values = make_matrix(size, args.seed, args.max_value)
            expected_sums, expected_overflow = reference(values, size, size)
            matrix_text = "".join(f"0x{v:08x}\n" for v in values)
            for cache in CACHES:
                for variant, source in sources.items():
                    run_dir = output / f"{size:03d}" / cache.name / variant
                    run_dir.mkdir(parents=True)
                    (run_dir / "program.s").write_text(make_source(source, size, size), encoding="utf-8")
                    (run_dir / "matrix.txt").write_text(matrix_text, encoding="ascii")
                    command = simulator_command(executable, args, cache, size,
                                                "--branch-predictor" in help_text)
                    (run_dir / "command.json").write_text(json.dumps(command, indent=2) + "\n", encoding="utf-8")
                    entry = {"size": size, "cache": cache.name, "variant": variant,
                             "directory": str(run_dir.relative_to(output)), "status": "prepared"}
                    manifest["runs"].append(entry)
                    if args.prepare_only:
                        continue
                    print(f"{size:3d}x{size:<3d} {cache.name:10s} {variant:10s}", flush=True)
                    entry["status"] = "running"
                    save_manifest()
                    try:
                        process = run_process(command, run_dir, args.timeout)
                        console = process.stdout + "\n" + process.stderr
                        (run_dir / "simulator.log").write_text(console, encoding="utf-8")
                        if process.returncode:
                            raise BenchmarkError(f"QtRVSim exited with {process.returncode}")
                        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
                        metrics = parse_report(report, (run_dir / "sums.txt").read_text(),
                                               expected_sums, expected_overflow, console)
                    except (BenchmarkError, OSError, ValueError) as exc:
                        entry.update(status="failed", error=str(exc))
                        manifest["status"] = "failed"
                        save_manifest()
                        raise BenchmarkError(f"{run_dir}: {exc}") from exc
                    entry["status"] = "verified"
                    results.append({"size": size, "variant": variant, "cache": cache.name,
                                    "data_cache_bytes": cache.blocks * cache.block_bytes,
                                    "block_bytes": cache.block_bytes, "blocks": cache.blocks,
                                    **metrics, "overflow": expected_overflow, "verified": True})
                    write_csv(output / "results.csv", results)
                    write_csv(output / "speedups.csv", comparisons(results))
                    save_manifest()
        manifest["status"] = "prepared" if args.prepare_only else "complete"
        save_manifest()
        print(f"{'Prepared' if args.prepare_only else 'Verified'} {len(manifest['runs'])} runs in {output}")
        return 0
    except (BenchmarkError, OSError, ValueError) as exc:
        print(f"Benchmark failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
