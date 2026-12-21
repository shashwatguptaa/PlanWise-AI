"""All offsets are real minutes since the first local midnight, measured in UTC."""

from collections import Counter
from dataclasses import dataclass
from math import ceil


@dataclass
class Job:
    key: int
    minutes: int
    minimum: int
    split: bool
    rank: int
    deadline: int
    requires: set[int]
    reserved_end: int = 0
    reserved_start: int | None = None
    reason: str | None = None


@dataclass(frozen=True, order=True)
class Block:
    start: int
    end: int
    key: int
    day: int


@dataclass
class Horizon:
    slots: list[tuple[int, int, int]]
    capacity: list[int]
    focus: list[tuple[int, int]]
    gap: int
    preferred: int
    end: int
    grid: int = 5


def ordered(jobs):
    # Inherit urgency from dependents so an important task's prerequisites run early.
    ranks = {k: (j.deadline, -j.rank, k) for k, j in jobs.items()}
    for j in reversed(list(jobs.values())):
        for p in j.requires:
            ranks[p] = min(ranks[p], ranks[j.key])
    done = set()
    while len(done) < len(jobs):
        ready = [j for j in jobs.values() if j.key not in done and j.requires <= done]
        job = min(ready, key=lambda j: (ranks[j.key], j.key))
        yield job
        done.add(job.key)


def greedy(jobs, h):
    blocks = []
    ends = {}
    capacity = h.capacity.copy()
    for job in ordered(jobs):
        if job.reason or not job.requires <= ends.keys():
            continue
        cursor = max((ends[k] for k in job.requires), default=0)
        if (
            job.requires
            and job.reserved_start is not None
            and cursor > job.reserved_start
        ):
            continue
        tentative = []
        left = job.minutes
        if left > sum(capacity):
            continue
        choices = []
        for a, b, d in h.slots:
            b = min(b, job.deadline)
            for old in blocks:
                if old.end + h.gap <= a:
                    continue
                if old.start - h.gap >= b:
                    break
                if old.start - h.gap > a:
                    choices.append((a, old.start - h.gap, d))
                a = max(a, old.end + h.gap)
            if a < b:
                choices.append((a, b, d))
        while left:
            # Prefer one later uninterrupted slot to splitting across small gaps.
            candidates = choices
            if left <= h.preferred and job.split:

                def fits(slot, remaining=left, earliest=cursor):
                    start, end, day = slot
                    rounded = ((max(earliest, start) + h.grid - 1) // h.grid) * h.grid
                    return min(capacity[day], end - rounded) >= remaining

                candidates = sorted(choices, key=fits, reverse=True)
            for a, b, d in candidates:
                a = ((max(cursor, a) + h.grid - 1) // h.grid) * h.grid
                room = min(capacity[d], b - a)
                size = min(left, room, h.preferred) if job.split else left
                if 0 < left - size < job.minimum:
                    size = left - job.minimum
                if not job.minimum <= size <= min(room, h.preferred):
                    continue
                tentative.append(Block(a, a + size, job.key, d))
                cursor = a + size + h.gap
                capacity[d] -= size
                left -= size
                break
            else:
                break
        if left:
            for block in tentative:
                capacity[block.day] += block.end - block.start
            continue
        blocks.extend(tentative)
        blocks.sort()
        ends[job.key] = max(job.reserved_end, tentative[-1].end if tentative else 0)
    return sorted(blocks)


def validate(jobs, h, blocks):
    used = Counter()
    previous = None
    by_task = {k: [] for k in jobs}
    for block in sorted(blocks):
        j = jobs[block.key]
        size = block.end - block.start
        if (
            j.reason
            or block.start % h.grid
            or size > h.preferred
            or size < j.minimum
            or block.end > j.deadline
            or (previous and block.start < previous.end + h.gap)
            or not any(
                d == block.day and a <= block.start < block.end <= b
                for a, b, d in h.slots
            )
        ):
            return False
        used[block.day] += size
        if used[block.day] > h.capacity[block.day]:
            return False
        previous = block
        by_task[j.key].append(block)
    ends = {}
    for j in jobs.values():
        rows = by_task[j.key]
        if j.reason or (not rows and j.minutes):
            continue
        earliest = max((ends.get(p, h.end + 1) for p in j.requires), default=0)
        if not j.requires <= ends.keys() or (
            j.requires and j.reserved_start is not None and j.reserved_start < earliest
        ):
            if rows:
                return False
            continue
        if rows and (
            rows[0].start < earliest
            or (not j.split and len(rows) > 1)
            or sum(b.end - b.start for b in rows) != j.minutes
        ):
            return False
        ends[j.key] = max(j.reserved_end, rows[-1].end if rows else 0)
    return True


def score(jobs, blocks):
    return sum(jobs[k].rank * jobs[k].minutes for k in {b.key for b in blocks})


def optimize(jobs, h, baseline):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    choices = []
    intervals = []
    loads = [[] for _ in h.capacity]
    selected = {}
    ends = {}
    rewards = []
    costs = []
    for j in jobs.values():
        take = model.new_bool_var(f"task_{j.key}")
        selected[j.key] = take
        if j.reason:
            model.add(take == 0)
        for p in j.requires:
            model.add(take <= selected[p])
            if j.reserved_start is not None:
                model.add(ends[p] <= j.reserved_start).only_enforce_if(take)
        last = None
        if j.minutes and not j.reason:
            n = ceil(j.minutes / h.preferred) if j.split else 1
            if n < 1 or len(choices) + n > 250 or len(h.slots) * n > 5000:
                return baseline, "greedy (size limit)"
            rewards.append(j.rank * j.minutes * take)
            for i in range(n):
                size = j.minutes // n + int(i < j.minutes % n)
                start = model.new_int_var(0, h.end, "start")
                model.add(
                    start == h.grid * model.new_int_var(0, h.end // h.grid, "tick")
                )
                flags = []
                for a, b, d in h.slots:
                    latest = min(b, j.deadline) - size
                    if latest < a or h.capacity[d] < size:
                        continue
                    flag = model.new_bool_var("slot")
                    flags.append(flag)
                    model.add_linear_constraint(start, a, latest).only_enforce_if(flag)
                    loads[d].append(size * flag)
                model.add(sum(flags) == take)
                model.add(start == 0).only_enforce_if(take.Not())
                for p in j.requires:
                    model.add(start >= ends[p]).only_enforce_if(take)
                if last is not None:
                    model.add(start >= last + h.gap).only_enforce_if(take)
                last = start + size
                intervals.append(
                    model.new_optional_fixed_size_interval_var(
                        start, size + h.gap, take, "work"
                    )
                )
                choices.append((j.key, start, size))
                costs.append(start * j.rank)
                focus = []
                for a, b in h.focus:
                    if b - a >= size:
                        hit = model.new_bool_var("focus")
                        model.add_linear_constraint(start, a, b - size).only_enforce_if(
                            hit
                        )
                        focus.append(hit)
                if focus:
                    model.add(sum(focus) <= take)
                    costs.append((take - sum(focus)) * 180 * j.rank)
        finish = model.new_int_var(0, max(h.end, j.reserved_end), "finish")
        model.add_max_equality(
            finish, [j.reserved_end, last if last is not None else 0]
        )
        ends[j.key] = finish
    if not choices:
        return baseline, "greedy"
    model.add_no_overlap(intervals)
    for terms, limit in zip(loads, h.capacity, strict=True):
        model.add(sum(terms) <= limit)
    # Penalize concentration using the sum of squared daily loads, including prior bookings.
    if len(loads) > 1:
        for d, terms in enumerate(loads):
            used = max(h.capacity) - h.capacity[d]
            total = model.new_int_var(0, 1440, "daily")
            model.add(total == used + sum(terms))
            square = model.new_int_var(0, 1440 * 1440, "load_cost")
            model.add_multiplication_equality(square, [total, total])
            costs.append(3 * square)
    model.maximize(sum(rewards) * 100000000 - sum(costs))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 2
    solver.parameters.num_search_workers = 1
    if solver.solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return baseline, "greedy (solver fallback)"
    blocks = []
    for key, start, size in choices:
        if solver.value(selected[key]):
            a = solver.value(start)
            day = next(d for lo, hi, d in h.slots if lo <= a < hi)
            blocks.append(Block(a, a + size, key, day))
    if score(jobs, blocks) < score(jobs, baseline):
        return baseline, "greedy (better coverage)"
    return sorted(blocks), "cp_sat"
