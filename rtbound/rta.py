"""Worst-case response-time bound for one CPU, fixed-priority preemptive
scheduling, synchronous message passing (QNX MsgSend/MsgReceive/MsgReply).

QNX semantics modelled:
  * A server thread that receives a message runs at the sender's priority
    (priority inheritance).  If a higher-priority sender becomes SEND-blocked
    while every receive thread is busy, the lowest busy thread is raised to
    that priority, and the raise follows nested MsgSend() calls.
  * With _NTO_CHF_FIXED_PRIORITY the server thread keeps its own priority.
  * Receive queues are ordered by sender priority.

For client i with priority p:

  floor     the lowest fixed server priority reachable from the servers i calls
            (nested calls included).  While i waits there, the CPU may run
            anything above that level.  theta = min(p, floor).
  E_i       demand: own WCET + all server work done for i (nested included)
  B_i       one in-flight request per client that cannot run during i's
            window (priority below theta): its whole chain if it sits on an
            inheriting server that can be raised, else its work at >= theta.
            Clients that can run add one request that reached an inheriting
            server below theta through a low fixed server (it can be raised).
  I_i       sum_j ceil((R + J_j) / T_j) * C_j over clients j that can run in
            i's window (priority >= theta), C_j = j's work at >= theta.
            J_j (release jitter) is R_j - C_j when j can stall below theta
            and still have work at >= theta afterwards (self-suspension), else 0.
            Lower clients above the floor are counted with J = D - C, which
            assumes they meet their deadlines; the assumption is checked.

  R = E_i + B_i + I_i, iterated to a fixed point.
"""
import math
from dataclasses import dataclass, field


@dataclass
class Result:
    client: str
    priority: int
    period: int
    deadline: int
    demand: int
    blocking: int
    bound: object                       # int, or None if no fixed point below the limit
    blocking_from: list = field(default_factory=list)      # (client, server, msg, work, how)
    interference: list = field(default_factory=list)       # (name, count, cost, kind)
    fixed_floor: object = None                              # lowest fixed server priority below p_i
    jitter: dict = field(default_factory=dict)              # name -> release jitter used
    assumes: list = field(default_factory=list)             # lower clients assumed to meet deadlines
    note: str = ""

    @property
    def ok(self):
        return self.bound is not None and self.bound <= self.deadline


# ------------------------------------------------------------------ structure
def chain(sysm, server, msg, caller_prio, _depth=0):
    """segments (server, msg, own_work, priority) of one request and its nested calls"""
    if _depth > 16:
        raise ValueError(f"call cycle through {server}.{msg}")
    s = sysm.servers[server]
    pr = s.priority if s.fixed else caller_prio
    out = [(server, msg, s.msgs[msg], pr)]
    for ns, nm in s.nested.get(msg, []):
        out += chain(sysm, ns, nm, pr, _depth + 1)
    return out


def chains(sysm, name):
    c = sysm.clients[name]
    return [chain(sysm, s, m, c.priority) for s, m in c.calls]


def closure(sysm, servers):
    """servers reachable through nested calls of any message"""
    out, todo = set(), list(servers)
    while todo:
        s = todo.pop()
        if s in out:
            continue
        out.add(s)
        for nested in sysm.servers[s].nested.values():
            todo += [ns for ns, _ in nested]
    return out


def users(sysm):
    u = {}
    for c in sysm.clients:
        for s, _, _ in sysm.uses(c):
            u.setdefault(s, set()).add(c)
    return u


def floor_of(sysm, name):
    p = sysm.clients[name].priority
    own = closure(sysm, {s for s, _ in sysm.clients[name].calls})
    lows = [sysm.servers[s].priority for s in own if sysm.servers[s].fixed and sysm.servers[s].priority < p]
    return min(lows) if lows else None


def work_at(sysm, name, theta):
    c = sysm.clients[name]
    own = c.wcet if c.priority >= theta else 0
    return own + sum(w for ch in chains(sysm, name) for _, _, w, pr in ch if pr >= theta)


def suspends(sysm, name, theta):
    """can the job stall below theta and still have work at >= theta afterwards?"""
    chs = chains(sysm, name)
    for t, ch in enumerate(chs):
        reach = closure(sysm, {ch[0][0]})
        if any(sysm.servers[s].fixed and sysm.servers[s].priority < theta for s in reach):
            after = sum(w for c2 in chs[t:] for _, _, w, pr in c2 if pr >= theta)
            if after:
                return True
    return False


# ------------------------------------------------------------------ analysis
def _analyse(sysm, name, known, limit_factor=20):
    c = sysm.clients[name]
    p = c.priority
    E = sysm.demand(name)
    floor = floor_of(sysm, name)
    theta = p if floor is None else min(p, floor)
    used_by = users(sysm)

    # inheriting servers that may be raised to >= theta while i's window is open
    above = [k for k in sysm.clients.values() if k.priority >= theta]
    # a server is raised only by requests that reach it at >= theta; a request
    # that passed through a fixed-priority server below theta carries that
    # lower priority (its raise is the separate "raised once" case below)
    raise_set = {seg[0] for k in above for ch in chains(sysm, k.name) for seg in ch if seg[3] >= theta}
    raisable = {s for s in raise_set if not sysm.servers[s].fixed
                and len(used_by.get(s, ())) - 1 >= sysm.servers[s].threads}

    blocking_from, terms, jitter, assumes = [], [], {}, []
    for k in sysm.clients.values():
        if k.name == name:
            continue
        if k.priority >= theta:
            # a request of k that travelled below theta (through a low fixed
            # server) can sit on a raisable server and be raised: once
            low = None
            for (s, m), ch in zip(k.calls, chains(sysm, k.name)):
                segs = [seg for seg in ch if seg[3] < theta and not sysm.servers[seg[0]].fixed]
                hit = next((seg for seg in segs if seg[0] in raisable), None)
                if hit is not None:
                    w = sum(seg[2] for seg in segs)
                    if low is None or w > low[3]:
                        low = (k.name, hit[0], hit[1], w, "raised")
            if low:
                blocking_from.append(low)
            C = work_at(sysm, k.name, theta)
            if not C:
                continue
            if k.priority >= p:
                kind = "higher"
                if k.name not in known:          # equal priority, not analysed yet
                    J = max(0, k.deadline - C)
                    assumes.append(k.name)
                elif suspends(sysm, k.name, theta):
                    rk = known[k.name].bound
                    if rk is None:
                        return Result(name, p, c.period, c.deadline, E, 0, None, fixed_floor=floor,
                                      note=f"{k.name} is unbounded")
                    J = max(0, rk - C)
                else:
                    J = 0
            else:
                kind = "inversion"
                J = max(0, k.deadline - C)
                assumes.append(k.name)
            jitter[k.name] = J
            terms.append((k.name, k.period, C, kind, J))
        else:
            best = None
            for (s, m), ch in zip(k.calls, chains(sysm, k.name)):
                hit = next((seg[0] for seg in ch if seg[0] in raisable), None)
                if hit is not None:
                    cand = (sysm.work(s, m), s, m, "inherit")
                else:
                    w = sum(seg[2] for seg in ch if seg[3] >= theta)
                    cand = (w, s, m, "fixed") if w else None
                if cand and (best is None or cand[0] > best[0]):
                    best = cand
            if best:
                blocking_from.append((k.name, best[1], best[2], best[0], best[3]))
    B = sum(x[3] for x in blocking_from)

    limit = limit_factor * max(c.deadline, c.period)
    R = E + B
    while True:
        nxt = E + B + sum(math.ceil((R + J) / T) * C for _, T, C, _, J in terms)
        if nxt == R:
            break
        if nxt > limit:
            R = None
            break
        R = nxt
    inter = [(n, math.ceil((R + J) / T) if R else None, C, kind) for n, T, C, kind, J in terms]
    return Result(name, p, c.period, c.deadline, E, B, R, blocking_from, inter, floor, jitter, assumes)


def analyse_all(sysm):
    order = sorted(sysm.clients, key=lambda n: -sysm.clients[n].priority)
    known = {}
    for n in order:
        known[n] = _analyse(sysm, n, known)
    changed = True
    while changed:                       # lower clients assumed to meet their deadlines
        changed = False
        for n in order:
            r = known[n]
            if r.bound is None:
                continue
            bad = [k for k in r.assumes if not known[k].ok]
            if bad:
                r.bound = None
                r.note = f"depends on {', '.join(bad)} meeting its deadline"
                changed = True
    return [known[n] for n in order]


def analyse(sysm, name):
    return {r.client: r for r in analyse_all(sysm)}[name]
