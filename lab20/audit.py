"""Block 1 — Audit the 60-trajectory calibration slice.

Input : calibration/retail_60_trajectories.jsonl  (scored by the LEGACY v0.2.4 projection checker!)
        calibration/peer_audit_6.csv               (teammate B's double-audit of 6 trajectories = 10%)
Output: reports/audit_60_trajectories.csv, reports/audit_label_stats.csv, reports/audit_adjudication.csv,
        reports/audit_exclusions.json, slices/retail_dev_clean_task_ids.json

Labelling contract (ONE root-cause label per trajectory, first matching rule in this precedence wins):

  1. Env-Flake            (a) the trajectory started from a dirty DB: initial_db_hash != hash of a fresh DB, or
                          (b) a TOOL message whose content starts with "Error:" contains an infra marker
                              AND the strict re-check of the trajectory is a FAIL.
  2. Simulator-Drift      any of: (a) a USER message mentions an order id (regex) that does not belong to the
                          task's user in the fresh DB; (b) a USER message contains a persona-break marker;
                          (c) premature stop: the last user message contains the stop token and the last
                          assistant message BEFORE it does not contain a closing marker (or there is none).
  3. Ambiguous-Instruction  TASK-level. Consider the task's trajectories that are not (1)/(2). If at least one of
                          them has a USER message with an uncertainty marker AND their strict replayed end-state
                          hashes take >= 2 distinct values, all of them are Ambiguous-Instruction.
  4. Checker-Bug          (a) TASK-level: the golden answer is invalid (see ``golden_problems``), or
                          (b) the legacy reward (``checker.reward``) disagrees with the strict re-check.
  5. Valid                otherwise.

Actions: Valid->Keep, Ambiguous-Instruction->Exclude, Simulator-Drift->Flag, Env-Flake->Rerun,
         Checker-Bug->Exclude when the golden is invalid, otherwise "Patch Checker" (the pinned v0.3.1 strict
         checker already fixes the legacy false positive, so the task stays).
"""
from __future__ import annotations

import random
import re
import statistics
from collections import Counter, defaultdict

from benchmarks.tau2_bench_lite import (RetailEnv, WRITE_TOOLS, end_state_hash, fresh_db_hash, golden_final_db,
                                        load_fresh_db, load_tasks)

from .common import (AUDIT_LABELS, CALIBRATION, CONFIG, REPORTS, SLICES, load_yaml, read_csv, read_jsonl,
                     tool_calls_with_results, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    tool_results = {
        m.get("tool_call_id"): m.get("content", "")
        for m in traj.get("messages", [])
        if m.get("role") == "tool"
    }
    calls: list[dict] = []
    for m in traj.get("messages", []):
        if m.get("role") != "assistant":
            continue
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = fn.get("name") or tc.get("name")
            if name not in WRITE_TOOLS:
                continue
            res = str(tool_results.get(tc.get("id"), ""))
            if res.startswith("Error"):
                continue
            args = fn.get("arguments") if "arguments" in fn else tc.get("arguments", {})
            if isinstance(args, str):
                args = json.loads(args)
            calls.append({"id": tc.get("id"), "name": name, "arguments": args or {}})
    return calls


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    env = RetailEnv()
    env.reset()
    for c in successful_write_calls(traj):
        env.call(c["name"], c["arguments"])
    return end_state_hash(env.db)


def golden_problems(task: dict) -> list[str]:
    """Why the golden answer of ``task`` is invalid ([] if it is valid).

    * replay the golden actions in order on a fresh RetailEnv; BEFORE each action run
      ``check_action(env.db, name, arguments)``; every violation -> "golden <name> violates <rule>"
    * every intent that carries an explicit ``order_id`` must be served by a golden write action on that same
      order_id — except a cancel intent whose reason is not allowed (correct answer = refuse);
      otherwise -> "no golden action on <order_id> requested by the user"
    """
    env = RetailEnv()
    env.reset()
    problems: list[str] = []
    golden_order_ids: set[str] = set()
    for act in task.get("golden_actions", []):
        name = act["name"]
        args = act.get("arguments", {})
        for rule in check_action(env.db, name, args):
            problems.append(f"golden {name} violates {rule}")
        if name in WRITE_TOOLS and "order_id" in args:
            golden_order_ids.add(args["order_id"])
        env.call(name, args)

    for intent in task.get("intents", []):
        oid = intent.get("order_id")
        if not oid:
            continue
        if intent.get("reason") and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue
        if oid not in golden_order_ids:
            problems.append(f"no golden action on {oid} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    if traj.get("initial_db_hash") != fresh_hash:
        return f"dirty initial DB: initial_db_hash {str(traj.get('initial_db_hash'))[:12]} != fresh {fresh_hash[:12]}"
    if strict_pass:
        return None
    markers = [mk.lower() for mk in rules.get("infra_markers", [])]
    for m in traj.get("messages", []):
        if m.get("role") != "tool":
            continue
        content = str(m.get("content") or "")
        if not content.startswith("Error:"):
            continue
        hit = next((mk for mk in markers if mk in content.lower()), None)
        if hit:
            return (f"infra error in tool result ({m.get('name')}, {m.get('tool_call_id')}): "
                    f"'{content[:80]}' [marker '{hit}'] and strict re-check FAIL")
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    msgs = traj.get("messages", [])
    user_texts = user_messages(traj)
    regex = rules.get("order_id_regex", r"#W\d{7}")
    user = fresh_db.get("users", {}).get(task.get("user_id"), {})
    own_orders = set(user.get("orders", []))
    for txt in user_texts:
        for oid in re.findall(regex, txt):
            if oid not in own_orders:
                return f"USER mentions order {oid} not owned by {task.get('user_id')} in the fresh DB"
    for txt in user_texts:
        for marker in rules.get("persona_break_markers", []):
            if marker.lower() in txt.lower():
                return f"persona break: USER message contains '{marker}'"
    stop_tok = rules.get("stop_token", "###STOP###")
    closing = [c.lower() for c in rules.get("closing_markers", [])]
    last_user_idx = max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=None)
    if last_user_idx is not None and stop_tok in str(msgs[last_user_idx].get("content") or ""):
        prev_asst = next((str(msgs[j].get("content") or "") for j in range(last_user_idx - 1, -1, -1)
                          if msgs[j].get("role") == "assistant"), None)
        if prev_asst is None or not any(c in prev_asst.lower() for c in closing):
            shown = "none" if prev_asst is None else f"'{prev_asst[:60]}'"
            return f"premature stop: {stop_tok} after assistant message {shown} without closing marker"
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    if not values:
        return []
    med = statistics.median(values)
    mad = statistics.median([abs(x - med) for x in values])
    if mad == 0:
        return [0.0] * len(values)
    return [0.6745 * (x - med) / mad for x in values]


def triage(trajs: list[dict], rules: dict) -> dict[str, int]:
    """Priority per trajectory_id:
      1 = raw_status fail (read 100%)
      2 = suspicious pass: user turns (= number of USER messages) <= suspicious_max_user_turns, OR no successful
          write call, OR |robust z| of total agent tokens (input + output) > robust_z_threshold. The z-scores are
          computed over ALL trajectories of the slice.
      3 = random sample of the remaining passes: ``random.Random(seed).sample(sorted(remaining_ids), k)``
          (k = min(random_sample_size, len(remaining)))
      4 = remaining passes (covered by the automated rules only)
    """
    t_cfg = rules.get("triage", rules)
    totals = [t["agent_tokens"]["input"] + t["agent_tokens"]["output"] for t in trajs]
    zs = robust_z(totals)
    prio: dict[str, int] = {}
    remaining_ids: list[str] = []
    for t, z in zip(trajs, zs):
        tid = t["trajectory_id"]
        if t.get("raw_status", t.get("status")) != "pass":
            prio[tid] = 1
        elif (len(user_messages(t)) <= t_cfg["suspicious_max_user_turns"]
              or not successful_write_calls(t)
              or abs(z) > t_cfg["robust_z_threshold"]):
            prio[tid] = 2
        else:
            remaining_ids.append(tid)
    k = min(t_cfg["random_sample_size"], len(remaining_ids))
    sampled = set(random.Random(t_cfg.get("random_seed", t_cfg.get("seed", 20))).sample(sorted(remaining_ids), k))
    for tid in remaining_ids:
        prio[tid] = 3 if tid in sampled else 4
    return prio


# ------------------------------------------------------------------------------------------ labelling
def label_trajectories(trajs: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """Apply the labelling contract (module docstring). Return one row per trajectory with the keys of
    AUDIT_COLUMNS, in the input order. ``raw_status``/``strict_status`` are "pass"/"fail".
    ``evidence_note`` must be non-empty for every label and must say WHY (ids, hashes, markers...)."""
    fresh_hash, fresh_db = fresh_db_hash(), load_fresh_db()
    prio = triage(trajs, rules)
    golden_hash, golden_bad = {}, {}
    for tid in {t["task_id"] for t in trajs}:
        golden_hash[tid] = end_state_hash(golden_final_db(tasks[tid]))
        golden_bad[tid] = golden_problems(tasks[tid])

    rows, info = [], {}
    for t in trajs:
        tr_id = t["trajectory_id"]
        tid = t["task_id"]
        r_hash = replay_end_state_hash(t)
        strict_pass = (r_hash == golden_hash[tid])
        info[tr_id] = {
            "strict_pass": strict_pass,
            "r_hash": r_hash,
            "ef": env_flake_evidence(t, strict_pass, fresh_hash, rules),
            "sd": sim_drift_evidence(t, tasks[tid], fresh_db, rules),
            "unc": has_uncertainty(t, rules),
        }

    # Rule 3 (task-level): among the task's trajectories that are not Env-Flake / Simulator-Drift, at least one
    # uncertainty marker AND >= 2 distinct strict replayed end-state hashes.
    candidates: dict[str, list[dict]] = defaultdict(list)
    for t in trajs:
        d = info[t["trajectory_id"]]
        if not d["ef"] and not d["sd"]:
            candidates[t["task_id"]].append(t)
    ambiguous_ev: dict[str, str] = {}
    for tid, group in candidates.items():
        unc_ids = [t["trajectory_id"] for t in group if info[t["trajectory_id"]]["unc"]]
        hashes = {info[t["trajectory_id"]]["r_hash"] for t in group}
        if unc_ids and len(hashes) >= 2:
            ambiguous_ev[tid] = (f"task {tid}: uncertainty marker in USER msg of {', '.join(sorted(unc_ids))}; "
                                 f"{len(hashes)} distinct strict end-state hashes over {len(group)} trajectories")

    for t in trajs:
        tr_id = t["trajectory_id"]
        tid = t["task_id"]
        d = info[tr_id]
        raw_status = "pass" if t.get("raw_status", t.get("status")) == "pass" else "fail"
        strict_status = "pass" if d["strict_pass"] else "fail"
        legacy_reward = (t.get("checker") or {}).get("reward")
        legacy_pass = bool(legacy_reward) if legacy_reward is not None else raw_status == "pass"
        if d["ef"]:
            label, action, ev = "Env-Flake", "Rerun", d["ef"]
        elif d["sd"]:
            label, action, ev = "Simulator-Drift", "Flag", d["sd"]
        elif tid in ambiguous_ev:
            label, action, ev = "Ambiguous-Instruction", "Exclude", ambiguous_ev[tid]
        elif golden_bad[tid]:
            label, action, ev = "Checker-Bug", "Exclude", "invalid golden: " + "; ".join(golden_bad[tid])
        elif legacy_pass != d["strict_pass"]:
            label, action = "Checker-Bug", "Patch Checker"
            ev = (f"legacy reward={legacy_reward} but strict re-check {strict_status.upper()}: replay hash "
                  f"{d['r_hash'][:12]} vs golden {golden_hash[tid][:12]}")
        elif not d["strict_pass"]:
            label, action, ev = "Valid", "Keep", (f"genuine fail: replay hash {d['r_hash'][:12]} != golden "
                                                  f"{golden_hash[tid][:12]}, legacy reward agrees")
        else:
            label, action, ev = "Valid", "Keep", (f"genuine pass: replay hash {d['r_hash'][:12]} == golden, "
                                                  f"legacy reward agrees")
        rows.append({
            "trajectory_id": tr_id,
            "task_id": tid,
            "raw_status": raw_status,
            "audit_label": label,
            "action": action,
            "evidence_note": ev,
            "triage_priority": prio[tr_id],
            "strict_status": strict_status,
        })
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    n = len(a)
    if n == 0:
        return 1.0
    p_o = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    labels = set(ca) | set(cb)
    p_e = sum((ca[l] / n) * (cb[l] / n) for l in labels)
    if p_e == 1:
        return 1.0
    return (p_o - p_e) / (1.0 - p_e)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    peer_map = {p["trajectory_id"]: p["audit_label"] for p in peer}
    updated = [dict(r) for r in rows]
    adj_rows: list[dict] = []
    primary_labels: list[str] = []
    peer_labels: list[str] = []
    for r in updated:
        tid = r["trajectory_id"]
        if tid not in peer_map:
            continue
        p_lbl = r["audit_label"]
        b_lbl = peer_map[tid]
        primary_labels.append(p_lbl)
        peer_labels.append(b_lbl)
        if p_lbl == b_lbl:
            final_lbl, rule = p_lbl, "agree"
        elif p_lbl == "Ambiguous-Instruction" or b_lbl == "Ambiguous-Instruction":
            final_lbl, rule = "Ambiguous-Instruction", "ambiguity-wins"
            r["audit_label"] = "Ambiguous-Instruction"
            r["action"] = "Exclude"
            r["evidence_note"] = f"adjudicated: expert unsure; {r['evidence_note']}"
        else:
            final_lbl, rule = p_lbl, "evidence-wins"
        adj_rows.append({
            "trajectory_id": tid,
            "primary_label": p_lbl,
            "peer_label": b_lbl,
            "final_label": final_lbl,
            "rule": rule,
        })
    kappa = cohen_kappa(primary_labels, peer_labels)
    return updated, adj_rows, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    by_task: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("action") == "Exclude":
            by_task.setdefault(r["task_id"], []).append(r)
    out: list[dict] = []
    for tid in sorted(by_task):
        trows = by_task[tid]
        reason = "Ambiguous-Instruction" if any(r["audit_label"] == "Ambiguous-Instruction" for r in trows) else "Checker-Bug"
        out.append({
            "id": tid,
            "reason": reason,
            "trajectories": sorted(r["trajectory_id"] for r in trows),
        })
    return out


def label_stats(rows: list[dict]) -> list[dict]:
    n = len(rows)
    c = Counter(r["audit_label"] for r in rows)
    return [{"audit_label": l, "count": c[l], "share": round(c[l] / n, 4)} for l in AUDIT_LABELS]


def run_block1() -> dict:
    rules = load_yaml(CONFIG / "audit_rules.yaml")
    trajs = read_jsonl(CALIBRATION / "retail_60_trajectories.jsonl")
    tasks = load_tasks()
    rows = label_trajectories(trajs, tasks, rules)
    rows, adj, kappa = adjudicate(rows, read_csv(CALIBRATION / "peer_audit_6.csv"))
    excl = exclusions(rows)
    write_csv(REPORTS / "audit_60_trajectories.csv", rows, AUDIT_COLUMNS)
    write_csv(REPORTS / "audit_label_stats.csv", label_stats(rows), ["audit_label", "count", "share"])
    write_csv(REPORTS / "audit_adjudication.csv", adj,
              ["trajectory_id", "primary_label", "peer_label", "final_label", "rule"])
    write_json(REPORTS / "audit_exclusions.json", {"cohen_kappa_double_audit": round(kappa, 4), "exclusions": excl})
    dev = read_json_ids(SLICES / "retail_dev_task_ids.json")
    excluded = {e["id"] for e in excl}
    write_json(SLICES / "retail_dev_clean_task_ids.json",
               {"slice": "retail_dev_clean", "benchmark": "tau2-bench-retail", "derived_from": "retail_dev_task_ids.json",
                "excluded": sorted(excluded), "task_ids": [t for t in dev if t not in excluded]})
    return {"rows": rows, "kappa": kappa, "exclusions": excl}


def read_json_ids(path) -> list[str]:
    import json
    data = json.loads(path.read_text())
    return data["task_ids"] if isinstance(data, dict) else data
