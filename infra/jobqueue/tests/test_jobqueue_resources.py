"""resources.py: how much RAM and how many cores this machine has, and how
many solves it should run at once (issue #4).

Every reader is fed strings or fakes, so no test depends on the machine it
runs on."""

from __future__ import annotations

import pytest

from infra.jobqueue.resources import (
    DEFAULT_RESERVE_BYTES,
    DEFAULT_SOLVE_BYTES,
    GIB,
    Concurrency,
    OverCap,
    parse_cgroup_memory_max,
    parse_meminfo,
    parse_sysctl_memsize,
    plan_concurrency,
    total_memory_bytes,
    usable_cores,
)

# --- parsers ---------------------------------------------------------------------


def test_parse_sysctl_memsize():
    assert parse_sysctl_memsize("51539607552\n") == 51539607552
    assert parse_sysctl_memsize("") is None
    assert parse_sysctl_memsize("garbage") is None


def test_parse_meminfo_reads_memtotal_in_kib():
    text = "MemTotal:       16384000 kB\nMemFree:         1000 kB\n"
    assert parse_meminfo(text) == 16384000 * 1024
    assert parse_meminfo("MemFree: 1 kB\n") is None


def test_parse_cgroup_memory_max():
    assert parse_cgroup_memory_max("max\n") is None
    assert parse_cgroup_memory_max("12884901888\n") == 12884901888
    # cgroup v1 reports "no limit" as a huge number near 2^63
    assert parse_cgroup_memory_max("9223372036854771712\n") is None
    assert parse_cgroup_memory_max("") is None


# --- total_memory_bytes ------------------------------------------------------------


def files(mapping):
    return lambda path: mapping.get(path)


MEMINFO_32G = f"MemTotal: {32 * 1024 * 1024} kB\n"


def test_linux_takes_the_smallest_of_cgroup_v2_v1_and_memtotal():
    read = files({
        "/proc/meminfo": MEMINFO_32G,
        "/sys/fs/cgroup/memory.max": f"{12 * GIB}\n",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes": f"{20 * GIB}\n",
    })
    assert total_memory_bytes(env={}, system="Linux", read=read) == 12 * GIB


def test_linux_ignores_an_unlimited_cgroup():
    read = files({"/proc/meminfo": MEMINFO_32G, "/sys/fs/cgroup/memory.max": "max\n"})
    assert total_memory_bytes(env={}, system="Linux", read=read) == 32 * GIB


def test_linux_v1_limit_applies_when_smaller():
    read = files({"/proc/meminfo": MEMINFO_32G, "/sys/fs/cgroup/memory/memory.limit_in_bytes": f"{4 * GIB}\n"})
    assert total_memory_bytes(env={}, system="Linux", read=read) == 4 * GIB


def test_macos_uses_sysctl():
    assert total_memory_bytes(env={}, system="Darwin", sysctl=lambda: "51539607552\n") == 51539607552


def test_env_override_wins():
    read = files({"/proc/meminfo": MEMINFO_32G})
    assert total_memory_bytes(env={"JOBQUEUE_RAM_BYTES": str(8 * GIB)}, system="Linux", read=read) == 8 * GIB


def test_env_override_must_be_a_positive_integer():
    with pytest.raises(ValueError, match="JOBQUEUE_RAM_BYTES"):
        total_memory_bytes(env={"JOBQUEUE_RAM_BYTES": "48GB"}, system="Linux", read=files({}))
    with pytest.raises(ValueError, match="JOBQUEUE_RAM_BYTES"):
        total_memory_bytes(env={"JOBQUEUE_RAM_BYTES": "0"}, system="Linux", read=files({}))


def test_unreadable_memory_is_none():
    assert total_memory_bytes(env={}, system="Linux", read=files({})) is None
    assert total_memory_bytes(env={}, system="Darwin", sysctl=lambda: None) is None
    assert total_memory_bytes(env={}, system="Windows") is None


# --- usable_cores ------------------------------------------------------------------


def test_cores_prefers_affinity_then_cpu_count_then_one():
    assert usable_cores(env={}, affinity=lambda: {0, 1, 2, 3}, cpu_count=lambda: 12) == 4
    assert usable_cores(env={}, affinity=None, cpu_count=lambda: 12) == 12
    assert usable_cores(env={}, affinity=None, cpu_count=lambda: None) == 1


def test_cores_env_override():
    assert usable_cores(env={"JOBQUEUE_CORES": "6"}, affinity=None, cpu_count=lambda: 12) == 6
    with pytest.raises(ValueError, match="JOBQUEUE_CORES"):
        usable_cores(env={"JOBQUEUE_CORES": "zero"}, affinity=None, cpu_count=lambda: 12)


# --- plan_concurrency ----------------------------------------------------------------


def test_defaults_are_11_2_gib_per_solve_and_8_gib_reserve():
    assert DEFAULT_SOLVE_BYTES == int(11.2 * GIB)
    assert DEFAULT_RESERVE_BYTES == 8 * GIB


@pytest.mark.parametrize(
    "ram_gib, cores, kwargs, workers, threads, cap",
    [
        (48, 12, {}, 3, 4, 3),                              # the owner's Mac
        (16, 12, {}, 1, 12, 1),
        (48, 12, {"workers": 2}, 2, 6, 3),
        (48, 12, {"solve_bytes": 1 * GIB, "workers": 4}, 4, 3, 40),  # fixture-sized solves
        (48, 12, {"threads": 8}, 3, 8, 3),                  # thread override kept as given
        (48, 12, {"workers": 1}, 1, 12, 3),
        (64, 12, {}, 5, 2, 5),
        (48, 2, {}, 3, 1, 3),                               # never fewer than one thread
    ],
)
def test_plan_table(ram_gib, cores, kwargs, workers, threads, cap):
    c = plan_concurrency(ram_gib * GIB, cores, **kwargs)
    assert isinstance(c, Concurrency)
    assert (c.workers, c.threads, c.cap) == (workers, threads, cap)


def test_a_machine_smaller_than_one_solve_runs_one_and_says_it_will_swap():
    c = plan_concurrency(8 * GIB, 8)
    assert (c.workers, c.threads, c.cap) == (1, 8, 1)
    assert any("swap" in r for r in c.reasons)


def test_unknown_ram_runs_one():
    c = plan_concurrency(None, 12)
    assert (c.workers, c.threads, c.cap) == (1, 12, 1)
    assert any("RAM unknown" in r for r in c.reasons)


def test_over_cap_raises_with_a_useful_message():
    with pytest.raises(OverCap) as exc:
        plan_concurrency(48 * GIB, 12, workers=5)
    msg = str(exc.value)
    assert "5" in msg and "3" in msg              # asked, allowed
    assert "48.0 GiB" in msg and "11.2 GiB" in msg
    assert "--solve-gb" in msg and "--reserve-gb" in msg


def test_over_cap_with_unknown_ram_points_at_the_override():
    with pytest.raises(OverCap, match="JOBQUEUE_RAM_BYTES"):
        plan_concurrency(None, 12, workers=2)


def test_invalid_inputs_are_rejected():
    for bad in [dict(workers=0), dict(threads=0), dict(solve_bytes=0), dict(reserve_bytes=-1), dict(workers="many")]:
        with pytest.raises(ValueError):
            plan_concurrency(48 * GIB, 12, **bad)


def test_summary_line():
    line = plan_concurrency(48 * GIB, 12).summary()
    assert line == (
        "concurrency: 3 workers x 4 threads "
        "(RAM 48.0 GiB - reserve 8.0 GiB) / 11.2 GiB per solve; 12 cores"
    )


def test_summary_line_names_the_ram_cap_when_running_fewer_workers_than_it():
    line = plan_concurrency(48 * GIB, 12, workers=1).summary()
    assert line == (
        "concurrency: 1 workers x 12 threads; RAM would allow up to 3 "
        "((RAM 48.0 GiB - reserve 8.0 GiB) / 11.2 GiB per solve, --workers auto); 12 cores"
    )


# --- cgroup v2 limits on the process's own cgroup (bare Linux under systemd) -------


def test_cgroup_v2_limit_paths_walk_from_own_cgroup_to_the_root():
    from infra.jobqueue.resources import cgroup_v2_memory_max_paths

    text = "0::/user.slice/user-1000.slice/session-3.scope\n"
    assert cgroup_v2_memory_max_paths(text) == [
        "/sys/fs/cgroup/user.slice/user-1000.slice/session-3.scope/memory.max",
        "/sys/fs/cgroup/user.slice/user-1000.slice/memory.max",
        "/sys/fs/cgroup/user.slice/memory.max",
        "/sys/fs/cgroup/memory.max",
    ]
    # inside a container's cgroup namespace the own path is "/"
    assert cgroup_v2_memory_max_paths("0::/\n") == ["/sys/fs/cgroup/memory.max"]
    # cgroup v1 only (no "0::" line), or unreadable
    assert cgroup_v2_memory_max_paths("4:memory:/user.slice\n") == ["/sys/fs/cgroup/memory.max"]
    assert cgroup_v2_memory_max_paths(None) == ["/sys/fs/cgroup/memory.max"]


def test_linux_honours_a_systemd_slice_limit_above_the_process():
    read = files({
        "/proc/meminfo": MEMINFO_32G,
        "/proc/self/cgroup": "0::/system.slice/solver.service\n",
        "/sys/fs/cgroup/system.slice/solver.service/memory.max": "max\n",
        "/sys/fs/cgroup/system.slice/memory.max": f"{10 * GIB}\n",
        "/sys/fs/cgroup/memory.max": "max\n",
    })
    assert total_memory_bytes(env={}, system="Linux", read=read) == 10 * GIB


def test_linux_takes_the_tightest_limit_on_the_cgroup_path():
    read = files({
        "/proc/meminfo": MEMINFO_32G,
        "/proc/self/cgroup": "0::/a/b\n",
        "/sys/fs/cgroup/a/b/memory.max": f"{6 * GIB}\n",
        "/sys/fs/cgroup/a/memory.max": f"{12 * GIB}\n",
    })
    assert total_memory_bytes(env={}, system="Linux", read=read) == 6 * GIB
