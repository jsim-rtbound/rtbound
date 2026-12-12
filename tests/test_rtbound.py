"""rtbound tests: textbook values, the cobot example, and a soundness sweep
(the replay must never exceed the bound on random systems)."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rtbound.model import Client, Server, System, load  # noqa: E402
from rtbound.rta import analyse, analyse_all  # noqa: E402
from rtbound.sim import replay  # noqa: E402

EX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples")


def bounds(sysm):
    return {r.client: r.bound for r in analyse_all(sysm)}


class Textbook(unittest.TestCase):
    def test_classic_rta_without_servers(self):
        # Buttazzo-style example: (C, T) = (1, 4), (2, 6), (3, 12) -> R = 1, 3, 10
        s = System({"a": Client("a", 3, 4, 4, 1), "b": Client("b", 2, 6, 6, 2), "c": Client("c", 1, 12, 12, 3)}, {})
        self.assertEqual(bounds(s), {"a": 1, "b": 3, "c": 10})
        worst, _ = replay(s, runs=5)
        self.assertEqual(worst, {"a": 1, "b": 3, "c": 10})       # critical instant reached

    def test_server_work_counts_as_client_demand(self):
        s = System({"a": Client("a", 5, 100, 100, 10, [("srv", "m")])}, {"srv": Server("srv", msgs={"m": 7})})
        self.assertEqual(analyse(s, "a").demand, 17)


class Cobot(unittest.TestCase):
    def test_inheritance_bounds_safety_monitor(self):
        b = bounds(load(os.path.join(EX, "cobot.ini")))
        self.assertEqual(b["safety_mon"], 3150)          # 100 + 50 + 3000 blocking by hmi's query
        self.assertEqual(b["servo_loop"], 3340)          # push-through: boosted query runs above servo

    def test_fixed_priority_turns_blocking_into_inversion(self):
        r = analyse(load(os.path.join(EX, "cobot.ini"), fixed=["log_srv"]), "safety_mon")
        self.assertFalse(r.ok)
        self.assertIn("inversion", {k for _, _, _, k in r.interference})
        # safety_mon's log event now runs at priority 10, below servo_loop: only its 100 us of own work preempts
        self.assertEqual(analyse(load(os.path.join(EX, "cobot.ini"), fixed=["log_srv"]), "servo_loop").bound, 290)

    def test_second_receive_thread_removes_blocking(self):
        b = bounds(load(os.path.join(EX, "cobot_pool.ini")))
        self.assertEqual((b["safety_mon"], b["servo_loop"]), (150, 340))

    def test_replay_reaches_the_inheritance_blocking(self):
        worst, _ = replay(load(os.path.join(EX, "cobot.ini")), runs=30)
        self.assertGreater(worst["servo_loop"], 3000)    # the push-through is real, not a pessimism


def random_system(rnd):
    servers = {}
    for k in range(rnd.randint(1, 3)):
        name = f"s{k}"
        msgs = {f"m{q}": rnd.randint(5, 400) for q in range(rnd.randint(1, 2))}
        servers[name] = Server(name, threads=rnd.choice([1, 1, 1, 2]), priority=rnd.randint(1, 80),
                               fixed=rnd.random() < 0.3, msgs=msgs)
    names = sorted(servers)
    for a, b in zip(names, names[1:]):            # occasional nested call down the chain
        if rnd.random() < 0.4:
            m = rnd.choice(list(servers[a].msgs))
            servers[a].nested[m] = [(b, rnd.choice(list(servers[b].msgs)))]
    clients = {}
    prios = rnd.sample(range(5, 90), rnd.randint(2, 5))
    for k, p in enumerate(prios):
        period = rnd.choice([1000, 2000, 2500, 5000, 10000])
        calls = []
        for _ in range(rnd.randint(0, 2)):
            s = rnd.choice(names)
            calls.append((s, rnd.choice(list(servers[s].msgs))))
        clients[f"c{k}"] = Client(f"c{k}", p, period, period, rnd.randint(10, period // 6), calls)
    return System(clients, servers)


class Soundness(unittest.TestCase):
    def test_replay_never_exceeds_bound(self):
        rnd = random.Random(2178)
        checked = violations = 0
        for n in range(150):
            s = random_system(rnd)
            b = bounds(s)
            worst, _ = replay(s, runs=12, seed=n, horizon=40000)
            for c, bound in b.items():
                if bound is not None and bound <= s.clients[c].period:
                    checked += 1
                    if worst[c] > bound:
                        violations += 1
                        print("violation", n, c, worst[c], bound)
        print(f"\n  soundness sweep: {checked} client bounds checked against replay, {violations} exceeded")
        self.assertGreater(checked, 300)
        self.assertEqual(violations, 0)




class Ventilator(unittest.TestCase):
    """fixed-priority channel in the middle of a nested call (examples/ventilator.ini)"""

    def setUp(self):
        self.sysm = load(os.path.join(EX, "ventilator.ini"))

    def test_low_fixed_server_does_not_raise_the_pressure_loop(self):
        r = analyse(self.sysm, "pressure_ctl")
        self.assertEqual(r.blocking, 0)               # bus_srv is only ever raised to 20 < 40
        self.assertEqual(r.bound, 250 + 60 + 200)

    def test_alarm_waits_at_the_fixed_priority(self):
        r = analyse(self.sysm, "alarm_mon")
        self.assertFalse(r.ok)
        self.assertIn("inversion", [k for _, _, _, k in r.interference])

    def test_replay_witnesses_the_missed_alarm(self):
        worst, _ = replay(self.sysm, runs=300)
        self.assertGreater(worst["alarm_mon"], self.sysm.clients["alarm_mon"].deadline)
        self.assertLessEqual(worst["alarm_mon"], analyse(self.sysm, "alarm_mon").bound)

    def test_second_bus_thread_fixes_it(self):
        self.sysm.servers["bus_srv"].threads = 2
        self.assertTrue(all(r.ok for r in analyse_all(self.sysm)))


class Probe(unittest.TestCase):
    """the generated QNX 8.0 program must at least compile against the kernel-call declarations"""

    def test_probe_compiles(self):
        import shutil
        import subprocess
        import tempfile
        from rtbound.probe import generate
        gcc = shutil.which("gcc")
        if not gcc:
            self.skipTest("gcc not installed")
        stub = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qnx_stub")
        for ex in ("cobot.ini", "cobot_pool.ini", "ventilator.ini"):
            with tempfile.TemporaryDirectory() as d:
                src = os.path.join(d, "probe.c")
                with open(src, "w", encoding="utf-8") as f:
                    f.write(generate(load(os.path.join(EX, ex)), ex, "test"))
                out = subprocess.run([gcc, "-fsyntax-only", "-Wall", "-Wextra", "-Werror", "-std=c11",
                                      "-D_POSIX_C_SOURCE=200809L", "-I", stub, src],
                                     capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, ex + "\n" + out.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
