"""Trusted identity recorded by the controller for a certified Trial."""


PROTOCOL = "linux-bwrap-offline/1"


def execution_proof(snapshot):
    binding = snapshot["certified_binding"]
    return {
        "protocol": binding["protocol"],
        "binding_digest": binding["digest"],
        "rootfs_sha256": binding["rootfs_sha256"],
        "model_snapshot": binding["model_snapshot"],
    }


def has_certified_proof(snapshot, trial_rows, summary):
    binding = snapshot.get("certified_binding")
    if not binding or binding.get("protocol") != PROTOCOL or snapshot.get("profile") != "certified":
        return False
    return (
        snapshot.get("visibility") == "hidden"
        and snapshot.get("execution_mode") == "managed"
        and bool(snapshot.get("scoring_rules_digest"))
        and snapshot["agent_config"]["model"]["snapshot"] == binding["model_snapshot"]
        and summary["complete"]
        and len(trial_rows) == snapshot["expected_trials"]
        and all(row.get("execution_proof") == execution_proof(snapshot) for row in trial_rows.values())
    )
