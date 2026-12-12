"""rtbound - worst-case response times for QNX 8.0 message-passing systems.

  rtbound check SYSTEM.ini [--fixed SRV] [--inherit SRV] [--why CLIENT] [--no-sim]
  rtbound fix   SYSTEM.ini          try the QNX-level fixes for every missed deadline
  rtbound probe SYSTEM.ini -o probe.c   QNX 8.0 C program that runs the model and checks the bounds
"""
import argparse
import copy
import os
import sys

from . import __version__
from .model import load
from .rta import analyse, analyse_all
from .sim import replay

RED, GRN, YEL, DIM, BOLD, OFF = "\033[31m", "\033[32m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


def paint(s, c):
    return f"{c}{s}{OFF}" if (sys.stdout.isatty() or os.environ.get("FORCE_COLOR")) else s


def us(v):
    if v is None:
        return "unbounded"
    return f"{v / 1000:.2f} ms" if v >= 1000 else f"{v} us"


def table(sysm, results, worst=None):
    print(f"  {'client':<12}{'prio':>5}{'period':>10}{'deadline':>10}{'demand':>10}{'blocking':>10}"
          f"{'bound':>11}{'replayed':>11}  verdict")
    for r in results:
        sim = us(worst[r.client]) if worst else "-"
        if r.ok:
            verdict = paint("meets", GRN)
        elif worst and worst[r.client] > r.deadline:
            verdict = paint("MISSES (replayed)", RED)
        else:
            verdict = paint("NOT GUARANTEED", YEL)
        print(f"  {r.client:<12}{r.priority:>5}{us(r.period):>10}{us(r.deadline):>10}{us(r.demand):>10}"
              f"{us(r.blocking):>10}{us(r.bound):>11}{sim:>11}  {verdict}")


def why(sysm, r):
    print(paint(f"\nwhy {r.client} takes up to {us(r.bound)}", BOLD))
    c = sysm.clients[r.client]
    print(f"  {us(c.wcet):>10}  own computation")
    for s, m in c.calls:
        print(f"  {us(sysm.work(s, m)):>10}  {s}.{m} served on its behalf (inherits priority {c.priority})"
              if not sysm.servers[s].fixed else
              f"  {us(sysm.work(s, m)):>10}  {s}.{m} served at {s}'s fixed priority {sysm.servers[s].priority}")
    for k, s, m, w, how in r.blocking_from:
        text = {"inherit": f"blocking: {s} busy with {k}'s {m}, raised to >= {r.priority if r.fixed_floor is None else min(r.priority, r.fixed_floor)} by inheritance",
                "fixed": f"{k}'s {m} on fixed-priority {s} runs above {r.client} (one request in flight)",
                "raised": f"{k}'s {m} reached {s} below priority {r.priority} and can be raised (once)"}[how]
        print(paint(f"  {us(w):>10}  {text}", YEL))
    for n, cnt, cost, kind in r.interference:
        if not cnt:
            continue
        J = r.jitter.get(n, 0)
        late = f", released up to {us(J)} late" if J and kind == "higher" else ""
        label = {"higher": f"preempts (higher priority{late})",
                 "inversion": f"runs while {r.client} waits at fixed priority {r.fixed_floor} (inversion)"}[kind]
        print(paint(f"  {us(cnt * cost):>10}  {cnt} x {n} ({us(cost)})  {label}", RED if kind == "inversion" else ""))
    if r.note:
        print(paint(f"  note: {r.note}", YEL))
    print(f"  {'-' * 10}\n  {us(r.bound):>10}  bound   (deadline {us(r.deadline)})")


def cmd_check(a):
    sysm = load(a.system, a.fixed, a.inherit)
    res = analyse_all(sysm)
    worst = None if a.no_sim else replay(sysm, runs=a.runs)[0]
    flags = ", ".join(f"{n}{' (fixed priority)' if s.fixed else ''}" for n, s in sysm.servers.items())
    print(paint(f"rtbound {__version__}", BOLD) + f" - {a.system}: {len(sysm.clients)} clients, servers: {flags}")
    table(sysm, res, worst)
    if worst:
        bad = [r.client for r in res if r.bound is not None and worst[r.client] > r.bound]
        print(paint(f"  replay exceeded the bound for: {', '.join(bad)}", RED) if bad else
              paint(f"  replay ({a.runs} phasings) stayed within every bound", DIM))
    for r in res:
        if a.why == r.client or (a.why == "all") or (a.why is None and not r.ok):
            why(sysm, r)
    return 0 if all(r.ok for r in res) else 1


def cmd_fix(a):
    base = load(a.system)
    res = {r.client: r for r in analyse_all(base)}
    missing = [n for n, r in res.items() if not r.ok]
    if not missing:
        print(paint("every deadline is met; nothing to fix", GRN))
        return 0
    print(paint(f"missed: {', '.join(missing)}", RED))
    tried = []
    for s in base.servers.values():
        alt = copy.deepcopy(base)
        alt.servers[s.name].fixed = not s.fixed
        tried.append((f"create {s.name}'s channel {'without' if s.fixed else 'with'} _NTO_CHF_FIXED_PRIORITY"
                      + ("" if s.fixed else f" (priority {s.priority})"), alt))
        alt = copy.deepcopy(base)
        alt.servers[s.name].threads += 1
        tried.append((f"give {s.name} {s.threads + 1} receive threads", alt))
    alt = copy.deepcopy(base)
    order = sorted(alt.clients.values(), key=lambda c: (c.deadline, c.period))
    prios = sorted((c.priority for c in alt.clients.values()), reverse=True)
    for c, p in zip(order, prios):
        c.priority = p
    tried.append(("deadline-monotonic priorities: " + ", ".join(f"{c.name}={c.priority}" for c in order), alt))
    for label, alt in tried:
        r2 = {r.client: r for r in analyse_all(alt)}
        ok = all(r.ok for r in r2.values())
        detail = ", ".join(f"{n} {us(res[n].bound)} -> {us(r2[n].bound)}" for n in missing)
        broken = [n for n in r2 if res[n].ok and not r2[n].ok]
        if broken:
            detail += paint("; but " + ", ".join(f"{n} {us(res[n].bound)} -> {us(r2[n].bound)}" for n in broken)
                            + " misses", RED)
        verdict = paint("fixes it", GRN) if ok else paint("breaks another", RED) if broken else paint("not enough", YEL)
        print(f"  {verdict:<20} {label}\n      {detail}")
    return 1


def cmd_probe(a):
    from .probe import generate
    sysm = load(a.system, a.fixed, a.inherit)
    code = generate(sysm, os.path.basename(a.system), __version__)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(code)
    print(f"wrote {a.out}: {len(sysm.clients)} client threads, "
          f"{sum(s.threads for s in sysm.servers.values())} server threads on {len(sysm.servers)} channels")
    print("  build on the host:  qcc -Vgcc_ntox86_64 -O2 -o probe " + os.path.basename(a.out))
    print("  run on the target:  ./probe 10")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rtbound", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"rtbound {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("system")
    c.add_argument("--fixed", action="append", default=[], help="treat SERVER as _NTO_CHF_FIXED_PRIORITY")
    c.add_argument("--inherit", action="append", default=[], help="treat SERVER as inheriting")
    c.add_argument("--why", help="explain one client (or 'all')")
    c.add_argument("--no-sim", action="store_true")
    c.add_argument("--runs", type=int, default=300)
    c.set_defaults(fn=cmd_check)
    f = sub.add_parser("fix")
    f.add_argument("system")
    f.set_defaults(fn=cmd_fix)
    pr = sub.add_parser("probe")
    pr.add_argument("system")
    pr.add_argument("-o", "--out", default="probe.c")
    pr.add_argument("--fixed", action="append", default=[])
    pr.add_argument("--inherit", action="append", default=[])
    pr.set_defaults(fn=cmd_probe)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
