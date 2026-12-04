"""Which workflow steps must still wait: one rule for workflow_service (what it shows) and the ledger (what can be signed)."""

APPROVER_ROLES = {5, 11}  # line manager, director: they decide after the reviews


def waiting_steps(steps, links):
    """Ids of the steps that cannot be signed yet. steps: (id, step_order, role_id, status, requires_signature);
    links: (prerequisite_id, dependent_id). The first step opens the workflow, the reviews after it run in parallel,
    and an approver step, the contract signing step and every step after that one wait for all earlier steps."""
    steps = sorted(steps, key=lambda step: (step[1], step[0]))
    unapproved = {step[0] for step in steps if step[3] != 'APPROVED'}
    waiting = {dependent for prerequisite, dependent in links if prerequisite in unapproved}
    signing_reached = False
    for index, (step_id, _, role_id, _, requires_signature) in enumerate(steps):
        signing_reached = signing_reached or requires_signature
        needed = steps[:index] if signing_reached or role_id in APPROVER_ROLES else steps[:min(index, 1)]
        if any(step[0] in unapproved for step in needed):
            waiting.add(step_id)
    return waiting
