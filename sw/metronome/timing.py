"""Static timing checker for `@` deadlines (docs/ASM.md, "Timing checker").

Model
-----
An *anchor* issues in cycle n with budget B (a `sync` = its phase, any `@` instruction = the
current `.period`).  The next `@` instruction must be in EXEC by cycle n+B, i.e. at most
B-1 cycles of other instructions may lie between them:

    slack = B - 1 - extra - sum(cost of instructions in between)

`extra` is 1 when the anchor is a 2-cycle LD/ST (its MEM2 cycle).  Costs: 1 each, LD/ST 2,
DLY n max(n,1).  `dly.t n` behaves like n consecutive `@nop`, so it is an `@` instruction (a
target) and an anchor.  `wait`/`wait.t` end anchoring (the next `@` is "unanchored" unless a
`sync`/`@` instruction intervenes).  FIFO stalls are assumed not to happen.

Algorithm
---------
The reachable (address, call-stack) states form a graph (calls are inlined with return
matching; a call whose return address is already on the stack is recursion and is turned
into a back edge).  Segments between anchors never cross an `@` instruction, so the
"plain" part of the graph is cut at every anchor.  Strongly connected components of that
plain graph are anchor-free loops: any `@` reachable through one is "unbounded".  The rest
is a DAG, solved bottom-up for the longest path to every `@` target.  Total work is
O(states x targets) -- no path enumeration.
"""

from .isa import decode, NWORDS

STATE_LIMIT = 200000


class TimingEntry:
    """Result for one `@` instruction.  kind: ok | violation | unbounded | unanchored."""

    def __init__(self, addr, line, kind, slack, path, budget=None, anchor=None,
                 suppressed=False, lines=None):
        self.addr = addr
        self.line = line
        self.kind = kind
        self.slack = slack
        self.path = path
        self.budget = budget
        self.anchor = anchor
        self.suppressed = suppressed
        self.lines = lines or {}

    def path_text(self):
        return " -> ".join("0x%03X%s" % (a, "(l%d)" % self.lines[a] if self.lines.get(a) else "")
                           for a in self.path)

    def __repr__(self):
        return "TimingEntry(addr=0x%03X, line=%s, kind=%s, slack=%s)" % (
            self.addr, self.line, self.kind, self.slack)


def _cost(i):
    if i.kind in ("ld", "st"):
        return 2
    if i.kind == "dly" and not i.f["t"]:
        return max(i.f["n"], 1)
    return 1


def _tarjan(nodes, succs):
    """Iterative Tarjan.  Returns SCCs in reverse topological order (sinks first)."""
    index = {}
    low = {}
    onstack = set()
    stack = []
    out = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        onstack.add(root)
        work = [(root, iter(succs[root]))]
        while work:
            v, it = work[-1]
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    onstack.add(w)
                    work.append((w, iter(succs[w])))
                    break
                elif w in onstack:
                    if index[w] < low[v]:
                        low[v] = index[w]
            else:
                work.pop()
                if work:
                    u = work[-1][0]
                    if low[v] < low[u]:
                        low[u] = low[v]
                if low[v] == index[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        onstack.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    out.append(comp)
    return out


def analyze(words, period_at, slack_ok, line_of):
    """Returns (entries, assumptions, notes).

    period_at: addr -> `.period` in force; slack_ok: set of addrs; line_of: addr -> source line.
    """
    n = len(words)
    if n == 0:
        return [], [], []
    ins = [decode(w) for w in words]
    assumptions = []
    notes = []

    def get(a):
        return ins[a] if a < n else None

    ANY = -1
    call_rets = sorted({(a + 1) & (NWORDS - 1) for a in range(n) if ins[a].kind == "call"})

    def writes(i):
        """Register written by instruction i, or None."""
        k = i.kind
        if k in ("ldi", "ldih", "addi", "ld", "djnz"):
            return i.f["rd"]
        if k == "alu":
            return i.f["rd"] if i.f["fn"] not in (6, 7) and i.f["fn"] <= 13 else None
        if k == "mfs":
            return i.f["r"]
        if k == "pop":
            return i.f["arg"] & 7
        return None

    # State = (addr, lr, saved).  lr is the single link register as last set by a call
    # (None = never set, ANY = unknown, e.g. from an untracked `mts lr`); saved is a tuple of
    # (reg, lr value) for registers holding a copy made by `mfs rN, lr`.
    def succ(st):
        a, lr, sv = st
        i = get(a)
        if i is None:
            return []
        k = i.kind
        nxt = (a + 1) & (NWORDS - 1)
        w = writes(i)
        nsv = sv
        if w is not None:
            nsv = tuple(x for x in sv if x[0] != w)
        if k == "mfs" and i.f["sreg"] == 7:
            nsv = tuple(sorted(nsv + ((i.f["r"], lr),)))
        if k == "br" or k == "djnz":
            tgt = (a + i.f["off"]) & (NWORDS - 1)
            cond = i.f["cond"] if k == "br" else -1
            if cond == 0:
                return [(tgt, lr, nsv)]
            if cond == 16 or tgt == nxt:
                return [(nxt, lr, nsv)]
            return [(tgt, lr, nsv), (nxt, lr, nsv)]
        if k == "jmp":
            return [(i.f["addr"], lr, sv)]
        if k == "call":
            return [(i.f["addr"], nxt, sv)]
        if k == "ret":
            if lr is None:
                return []
            if lr == ANY:
                return [(r, lr, sv) for r in call_rets]
            return [(lr, lr, sv)]
        if k == "mts" and i.f["sreg"] == 7:
            r = i.f["r"]
            nl = ANY
            for reg, v in sv:
                if reg == r:
                    nl = v
            return [(nxt, nl, sv)]
        if k == "jr":
            return []
        if k == "ctl" and i.f["arg"] & 0x80:
            return []
        return [(nxt, lr, nsv)]

    def classify(st):
        i = get(st[0])
        if i is None:
            return "stop"
        if i.at:
            return "leaf"
        if i.kind in ("sync", "wait"):
            return "stop"
        return "plain"

    entry = (0, None, ())
    S = {}
    C = {}
    order = [entry]
    seen = {entry}
    idx = 0
    while idx < len(order):
        s = order[idx]
        idx += 1
        S[s] = succ(s)
        C[s] = classify(s)
        for t in S[s]:
            if t not in seen:
                seen.add(t)
                order.append(t)
        if len(order) > STATE_LIMIT:
            return [], [], ["timing analysis abandoned: more than %d (pc, lr) contexts" % STATE_LIMIT]

    # assumptions / notes
    seen_addr = set()
    for s in order:
        a = s[0]
        i = get(a)
        if i is None or a in seen_addr:
            continue
        if i.kind in ("pull", "pop", "push", "psh"):
            seen_addr.add(a)
            assumptions.append("0x%03X (line %s): %s assumed not to stall on its FIFO"
                               % (a, line_of.get(a, "?"), i.kind))
        elif i.kind == "jr":
            seen_addr.add(a)
            notes.append("0x%03X (line %s): indirect jump (jr) not followed" % (a, line_of.get(a, "?")))
        elif i.kind == "ret" and s[1] is None:
            seen_addr.add(a)
            notes.append("0x%03X (line %s): ret with no matching call not followed" % (a, line_of.get(a, "?")))

    # plain graph
    plain = [s for s in order if C[s] == "plain"]
    PS = {s: [m for m in S[s] if C[m] == "plain"] for s in plain}
    sccs = _tarjan(plain, PS)
    cyc = set()
    R = {}  # node -> {T: [cost|None, ub, next_finite, next_ub]}

    def expand(ent, slist, base):
        for m in slist:
            cm = C[m]
            if cm == "leaf":
                _combine(ent, m[0], base, False, m)
            elif cm == "plain":
                for T, e in R[m].items():
                    _combine(ent, T, None if e[0] is None else base + e[0], e[1], m)

    for comp in sccs:
        v0 = comp[0]
        if len(comp) > 1 or v0 in PS[v0]:
            cset = set(comp)
            cyc.update(comp)
            tmp = {}
            for v in comp:
                expand(tmp, [m for m in S[v] if m not in cset], 0)
            for v in comp:
                R[v] = {T: [None, True, None, e[3] if e[3] is not None else e[2]]
                        for T, e in tmp.items()}
        else:
            ent = {}
            expand(ent, S[v0], _cost(ins[v0[0]]))
            R[v0] = ent

    def chain(start, T, e, which):
        p = [start[0]]
        if start in cyc:
            return p + [T]
        cur = e[which]
        if cur is None and which == 3:
            cur = e[2]
        while cur is not None:
            p.append(cur[0])
            if C[cur] != "plain" or cur in cyc:
                break
            ent = R[cur][T]
            nxt = ent[which]
            if nxt is None and which == 3:
                nxt = ent[2]
            cur = nxt
        if p[-1] != T:
            p.append(T)
        return p

    # anchors
    def budget_of(st):
        i = get(st[0])
        P = period_at.get(st[0], 0)
        if i.kind == "sync":
            arg = i.f["arg"]
            if arg & 0x80:
                if P <= 0:
                    return None
                ph = (P * ((arg & 3) + 1)) >> 2
            else:
                ph = arg & 0x7F
            return max(ph, 1)
        if i.kind == "wait":
            return None
        return P if P > 0 else None

    agg = {}

    def rec(T):
        r = agg.get(T)
        if r is None:
            r = agg[T] = dict(slack=None, path=None, budget=None, anchor=None,
                              ub=False, ub_path=None, un=False, un_path=None)
        return r

    for s in order:
        c = C[s]
        i = get(s[0])
        if i is None or c == "plain" or i.kind == "wait":
            continue
        B = budget_of(s)
        if B is None:
            continue
        x = 1 if i.kind in ("ld", "st") else 0
        ent = {}
        expand(ent, S[s], x)
        for T, e in ent.items():
            r = rec(T)
            if e[0] is not None:
                sl = B - 1 - e[0]
                if r["slack"] is None or sl < r["slack"]:
                    r["slack"] = sl
                    r["path"] = chain(s, T, e, 2)
                    r["budget"] = B
                    r["anchor"] = s[0]
            if e[1] and not r["ub"]:
                r["ub"] = True
                r["ub_path"] = chain(s, T, e, 3)

    starts = [entry]
    for s in order:
        i = get(s[0])
        if i is not None and i.kind == "wait":
            starts.extend(S[s])
    for m in starts:
        cm = C[m]
        if cm == "leaf":
            r = rec(m[0])
            if not r["un"]:
                r["un"], r["un_path"] = True, [m[0]]
        elif cm == "plain":
            for T, e in R[m].items():
                r = rec(T)
                if not r["un"]:
                    r["un"] = True
                    r["un_path"] = chain(m, T, e, 2 if e[0] is not None else 3)

    entries = []
    for T in sorted(agg):
        if period_at.get(T, 0) <= 0:
            continue  # checking is off here
        r = agg[T]
        if r["slack"] is not None and r["slack"] < 0:
            kind = "violation"
        elif r["ub"]:
            kind = "unbounded"
        elif r["un"]:
            kind = "unanchored"
        else:
            kind = "ok"
        path = r["path"]
        if kind == "unbounded":
            path = r["ub_path"]
        elif kind == "unanchored":
            path = r["un_path"]
        if path is None:
            path = [T]
        entries.append(TimingEntry(
            T, line_of.get(T), kind, r["slack"], path, r["budget"], r["anchor"],
            T in slack_ok, line_of))
    return entries, assumptions, notes


def _combine(ent, T, cost, ub, m):
    e = ent.get(T)
    if e is None:
        ent[T] = [cost, ub, m if cost is not None else None, m if ub or cost is None else None]
        return
    if cost is not None and (e[0] is None or cost > e[0]):
        e[0] = cost
        e[2] = m
    if ub or cost is None:
        if not e[1] or e[3] is None:
            e[3] = m
        e[1] = True
