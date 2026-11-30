"""Regression checks for benchmark validation and comparison semantics."""

import copy
import unittest

import benchmark as bench


def sample_report():
    return {
        "cycles": {"cycles": "100", "stalls": "20"},
        "regs": {"R10": "0x00000001", "R31": hex(bench.COMPLETED)},
        "caches": {name: {"hit": "8", "miss": "2", "stalled_cycles": "10"}
                   for name in ("i-cache", "d-cache")},
    }


class ValidationTests(unittest.TestCase):
    def test_wrap_and_sticky_overflow(self):
        # A carry in an earlier row must survive later additions without carry.
        self.assertEqual(bench.reference([0xFFFFFFFF, 1, 1, 2, 0, 3], 3, 2), ([0, 6], 1))
        self.assertEqual(bench.reference([0, 1, 2, 1, 2, 3], 2, 3), ([1, 3, 5], 0))
        self.assertEqual(bench.reference([], 0, 3), ([0, 0, 0], 0))

    def test_valid_report(self):
        metrics = bench.parse_report(sample_report(), "0x0\n0x6\n", [0, 6], 1, "")
        self.assertEqual(metrics["cycles"], 120)
        self.assertEqual(metrics["core_cycles"], 100)
        # Pipeline stalls are part of core cycles and must not be counted again.
        self.assertEqual(metrics["pipeline_stalls"], 20)
        self.assertAlmostEqual(metrics["d_miss_rate"], 0.2)

    def test_rejects_incomplete_or_incorrect_measurements(self):
        cases = [
            ({}, "0x0\n0x6\n", "Specified cycle limit reached"),
            ({}, "0x0\n0x6\n", "Machine trapped: unsupported instruction"),
            ({"regs": {"R10": "1", "R31": "0"}}, "0x0\n0x6\n", ""),
            ({"regs": {"R10": "0", "R31": hex(bench.COMPLETED)}}, "0x0\n0x6\n", ""),
            ({}, "0x0\n", ""),
            ({}, "0x0\n0x7\n", ""),
            ({}, "broken dump", ""),
            ({"cycles": {"cycles": "0", "stalls": "0"}}, "0x0\n0x6\n", ""),
            ({"caches": {}}, "0x0\n0x6\n", ""),
        ]
        for changes, memory, console in cases:
            with self.subTest(changes=changes, memory=memory, console=console):
                report = copy.deepcopy(sample_report())
                report.update(changes)
                with self.assertRaises(bench.BenchmarkError):
                    bench.parse_report(report, memory, [0, 6], 1, console)

    def test_source_retains_functions_and_removes_initial_breakpoint(self):
        for filename in bench.VARIANTS.values():
            with self.subTest(filename=filename):
                original = (bench.DEFAULT_SOURCE_DIR / filename).read_text()
                generated = bench.make_source(original, 8, 8)
                functions = original[original.index("\ndo_add:"):original.index("\n.data")]
                self.assertIn(functions, generated)
                self.assertEqual(generated.count("ebreak"), 1)
                self.assertLess(generated.index("jal ra, sum_columns"), generated.index("ebreak"))

    def test_cache_capacity_and_cli_units(self):
        self.assertEqual(bench.CACHES[0].cli("wtna"), "lru,64,4,1,wtna")
        self.assertEqual([c.blocks * c.block_bytes for c in bench.CACHES], [1024, 4096, 4096, 4096])

    def test_deterministic_unsigned_data(self):
        first = bench.make_matrix(8, 4200, bench.MASK)
        self.assertEqual(first, bench.make_matrix(8, 4200, bench.MASK))
        self.assertNotEqual(first, bench.make_matrix(8, 4201, bench.MASK))
        self.assertTrue(all(0 <= value <= bench.MASK for value in first))

    def test_speedup_direction_and_all_comparisons(self):
        results = []
        for cache in bench.CACHES:
            for variant in bench.VARIANTS:
                cycles = 100 if variant.endswith("sw") else 50
                if cache.name != "baseline":
                    cycles //= 2
                results.append({"size": 8, "cache": cache.name, "variant": variant, "cycles": cycles})
        comparisons = bench.comparisons(results)
        self.assertEqual(len(comparisons), 34)
        for row in comparisons:
            self.assertEqual(row["speedup"], row["baseline_cycles"] / row["candidate_cycles"])
            if row["comparison"] in ("hardware_vs_software", "larger_cache_vs_baseline"):
                self.assertEqual(row["speedup"], 2)
        self.assertEqual(bench.comparisons([]), [])
        # Partial results must not accidentally compare unrelated configurations.
        self.assertEqual(bench.comparisons(results[:1]), [])


if __name__ == "__main__":
    unittest.main()
