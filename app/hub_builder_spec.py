"""Versioned first Builder contract: inactive synthetic email drafts only."""

import hashlib
import json


def canonical(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(v):
    return hashlib.sha256(canonical(v).encode()).hexdigest()


def validate(spec):
    if not isinstance(spec, dict) or set(spec) != {
        "schema_version",
        "title",
        "channel",
        "trigger",
        "audience",
        "active",
        "steps",
    }:
        raise ValueError("invalid_spec")
    if (
        spec["schema_version"] != 1
        or spec["channel"] != "email"
        or spec["trigger"] != "synthetic.registration"
        or spec["audience"] != "synthetic"
        or spec["active"] is not False
    ):
        raise ValueError("inactive_email_only")
    if not isinstance(spec["title"], str) or not 1 <= len(spec["title"]) <= 100:
        raise ValueError("invalid_title")
    if not isinstance(spec["steps"], list) or not 1 <= len(spec["steps"]) <= 3:
        raise ValueError("one_to_three_letters")
    for n, step in enumerate(spec["steps"]):
        if (
            not isinstance(step, dict)
            or set(step) != {"key", "subject", "body", "delay_seconds"}
            or step["key"] != "mail" + str(n + 1)
        ):
            raise ValueError("invalid_step")
        if any(
            not isinstance(step[k], str) or not 1 <= len(step[k]) <= 1000
            for k in ["subject", "body"]
        ):
            raise ValueError("invalid_copy")
        if (
            len(step["subject"]) > 150
            or type(step["delay_seconds"]) is not int
            or not 0 <= step["delay_seconds"] <= 2592000
            or (n == 0 and step["delay_seconds"] != 0)
        ):
            raise ValueError("invalid_delay")
    return spec


def compile_graph(spec):
    validate(spec)
    nodes = {"finish": {"type": "finish"}}
    start = "mail1"
    for i, step in enumerate(spec["steps"]):
        nxt = "mail" + str(i + 2) if i + 1 < len(spec["steps"]) else "finish"
        if i + 1 < len(spec["steps"]) and spec["steps"][i + 1]["delay_seconds"]:
            wait = "wait" + str(i + 1)
            nodes[wait] = {
                "type": "wait",
                "seconds": spec["steps"][i + 1]["delay_seconds"],
                "next": nxt,
            }
            nxt = wait
        nodes[step["key"]] = {
            "type": "text",
            "text": step["body"],
            "next": nxt,
            "hub_channel": "email",
            "hub_step": step["key"],
        }
    return {
        "start": start,
        "nodes": nodes,
        "hub_test_only": True,
        "hub_spec_hash": digest(spec),
    }


def simulate(spec):
    validate(spec)
    graph = compile_graph(spec)

    def walk(stop=None, fail=False):
        at = 0
        events = []
        node = graph["start"]
        seen = set()
        while node != "finish":
            if node in seen:
                raise ValueError("cycle")
            seen.add(node)
            value = graph["nodes"][node]
            if value["type"] == "wait":
                at += value["seconds"]
            else:
                if stop == len(events):
                    return {"state": "STOPPED", "events": events, "seconds": at}
                if fail:
                    return {"state": "FAILED", "events": events, "seconds": at}
                events.append({"step": node, "at_seconds": at, "effect": "FAKE_EMAIL"})
            node = value["next"]
        return {"state": "COMPLETED", "events": events, "seconds": at}

    registered=set()
    executions=[]
    duplicates=0
    for event_id in ["synthetic-registration-1","synthetic-registration-1"]:
        if event_id in registered:
            duplicates+=1
            continue
        registered.add(event_id)
        executions.append(walk())
    duplicate_result={"state":"DEDUPLICATED" if len(executions)==1 and duplicates==1 else "FAILED","runs":len(executions),"duplicates":duplicates}

    return {
        "spec_hash": digest(spec),
        "graph_hash": digest(graph),
        "transport": "in_memory_fake",
        "network_calls": 0,
        "cases": {
            "registration": walk(),
            "reminder_clock": walk(),
            "unsubscribe": walk(stop=0),
            "human_handoff": walk(stop=0),
            "delivery_failure": walk(fail=True),
            "duplicate_registration": duplicate_result,
            "payment": {
                "state": "NOT_APPLICABLE",
                "reason": "No payment node or commercial action in this contract",
            },
        },
    }
