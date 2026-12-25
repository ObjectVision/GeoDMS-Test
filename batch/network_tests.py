#!/usr/bin/env python3
"""The last step of t408: compare the sets of settings of one OD pair of the network model and write the measurement.

batch/full.py runs t408 as eight sets of settings, A to H, each a call of batch/UpdateAll.cmd all -variant all of the copy
Projects/NetworkModel_RegressieTest_v2 followed by a GeoDmsRun that writes t408_<set>_options.csv in the results folder
(RegressionTest.dms, t406_NetworkModel/t408_ODPair/Write). That file has a line per option of the OD pair in each of the
13 outputs (six components and seven merges), with its travel time in minutes and its price in euro, a line with the output
folder of each output, and per component the rows of the three layers of its gpkg.

This script reads the eight files and writes t408_9_ODPair_Results.result.json beside them. The values of set A are
measured against the references (references.json:t408); each other set changes one setting against A and is measured by
the number of outputs that break what that setting may change, which must be 0:

  B  merge criteria Price,Time instead of Price,Time,Car,Bike: each merge option of B is also one of A.
  C  merge criteria Time: the fastest option of each merge is that of A, or at most 1 % faster.
  D  MinimiseCriteria Time: the fastest option of A per public transport component is at most 1 % slower than that of D
     and not dearer.
  E  ChainParetoTimeEpsilon and CarFrontEpsilon 0: per public transport component and Car at least as many options as A,
     with the fastest and the cheapest option within 1 % of A.
  F  CarTD_Search scalar: one car route, and A has a car route at most 1 % slower.
  G  a smaller MaxStopBlockSize, with an OutputLabel of its own: the options of the public transport components are those
     of A.
  H  ParetoLegs_R off: per public transport component the same shortest travel time as A, at a price that is not lower.

An output without options in set A, such as walking (WW) for a pair further apart than the walking range, counts 0 options
and has no further values; set A must have options for the car and for every public transport component.

Sets E, G and H are in the heavy tier (full.py, _HEAVY_TESTS), so a standard round runs A, B, C, D and F only. A heavy set
is compared when its file was written in this round, that is not before the file of A; otherwise its values are left out
of the measurement, and the references of those values are not judged.

Usage: python network_tests.py t408 <results folder>
"""
import json
import os
import sys

OUTPUTS = ["WW", "CC", "Car", "W_PT_W", "Crm_PT_W", "Crm_PT_ovfC",
           "Merge_WW__W_PT_W", "Merge_WW__CC__W_PT_W__Crm_PT_W", "Merge_Auto", "Merge_WW__W_PT_W__Car",
           "Merge_WW__CC__W_PT_W__Crm_PT_W__Car", "Merge_WW__CC__W_PT_W__Crm_PT_ovfC", "Merge_WW__CC__W_PT_W__Crm_PT_ovfC__Car"]
COMPONENTS = OUTPUTS[:6]
PT = ["W_PT_W", "Crm_PT_W", "Crm_PT_ovfC"]
MERGES = OUTPUTS[6:]
SETS = "ABCDEFGH"
HEAVY_SETS = "EGH"   # only in a round with -heavy (full.py, _HEAVY_TESTS: t408_5, t408_7, t408_8)
LAYERS = ("od_options", "od_parts", "od_links")
EPS = 1e-6     # equal travel times and prices: both come from the same float64 in the files
REL = 0.01     # the 1 % of the epsilon of the fronts


def read_set(path):
    """Options per output [(minutes, euro or None)], the folder per output, and the rows per (component, layer)."""
    options = {o: [] for o in OUTPUTS}
    dirs, layers = {}, {}
    with open(path, encoding="utf-8") as f:
        next(f)  # header
        for line in f:
            parts = line.rstrip("\r\n").split(";")
            if len(parts) < 4:
                continue
            _set, out, kind, v1 = parts[:4]
            v2 = parts[4] if len(parts) > 4 else ""
            if kind == "option":
                options.setdefault(out, []).append((float(v1), float(v2) if v2 != "" else None))
            elif kind == "dir":
                dirs[out] = v1
            elif kind in LAYERS:
                layers[(out, kind)] = int(v1)
    return options, dirs, layers


def fastest(opts):
    return min(t for t, _ in opts) if opts else None


def price_at_fastest(opts):
    if not opts:
        return None
    t0 = fastest(opts)
    prices = [p for t, p in opts if t <= t0 + EPS and p is not None]
    return min(prices) if prices else None


def cheapest(opts):
    prices = [p for _, p in opts if p is not None]
    return min(prices) if prices else None


def dominated(opts):
    """Options that another option of the same output dominates exactly on price and travel time."""
    n = 0
    for i, (t, p) in enumerate(opts):
        for j, (t2, p2) in enumerate(opts):
            if i != j and t2 <= t + EPS and p2 <= p + EPS and (t2 < t - EPS or p2 < p - EPS):
                n += 1
                break
    return n


def metric(name, unit, value):
    return {"name": name, "unit": unit, "value": value}


def t408(results_folder):
    data = {}
    path = {s: os.path.join(results_folder, f"t408_{s}_options.csv") for s in SETS}
    missing = [s for s in SETS if s not in HEAVY_SETS and not os.path.exists(path[s])]
    if missing:
        print(f"t408: no options file for the sets {', '.join(missing)} in {results_folder}", file=sys.stderr)
        return 1
    # A heavy set counts only when its file is not older than that of A, which every round writes first.
    a_time = os.path.getmtime(path["A"])
    ran = [s for s in SETS if s not in HEAVY_SETS or (os.path.exists(path[s]) and os.path.getmtime(path[s]) >= a_time)]
    left_out = [s for s in SETS if s not in ran]
    if left_out:
        print(f"t408: the heavy sets {', '.join(left_out)} did not run in this round; their values are left out")
    for s in ran:
        data[s] = read_set(path[s])
    # Set A must have options for the car and every public transport component, or the comparisons below test nothing.
    empty = [o for o in ["Car"] + PT if not data["A"][0].get(o)]
    if empty:
        print(f"t408: set A has no options for {', '.join(empty)}", file=sys.stderr)
        return 1

    A, _, A_layers = data["A"]
    m = []
    # Set A against the references.
    for o in OUTPUTS:
        opts = A[o]
        m.append(metric(f"A {o} options", "options", len(opts)))
        if not opts:
            continue
        m.append(metric(f"A {o} fastest", "min", fastest(opts)))
        m.append(metric(f"A {o} slowest", "min", max(t for t, _ in opts)))
        if cheapest(opts) is not None:
            m.append(metric(f"A {o} cheapest", "euro", cheapest(opts)))
            m.append(metric(f"A {o} dearest", "euro", max(p for _, p in opts if p is not None)))
    for c in COMPONENTS:
        for layer in LAYERS:
            m.append(metric(f"A {c} gpkg {layer} rows", "rows", A_layers.get((c, layer), 0)))
    m.append(metric("A dominated options in the public transport components", "options", sum(dominated(A[c]) for c in PT)))

    # Per set the options over all outputs, a fingerprint of the set.
    for s in ran:
        m.append(metric(f"{s} options over all outputs", "options", sum(len(data[s][0][o]) for o in OUTPUTS)))

    B, C, D, F = (data[s][0] for s in "BCDF")
    E, G, H = (data[s][0] if s in data else None for s in "EGH")
    a_set = {o: {(round(t, 6), round(p, 6) if p is not None else None) for t, p in A[o]} for o in OUTPUTS}

    bad_B = sum(1 for o in MERGES if any((round(t, 6), round(p, 6) if p is not None else None) not in a_set[o] for t, p in B[o]))
    m.append(metric("B merges with an option that is not one of A", "outputs", bad_B))

    def c_ok(o):
        if not A[o] or not C[o]:
            return not A[o] and not C[o]
        return fastest(A[o]) * (1 - REL) - EPS <= fastest(C[o]) <= fastest(A[o]) + EPS
    bad_C = sum(1 for o in MERGES if not c_ok(o))
    m.append(metric("C merges whose fastest option is not that of A or at most 1 % faster", "outputs", bad_C))

    bad_D = sum(1 for c in PT if not D[c] or fastest(A[c]) > fastest(D[c]) * (1 + REL) + EPS
                or (price_at_fastest(A[c]) or 0) > (price_at_fastest(D[c]) or 0) + EPS)
    m.append(metric("D public transport components whose fastest option of A is more than 1 % slower than that of D or dearer", "outputs", bad_D))

    def e_ok(c):
        if len(E[c]) < len(A[c]) or not E[c]:
            return False
        if not (fastest(A[c]) * (1 - REL) - EPS <= fastest(E[c]) <= fastest(A[c]) + EPS):
            return False
        ca, ce = cheapest(A[c]), cheapest(E[c])
        if ca is not None and not (ca * (1 - REL) - EPS <= ce <= ca + EPS):
            return False
        return True
    if E is not None:
        bad_E = sum(1 for c in PT + ["Car"] if not e_ok(c))
        m.append(metric("E components with fewer options than A or a fastest or cheapest option more than 1 % from A", "outputs", bad_E))

    m.append(metric("F car routes", "routes", len(F["Car"])))
    bad_F = 1 if not F["Car"] or fastest(A["Car"]) > fastest(F["Car"]) * (1 + REL) + EPS else 0
    m.append(metric("F car route more than 1 % faster than every car route of A", "outputs", bad_F))

    if G is not None:
        g_set = {o: {(round(t, 6), round(p, 6) if p is not None else None) for t, p in G[o]} for o in PT}
        bad_G = sum(1 for c in PT if g_set[c] != a_set[c] or len(G[c]) != len(A[c]))
        m.append(metric("G public transport components whose options differ from A", "outputs", bad_G))

    if H is not None:
        bad_H = sum(1 for c in PT if not H[c] or abs(fastest(H[c]) - fastest(A[c])) > EPS
                    or (price_at_fastest(H[c]) or 0) < (price_at_fastest(A[c]) or 0) - EPS)
        m.append(metric("H public transport components with another shortest travel time than A or a lower price at it", "outputs", bad_H))

    doc = {
        "schema": 2, "test": "t408", "kind": "reference_comparison",
        "title": "Network model: one OD pair with eight sets of settings",
        "compared": "the options of the OD pair per component and merge in set A, the rows of the gpkg of each component, "
                    "and per other set the outputs that break what its setting may change against A",
        "reference": {"source": "reference-file", "compare": "scalar", "path": "references.json:t408"},
        "metrics": m,
    }
    out = os.path.join(results_folder, "t408_9_ODPair_Results.result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    print(f"t408: {len(m)} metrics written to {out}")
    return 0


def main(argv):
    if len(argv) == 3 and argv[1] == "t408":
        return t408(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
