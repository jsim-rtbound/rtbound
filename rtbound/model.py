"""System model: periodic client threads that call servers with MsgSend().

Units are microseconds.  A system file is INI:

    [client servo_loop]          ; a periodic thread
    priority = 50
    period   = 1000
    deadline = 1000              ; default: period
    wcet     = 150               ; its own computation per job
    calls    = enc_srv.read      ; MsgSend() calls per job, in order

    [server log_srv]             ; a server process (name_attach + MsgReceive loop)
    threads        = 1           ; receive threads
    priority       = 10          ; its own priority when it is not serving
    fixed_priority = no          ; yes = channel created with _NTO_CHF_FIXED_PRIORITY
    msg.event      = 50          ; service time per message type
    msg.query      = 3000
    msg.query.calls = disk_srv.read   ; optional nested MsgSend() from the handler
"""
import configparser
from dataclasses import dataclass, field


@dataclass
class Client:
    name: str
    priority: int
    period: int
    deadline: int
    wcet: int
    calls: list = field(default_factory=list)       # [(server, msg)]
    offset: int = 0


@dataclass
class Server:
    name: str
    threads: int = 1
    priority: int = 10
    fixed: bool = False
    msgs: dict = field(default_factory=dict)         # msg -> service time
    nested: dict = field(default_factory=dict)       # msg -> [(server, msg)]


@dataclass
class System:
    clients: dict
    servers: dict

    def work(self, server, msg, _depth=0):
        """CPU time a server spends on one request, including nested calls"""
        if _depth > 16:
            raise ValueError(f"call cycle through {server}.{msg}")
        s = self.servers[server]
        return s.msgs[msg] + sum(self.work(ns, nm, _depth + 1) for ns, nm in s.nested.get(msg, []))

    def requests(self, server, msg, prio_of_caller):
        """yield (server, msg) for the request and every nested request below it"""
        yield server, msg
        for ns, nm in self.servers[server].nested.get(msg, []):
            yield from self.requests(ns, nm, prio_of_caller)

    def demand(self, client):
        """everything one job of the client costs the CPU: own work + all server work"""
        c = self.clients[client]
        return c.wcet + sum(self.work(s, m) for s, m in c.calls)

    def uses(self, client):
        """(server, msg, work) for every request a job of the client causes, nested included"""
        out = []
        for s, m in self.clients[client].calls:
            for rs, rm in self.requests(s, m, None):
                out.append((rs, rm, self.work(rs, rm)))
        return out


def _calls(text):
    out = []
    for tok in (text or "").replace(",", " ").split():
        srv, _, msg = tok.partition(".")
        out.append((srv, msg))
    return out


def load(path, fixed=(), inherit=()):
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    cp.read(path, encoding="utf-8")
    clients, servers = {}, {}
    for sec in cp.sections():
        kind, _, name = sec.partition(" ")
        s = cp[sec]
        if kind == "client":
            period = s.getint("period")
            clients[name] = Client(name, s.getint("priority"), period, s.getint("deadline", period),
                                   s.getint("wcet"), _calls(s.get("calls")), s.getint("offset", 0))
        elif kind == "server":
            srv = Server(name, s.getint("threads", 1), s.getint("priority", 10), s.getboolean("fixed_priority", False))
            for k, v in s.items():
                if k.startswith("msg.") and k.endswith(".calls"):
                    srv.nested[k[4:-6]] = _calls(v)
                elif k.startswith("msg."):
                    srv.msgs[k[4:]] = int(v)
            servers[name] = srv
    for n in fixed:
        servers[n].fixed = True
    for n in inherit:
        servers[n].fixed = False
    sysm = System(clients, servers)
    for c in clients.values():
        for srv, msg in c.calls:
            if srv not in servers or msg not in servers[srv].msgs:
                raise ValueError(f"{c.name} calls unknown {srv}.{msg}")
    for srv in servers.values():
        for msg in srv.msgs:
            sysm.work(srv.name, msg)
    return sysm
