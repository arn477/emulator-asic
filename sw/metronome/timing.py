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
                 lines=None):
        self.addr = addr
        self.line = line
        self.kind = kind
        self.slack = slack
        self.path = path
        self.budget = budget
        self.anchor = anchor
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


def analyze(words, period_at, line_of, targets=None, code_ptrs=(), bounds=None):
    """Returns (entries, assumptions, notes, warnings).

    period_at: addr -> `.period` in force; line_of: addr -> source line.
    targets: addr of a `jr`/`ret` -> list of addresses it may reach (`.targets`).
    code_ptrs: addresses of code labels whose value is materialised (lea/li/.word), the
    fallback destination set of an unannotated `jr` or `ret` through an untracked `lr`.
    warnings: [(addr, text)] problems that leave the timing unproven (indirect jumps without
    `.targets`, possible OUT/IN stalls, `.period` differing from the PERIOD register).
    bounds: addr of a br/djnz/jmp -> N (`.bound N`): its taken edge is followed at most N times
    between two anchors.
    """
    n = len(words)
    if n == 0:
        return [], [], [], []
    ins = [decode(w) for w in words]
    assumptions = []
    notes = []
    warnings = []
    targets = targets or {}
    bounds = bounds or {}
    ptrs = sorted({p & (NWORDS - 1) for p in code_ptrs})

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
        a, lr, sv, ctr = st
        i = get(a)
        base = succ0((a, lr, sv))
        if i is None:
            return []
        if i.at or i.kind in ("sync", "wait"):
            return [t + ((),) for t in base]
        N = bounds.get(a)
        if N is None or i.kind not in ("br", "djnz", "jmp"):
            return [t + (ctr,) for t in base]
        nxt = (a + 1) & (NWORDS - 1)
        tgt = i.f["addr"] if i.kind == "jmp" else (a + i.f["off"]) & (NWORDS - 1)
        res = []
        for t in base:
            if t[0] == tgt and (i.kind == "jmp" or tgt != nxt):
                c = dict(ctr).get(a, 0)
                if c >= N:
                    continue
                d = dict(ctr)
                d[a] = c + 1
                res.append(t + (tuple(sorted(d.items())),))
            else:
                res.append(t + (ctr,))
        return res

    def succ0(st):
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
            if lr == ANY:
                tg = targets.get(a)
                dest = tg if tg is not None else sorted(set(call_rets) | set(ptrs))
                return [(r, lr, sv) for r in dest]
            if lr is None:
                return []
            return [(lr, lr, sv)]
        if k == "mts" and i.f["sreg"] == 7:
            r = i.f["r"]
            nl = ANY
            for reg, v in sv:
                if reg == r:
                    nl = v
            return [(nxt, nl, sv)]
        if k == "jr":
            tg = targets.get(a)
            return [(t, lr, sv) for t in (tg if tg is not None else ptrs)]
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

    entry = (0, None, (), ())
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
            return [], [], ["timing analysis abandoned: more than %d (pc, lr) contexts" % STATE_LIMIT], [
                (0, "timing analysis abandoned: more than %d (pc, lr) contexts; nothing proven" % STATE_LIMIT)]

    # `wait.t` immediately followed by `br z` / `br !z`: on the Z = 1 (timeout) edge the wait has
    # consumed a tick, so that edge is anchored; the Z = 0 edge (condition true) is not.
    zsplit = {}
    for s in order:
        i = get(s[0])
        if i is None or i.kind != "wait" or i.at or not i.f["t"] or len(S[s]) != 1:
            continue
        m = S[s][0]
        j = get(m[0])
        if j is None or j.kind != "br" or j.f["cond"] not in (1, 17) or j.at:
            continue
        tgt = (m[0] + j.f["off"]) & (NWORDS - 1)
        nxt = (m[0] + 1) & (NWORDS - 1)
        if tgt == nxt or len(S[m]) != 2:
            continue
        taken = [t for t in S[m] if t[0] == tgt][0]
        fall = [t for t in S[m] if t[0] == nxt][0]
        zsplit[s] = (taken, fall) if j.f["cond"] == 1 else (fall, taken)

    # assumptions / notes
    for a, nb in sorted(bounds.items()):
        if any(s[0] == a for s in order):
            assumptions.append("0x%03X (line %s): loop assumed to take its branch at most %d time(s) between "
                               "two anchors (.bound)" % (a, line_of.get(a, "?"), nb))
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
            loc = "0x%03X (line %s)" % (a, line_of.get(a, "?"))
            if a in targets:
                notes.append("%s: indirect jump (jr) followed to its .targets (%d)" % (loc, len(targets[a])))
            else:
                warnings.append((a, "%s: indirect jump (jr) without .targets; assuming it may reach any "
                                 "address-taken code label (%d) -- unsound if the address is computed" % (loc, len(ptrs))))
        elif i.kind == "ret" and s[1] == ANY and a not in seen_addr:
            seen_addr.add(a)
            if a not in targets:
                warnings.append((a, "0x%03X (line %s): ret through an untracked lr (mts lr from a register not "
                                 "saved with mfs); assuming any call return address or address-taken label "
                                 "-- add .targets" % (a, line_of.get(a, "?"))))
        elif i.kind == "ret" and s[1] is None:
            seen_addr.add(a)
            notes.append("0x%03X (line %s): ret with no matching call not followed" % (a, line_of.get(a, "?")))

    # ---- forward data flow over the same states: register constants, whether the output shift
    # register is known to hold bits (oc = guaranteed lower bound of ocnt), whether the automatic
    # pull is on (ap) and the constant last written to PERIOD (per; "U" = never written).
    def transfer(s, f):
        regs, oc, ap, per, ld, trk = f
        i = get(s[0])
        if i is None:
            return f
        k = i.kind
        w = writes(i)
        if w is not None:
            regs = list(regs)
            old = regs[w]
            new = None
            if k == "ldi":
                new = i.f["imm"]
            elif k == "ldih":
                new = None if old is None else (old & 0xFF) | (i.f["imm"] << 8)
            elif k == "addi":
                new = None if old is None else (old + i.f["imm"]) & 0xFFFF
            elif k == "djnz":
                new = None if old is None else (old - 1) & 0xFFFF
            elif k == "alu":
                fn, rs = i.f["fn"], regs[i.f["rs"]]
                if fn == 0:
                    new = rs
                elif old is not None and rs is not None and fn <= 5:
                    new = (None, old + rs, old - rs, old & rs, old | rs, old ^ rs)[fn] & 0xFFFF
            regs[w] = new
            regs = tuple(regs)
        elif k == "pull":
            oc = 8
            ld = True
        elif k == "out" and i.f["w"] != 3:
            oc = max(oc - (1, 2, 4)[i.f["w"]], 0)
        elif k == "mts":
            v = regs[i.f["r"]]
            sr = i.f["sreg"]
            if sr == 0:
                per = v
            elif sr == 2:
                ap = v is not None and bool(v & 2)
                trk = v is not None and bool(v & 8)
            elif sr == 8:
                oc = 8
                ld = True
            elif sr == 12:
                oc = (v & 15) if v is not None else 0
                ld = ld or oc > 0
        return (regs, oc, ap, per, ld, trk)

    def refine(s, t, f):
        i = get(s[0])
        if i is not None and i.kind == "br" and (i.f["cond"] & 15) == 11:
            tgt = (s[0] + i.f["off"]) & (NWORDS - 1)
            nxt = (s[0] + 1) & (NWORDS - 1)
            if tgt != nxt:
                # on the "not out of data" edge the shifter holds bits (or is refilled this cycle)
                oe_false = tgt if i.f["cond"] & 16 else nxt
                if t[0] == oe_false:
                    return (f[0], max(f[1], 1), f[2], f[3], True, f[5])
        return f

    def join(a, b):
        return (tuple(x if x == y else None for x, y in zip(a[0], b[0])), min(a[1], b[1]),
                a[2] and b[2], a[3] if a[3] == b[3] else None, a[4] and b[4], a[5] and b[5])

    F = {entry: ((None,) * 8, 0, False, "U", False, False)}
    work = [entry]
    while work:
        s = work.pop()
        out = transfer(s, F[s])
        for t in S[s]:
            ef = refine(s, t, out)
            old = F.get(t)
            new = ef if old is None else join(old, ef)
            if new != old:
                F[t] = new
                work.append(t)

    apush = False
    for s in order:
        i = get(s[0])
        if i is not None and i.kind == "mts" and i.f["sreg"] == 2:
            v = F[s][0][i.f["r"]]
            if v is None or v & 4:
                apush = True
    bad_out, ap_out, ld_out, bad_per, note_per, F_trk = {}, set(), set(), {}, {}, {}
    for s in order:
        a = s[0]
        i = get(a)
        if i is None or period_at.get(a, 0) <= 0:
            continue
        regs, oc, ap, per, ld, trk = F[s]
        loc = "0x%03X (line %s)" % (a, line_of.get(a, "?"))
        if i.at and i.kind == "out" and i.f["w"] != 3:
            if oc < 1:
                if ap:
                    ap_out.add(a)
                elif ld:
                    ld_out.add(a)
                else:
                    bad_out[a] = loc
        if i.at and i.kind == "in" and i.f["w"] != 3 and apush and a not in seen_addr:
            seen_addr.add(a)
            assumptions.append("%s: @in assumed not to stall on a full RX FIFO (mode.APUSH may be set)" % loc)
        if (i.at or i.kind == "sync") and isinstance(per, int) and per != period_at[a]:
            F_trk[a] = F_trk.get(a, True) and trk
            if per > period_at[a]:
                note_per[a] = (loc, per)     # .period below PERIOD: the checker is pessimistic (TRACK: expected)
            else:
                bad_per[a] = (loc, per)
    for a, loc in sorted(bad_out.items()):
        warnings.append((a, "%s: @out may stall: the output shift register can be empty here (no pull, "
                         "mts osr or automatic pull on every path, and no preceding `br !oe`); a stall "
                         "issues it late" % loc))
    for a in sorted(ld_out - set(bad_out)):
        if a not in ap_out:
            assumptions.append("0x%03X (line %s): @out assumed not to stall: the output shift register was loaded "
                               "(pull / mts osr / br !oe) on every path, but the bit count is not tracked here"
                               % (a, line_of.get(a, "?")))
    for a, (loc, per) in sorted(note_per.items()):
        if a not in bad_per:
            notes.append("%s: .period %d is below PERIOD = %d%s; the checker uses the shorter budget"
                         % (loc, period_at[a], per, " (TRACK on every path: expected)" if F_trk.get(a) else ""))
    for a in sorted(ap_out - set(bad_out)):
        assumptions.append("0x%03X (line %s): @out assumed not to stall: relies on the automatic pull "
                           "finding data in the TX FIFO" % (a, line_of.get(a, "?")))
    for a, (loc, per) in sorted(bad_per.items()):
        warnings.append((a, "%s: .period is %d but the program has written PERIOD = %d on every path here; "
                         "the checker's budgets are for .period" % (loc, period_at[a], per)))

    # plain graph
    plain = [s for s in order if C[s] == "plain"]
    PS = {s: [m for m in S[s] if C[m] == "plain"] for s in plain}
    sccs = _tarjan(plain, PS)
    cyc = set()
    R = {}  # node -> {T: [cost|None, ub, next_finite, next_ub]}

    WAIT_KEY = 0x10000           # pseudo target: a timed wait reached from this anchor

    def expand(ent, slist, base):
        for m in slist:
            cm = C[m]
            if cm == "leaf":
                _combine(ent, m[0], base, False, m)
            elif cm == "plain":
                for T, e in R[m].items():
                    _combine(ent, T, None if e[0] is None else base + e[0], e[1], m)
            elif m in zsplit:
                _combine(ent, WAIT_KEY + m[0], base, False, m)   # a wait.t reached from here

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

    # A timed wait consumes the tick that follows its anchor.  Entered before that tick it ends exactly on it;
    # entered after it (a pending tick) it ends at once and the `@` behind it has the budget of the next tick
    # only: P - lateness, lateness = how far past the anchor's deadline the wait is entered.
    wait_late = {}      # wait address -> max lateness over the anchors reaching it
    wait_ub = {}        # wait address -> path when some anchor reaches it through an unbounded loop

    def run_anchor(s, B, ent):
        for T, e in ent.items():
            if T >= WAIT_KEY:
                w = T - WAIT_KEY
                if e[0] is None:
                    wait_ub.setdefault(w, chain(s, T, e, 3)[:-1])
                else:
                    wait_late[w] = max(wait_late.get(w, 0), -(B - 1 - e[0]))
                    wait_late[w] = max(wait_late[w], 0)
                if e[1] and w not in wait_ub:
                    wait_ub[w] = chain(s, T, e, 3)[:-1]
                continue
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

    waits = []
    for s in order:
        c = C[s]
        i = get(s[0])
        if i is None or c == "plain":
            continue
        if i.kind == "wait":
            if s in zsplit:
                waits.append(s)
            continue
        B = budget_of(s)
        if B is None:
            continue
        x = 1 if i.kind in ("ld", "st") else 0
        ent = {}
        expand(ent, S[s], x)
        run_anchor(s, B, ent)
    # Waits feed each other (also around a loop: every pass of a loop that takes more than a period adds to the lateness).
    # Iterate to a fixed point.  Lateness only grows and a wait whose lateness reaches the period has lost its phase (the
    # single pending bit saturates, ticks are skipped): what follows it is unanchored, so lateness is capped by P and the
    # iteration terminates.
    lost = set()
    while True:
        before = (dict(wait_late), dict(wait_ub), set(lost))
        for s in waits:
            w = s[0]
            P = period_at.get(w, 0)
            if P <= 0 or w in lost:
                continue
            if wait_late.get(w, 0) >= P:
                lost.add(w)
                continue
            ent = {}
            expand(ent, [zsplit[s][0]], 1)    # the `br z` costs one cycle
            if w in wait_ub:
                for T, e in ent.items():
                    if T < WAIT_KEY:
                        r = rec(T)
                        if not r["ub"]:
                            r["ub"], r["ub_path"] = True, wait_ub[w] + [T]
                continue
            run_anchor(s, P - wait_late.get(w, 0), ent)
        if (wait_late, wait_ub, lost) == before:
            break

    starts = [entry]
    for s in order:
        i = get(s[0])
        if i is not None and i.kind == "wait":
            starts.extend([zsplit[s][1]] if s in zsplit else S[s])
    un_waits = set(lost)
    for m in starts:
        cm = C[m]
        if cm == "leaf":
            r = rec(m[0])
            if not r["un"]:
                r["un"], r["un_path"] = True, [m[0]]
        elif cm == "plain":
            for T, e in R[m].items():
                if T >= WAIT_KEY:
                    un_waits.add(T - WAIT_KEY)
                    continue
                r = rec(T)
                if not r["un"]:
                    r["un"] = True
                    r["un_path"] = chain(m, T, e, 2 if e[0] is not None else 3)
        elif m in zsplit:
            un_waits.add(m[0])
    # a wait.t that can be entered with no anchor behind it consumes a tick of unknown phase: what follows its
    # timeout edge (up to the next wait) is unanchored too
    wsl = {s[0]: s for s in waits}
    todo = sorted(un_waits)
    done = set()
    while todo:
        w = todo.pop()
        if w in done or w not in wsl:
            continue
        done.add(w)
        ent = {}
        expand(ent, [zsplit[wsl[w]][0]], 1)
        for T, e in ent.items():
            if T >= WAIT_KEY:
                todo.append(T - WAIT_KEY)
                continue
            r = rec(T)
            if not r["un"]:
                r["un"], r["un_path"] = True, [w, T]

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
            line_of))
    return entries, assumptions, notes, warnings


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
