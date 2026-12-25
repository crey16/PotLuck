//! Criterion benchmarks for issue #4: the solver's hot path on ONE fixed input.
//!
//!     cargo bench --bench solve                       # default rayon pool (all cores)
//!     RAYON_NUM_THREADS=1 cargo bench --bench solve   # single-threaded baseline
//!
//! The input is `benches/fixtures/bench-3bp.json` on the flop `Qc9c4d`, built
//! through `potluck_solver::build_game` — the same tree every production binary
//! solves — so a speedup measured here is a speedup on the real tree shape.
//!
//! Three measurements, because they parallelise differently:
//!
//! * `build_allocate` — tree construction + memory allocation. Mostly serial.
//! * `dcfr_iterations/10` — ten Discounted-CFR iterations via `solve_step`,
//!   with NO exploitability checks in between. This is the hot loop.
//! * `exploitability` — one best-response pass. `solve()` runs this every ten
//!   iterations, so it is roughly 1/3 of an iteration-block's cost on top.
//!
//! A fixed iteration count (not "run to convergence") keeps the work per
//! sample identical however fast the code gets. Convergence-to-target timing
//! is the job of `benches/bench.mjs`, which times the real binary.

use criterion::{criterion_group, criterion_main, BatchSize, Criterion};
use postflop_solver::{compute_exploitability, solve_step, PostFlopGame};
use std::time::Duration;

const FLOP: &str = "Qc9c4d";
const FIXTURE: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/benches/fixtures/bench-3bp.json");
const ITERS: u32 = 10;

struct Fixture {
    oop: String,
    ip: String,
    pot: i32,
    stack: i32,
}

fn fixture() -> Fixture {
    let v: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(FIXTURE).expect("read fixture"))
            .expect("parse fixture");
    Fixture {
        oop: v["oop"].as_str().unwrap().to_string(),
        ip: v["ip"].as_str().unwrap().to_string(),
        pot: v["pot"].as_i64().unwrap() as i32,
        stack: v["stack"].as_i64().unwrap() as i32,
    }
}

/// Exactly what `root-ev` does before calling `solve`: compressed storage on.
fn fresh_game(f: &Fixture) -> PostFlopGame {
    let mut game = potluck_solver::build_game(FLOP, &f.oop, &f.ip, f.pot, f.stack);
    game.allocate_memory(true);
    game
}

fn benches(c: &mut Criterion) {
    let f = fixture();
    let threads = std::env::var("RAYON_NUM_THREADS").unwrap_or_else(|_| "default".into());
    eprintln!("bench-3bp/{FLOP}: RAYON_NUM_THREADS={threads}");

    let mut g = c.benchmark_group("bench-3bp");
    g.sample_size(10);
    g.warm_up_time(Duration::from_secs(2));
    g.measurement_time(Duration::from_secs(20));

    g.bench_function("build_allocate", |b| b.iter(|| fresh_game(&f)));

    g.bench_function(format!("dcfr_iterations/{ITERS}"), |b| {
        b.iter_batched(
            || fresh_game(&f),
            |game| {
                for t in 0..ITERS {
                    solve_step(&game, t);
                }
                game // dropped outside the timed region
            },
            BatchSize::PerIteration,
        )
    });

    // Exploitability on a partly-solved game (a fresh game's regrets are all
    // zero, which would under-represent the work in the strategy decode).
    let warm = fresh_game(&f);
    for t in 0..ITERS {
        solve_step(&warm, t);
    }
    g.bench_function("exploitability", |b| {
        b.iter(|| compute_exploitability(&warm))
    });

    g.finish();
}

criterion_group!(solve_benches, benches);
criterion_main!(solve_benches);
