"""Workflow database reads and transactional synchronization after Fabric confirmation."""
import hashlib
import json
from django.db import connections, transaction
from shared.step_order import waiting_steps


def _waiting(cursor, workflow_id):
    cursor.execute('SELECT id,step_order,role_id,status,requires_signature FROM workflow_workflowstep WHERE workflow_id=%s', [workflow_id])
    steps = cursor.fetchall()
    cursor.execute('SELECT prerequisite_step_id,dependent_step_id FROM workflow_stepdependency WHERE workflow_id=%s', [workflow_id])
    return waiting_steps(steps, cursor.fetchall())


def signature_steps(version):
    """The steps of the version's running workflows that can be signed now."""
    with connections['workflow'].cursor() as cursor:
        cursor.execute("SELECT s.id,s.step_name,s.status,s.role_id,s.workflow_id FROM workflow_workflowstep s JOIN workflow_workflow w ON w.id=s.workflow_id "
                       "WHERE w.version_id=%s AND w.status IN ('PENDING','IN_PROGRESS') AND s.status='PENDING' ORDER BY s.workflow_id,s.step_order", [version.pk])
        rows = cursor.fetchall()
        waiting = {step_id for workflow_id in {row[4] for row in rows} for step_id in _waiting(cursor, workflow_id)}
        return [row[:4] for row in rows if row[0] not in waiting]


def signing_step(step_id):
    """((role_id, status, version_id), blocked); blocked while the step waits for others or its workflow was rejected."""
    with connections['workflow'].cursor() as cursor:
        cursor.execute('SELECT s.role_id,s.status,w.version_id,w.id,w.status FROM workflow_workflowstep s JOIN workflow_workflow w ON w.id=s.workflow_id WHERE s.id=%s', [step_id])
        row = cursor.fetchone()
        if not row:
            return None, False
        return row[:3], row[4] == 'REJECTED' or step_id in _waiting(cursor, row[3])


def synchronize_confirmed_signature(op):
    """Write the signed decision (approve, or reject with a reason) to its step and workflow."""
    manifest = json.loads(op.manifest)
    decision = 'REJECTED' if manifest.get('decision') == 'REJECTED' else 'APPROVED'
    evidence = 'RSA verified; Fabric tx ' + op.tx_id
    comment = f"{manifest['comment']} ({evidence})" if manifest.get('comment') else evidence
    with transaction.atomic(using='workflow'):
        with connections['workflow'].cursor() as c:
            c.execute('SELECT s.workflow_id, w.version_id FROM workflow_workflowstep s JOIN workflow_workflow w ON w.id=s.workflow_id WHERE s.id=%s FOR UPDATE OF s', [op.step_id])
            row = c.fetchone()
            if not row or row[1] != op.version_id:
                raise ValueError('Không thể đồng bộ bước ký sang workflow.')
            c.execute("UPDATE workflow_workflowstep SET status=%s, completed_at=%s WHERE id=%s AND status='PENDING'", [decision, op.confirmed_at, op.step_id])
            c.execute("SELECT 1 FROM workflow_approval WHERE step_id=%s AND user_id=%s AND status=%s", [op.step_id, op.actor_id, decision])
            if not c.fetchone():
                c.execute("INSERT INTO workflow_approval (step_id,user_id,status,comment,approved_at) VALUES (%s,%s,%s,%s,%s)", [op.step_id, op.actor_id, decision, comment, op.confirmed_at])
            # The signature itself, with the Fabric transaction that holds it (once per transaction).
            c.execute('SELECT 1 FROM workflow_digitalsignature WHERE step_id=%s AND user_id=%s AND tx_hash=%s', [op.step_id, op.actor_id, op.tx_id])
            if not c.fetchone():
                c.execute('INSERT INTO workflow_digitalsignature (step_id,user_id,signature_hash,signed_at,key_id,algorithm,block_hash,'
                          'block_number,tx_hash,verified,verified_at) VALUES (%s,%s,%s,%s,NULL,%s,%s,%s,%s,true,%s)',
                          [op.step_id, op.actor_id, hashlib.sha256(op.signature_base64.encode()).hexdigest(), op.accepted_at or op.confirmed_at,
                           'RSA-3072 PKCS#1 v1.5 SHA-256', op.block_hash, op.block_number, op.tx_id, op.confirmed_at])
            if decision == 'REJECTED':
                c.execute("UPDATE workflow_workflow SET status='REJECTED', completed_at=%s WHERE id=%s AND status <> 'COMPLETED'", [op.confirmed_at, row[0]])
                return
            c.execute("SELECT count(*) FROM workflow_workflowstep WHERE workflow_id=%s AND status <> 'APPROVED'", [row[0]])
            complete = c.fetchone()[0] == 0
            # A review rejected while this signature was being written keeps the workflow rejected.
            c.execute("UPDATE workflow_workflow SET status=%s, completed_at=%s WHERE id=%s AND status <> 'REJECTED'", ['COMPLETED' if complete else 'IN_PROGRESS', op.confirmed_at if complete else None, row[0]])
