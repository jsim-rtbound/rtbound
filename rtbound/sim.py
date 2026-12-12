"""Discrete-event replay of the same system: one CPU, preemptive fixed
priorities (FIFO within a priority), synchronous MsgSend() to servers whose
receive threads inherit the sender's priority (unless fixed), priority-ordered
message queues, and boosting of a busy server thread when a higher-priority
client becomes SEND-blocked on it.

Each client job runs its own computation first, then its calls in order.
"""
import random


class Frame:
    __slots__ = ("steps", "idx", "req", "release")

    def __init__(self, steps, req=None, release=None):
        self.steps = steps          # list of ["cpu", remaining] or ["call", server, msg]
        self.idx = 0
        self.req = req
        self.release = release


class Req:
    __slots__ = ("sender", "server", "msg", "prio", "seq")

    def __init__(self, sender, server, msg, prio, seq):
        self.sender, self.server, self.msg, self.prio, self.seq = sender, server, msg, prio, seq


class Thread:
    __slots__ = ("name", "base", "eff", "kind", "stack", "state", "since", "server", "waiting_on")

    def __init__(self, name, base, kind, server=None):
        self.name, self.base, self.eff, self.kind = name, base, base, kind
        self.stack, self.state, self.since = [], "idle", 0
        self.server = server            # for server threads: server name
        self.waiting_on = None          # Req this thread is blocked on


class Sim:
    def __init__(self, sysm, offsets=None):
        self.s = sysm
        self.t = 0
        self.seq = 0
        self.clients = {n: Thread(n, c.priority, "client") for n, c in sysm.clients.items()}
        self.pool = {n: [Thread(f"{n}#{k}", s.priority, "server", n) for k in range(s.threads)]
                     for n, s in sysm.servers.items()}
        self.queue = {n: [] for n in sysm.servers}
        self.jobs = {n: [] for n in sysm.clients}
        offsets = offsets or {}
        self.next_rel = {n: offsets.get(n, c.offset) for n, c in sysm.clients.items()}
        self.worst = {n: 0 for n in sysm.clients}
        self.misses = {n: 0 for n in sysm.clients}
        self.done = {n: 0 for n in sysm.clients}

    # ------------------------------------------------------------ helpers
    def job_steps(self, name):
        c = self.s.clients[name]
        return [["cpu", c.wcet]] + [["call", s, m] for s, m in c.calls]

    def service_steps(self, server, msg):
        srv = self.s.servers[server]
        return [["cpu", srv.msgs[msg]]] + [["call", s, m] for s, m in srv.nested.get(msg, [])]

    def ready(self, th):
        th.state = "ready"
        th.since = self.t

    def set_eff(self, th, prio):
        if th.eff != prio:
            th.eff = prio
            if th.state == "ready":
                th.since = self.t            # moved to the tail of the new priority
        # propagate to the server it waits on (transitive inheritance): the
        # thread already serving its message inherits directly, a queued
        # message raises the server like any new higher-priority sender
        if th.waiting_on is not None:
            r = th.waiting_on
            if prio > r.prio:
                r.prio = prio
                serving = next((x for x in self.pool[r.server] if x.stack and x.stack[0].req is r), None)
                if serving is None:
                    self.boost(r.server, prio)
                elif not self.s.servers[r.server].fixed and serving.eff < prio:
                    self.set_eff(serving, prio)

    def boost(self, server, prio):
        srv = self.s.servers[server]
        if srv.fixed:
            return
        busy = [th for th in self.pool[server] if th.state != "idle"]
        if len(busy) < len(self.pool[server]):
            return                            # a free thread will take it
        low = min(busy, key=lambda th: th.eff)
        if low.eff < prio:
            self.set_eff(low, prio)

    def dispatch(self, server):
        q = self.queue[server]
        for th in self.pool[server]:
            if not q:
                return
            if th.state == "idle":
                q.sort(key=lambda r: (-r.prio, r.seq))
                r = q.pop(0)
                th.stack = [Frame(self.service_steps(server, r.msg), req=r)]
                th.eff = th.base if self.s.servers[server].fixed else r.prio
                self.ready(th)
        if q:
            self.boost(server, max(r.prio for r in q))

    def send(self, th, server, msg):
        self.seq += 1
        r = Req(th, server, msg, th.eff, self.seq)
        th.state = "blocked"
        th.waiting_on = r
        self.queue[server].append(r)
        self.dispatch(server)

    def reply(self, th):
        frame = th.stack.pop()
        sender = frame.req.sender
        sender.waiting_on = None
        sender.stack[-1].idx += 1
        self.ready(sender)
        th.state = "idle"
        th.eff = th.base
        self.dispatch(th.server)

    def start_job(self, name):
        th = self.clients[name]
        if th.state == "idle" and self.jobs[name]:
            th.stack = [Frame(self.job_steps(name), release=self.jobs[name].pop(0))]
            th.eff = th.base
            self.ready(th)

    def settle(self, th):
        """run one zero-time step of th (a call, a reply, or the end of a job)"""
        if th.state == "ready":
            f = th.stack[-1]
            if f.idx >= len(f.steps):
                if th.kind == "client":
                    rt = self.t - f.release
                    self.worst[th.name] = max(self.worst[th.name], rt)
                    self.done[th.name] += 1
                    if rt > self.s.clients[th.name].deadline:
                        self.misses[th.name] += 1
                    th.stack = []
                    th.state = "idle"
                    self.start_job(th.name)
                else:
                    self.reply(th)
                return
            step = f.steps[f.idx]
            if step[0] == "cpu":
                if step[1] > 0:
                    return
                f.idx += 1
            else:
                self.send(th, step[1], step[2])

    def all_threads(self):
        yield from self.clients.values()
        for p in self.pool.values():
            yield from p

    # ------------------------------------------------------------ run
    def settle_top(self):
        """zero-time steps (MsgSend, MsgReply, job end) happen only when the
        thread holds the CPU: settle the highest-priority ready thread until it
        has CPU work.  Returns the ready list."""
        while True:
            ready = [th for th in self.all_threads() if th.state == "ready"]
            if not ready:
                return ready, None
            run = max(ready, key=lambda th: (th.eff, -th.since))
            f = run.stack[-1]
            if f.idx >= len(f.steps) or f.steps[f.idx][0] != "cpu" or f.steps[f.idx][1] <= 0:
                self.settle(run)
                continue
            return ready, run

    def run(self, horizon):
        while self.t < horizon:
            self.settle_top()          # work that ends at t completes before releases at t
            for n, c in self.s.clients.items():
                while self.next_rel[n] <= self.t:
                    self.jobs[n].append(self.next_rel[n])
                    self.next_rel[n] += c.period
                    self.start_job(n)
            ready, run = self.settle_top()
            nxt_rel = min(self.next_rel.values())
            if not ready:
                self.t = nxt_rel
                continue
            step = run.stack[-1].steps[run.stack[-1].idx]
            dt = min(step[1], nxt_rel - self.t)
            dt = max(dt, 0)
            if dt == 0 and nxt_rel <= self.t:
                continue
            step[1] -= dt
            self.t += dt
        return self


def replay(sysm, horizon=None, runs=60, seed=1):
    """worst observed response per client over a synchronous release and random phasings"""
    periods = [c.period for c in sysm.clients.values()]
    horizon = horizon or min(2_000_000, 4 * max(periods) + 10 * max(c.deadline for c in sysm.clients.values()))
    rnd = random.Random(seed)
    worst = {n: 0 for n in sysm.clients}
    misses = {n: 0 for n in sysm.clients}
    for r in range(runs):
        offs = None if r == 0 else {n: rnd.randrange(0, c.period) for n, c in sysm.clients.items()}
        if r == 1:  # lower priorities released just before higher ones: the blocking case
            order = sorted(sysm.clients.values(), key=lambda c: c.priority)
            offs = {c.name: k for k, c in enumerate(order)}
        sim = Sim(sysm, offs).run(horizon)
        for n in worst:
            worst[n] = max(worst[n], sim.worst[n])
            misses[n] += sim.misses[n]
    return worst, misses
