"""Đọc và cập nhật bước duyệt trong database của workflow_service."""

import hashlib
import json

from django.db import connections, transaction

from shared.step_order import waiting_steps

# ========================================================================================
# TRƯỚC KHI KÝ: bước nào ký được
# ========================================================================================


# Được gọi bởi: signature_steps, signing_step
def _waiting(cursor, workflow_id):
    """Mã các bước còn phải chờ bước khác xong trước."""
    cursor.execute(
        "SELECT id,step_order,role_id,status,requires_signature"
        " FROM workflow_workflowstep WHERE workflow_id=%s",
        [workflow_id],
    )
    steps = cursor.fetchall()
    cursor.execute(
        "SELECT prerequisite_step_id,dependent_step_id"
        " FROM workflow_stepdependency WHERE workflow_id=%s",
        [workflow_id],
    )
    return waiting_steps(steps, cursor.fetchall())


# Được gọi bởi: ledger_operations_service.workflow_steps
def signature_steps(version):
    """Các bước ký được lúc này của phiên bản: (mã bước, tên, trạng thái, mã vai trò)."""
    with connections["workflow"].cursor() as cursor:
        cursor.execute(
            "SELECT s.id,s.step_name,s.status,s.role_id,s.workflow_id FROM workflow_workflowstep s"
            " JOIN workflow_workflow w ON w.id=s.workflow_id"
            " WHERE w.version_id=%s AND w.status IN ('PENDING','IN_PROGRESS')"
            " AND s.status='PENDING' ORDER BY s.workflow_id,s.step_order",
            [version.pk],
        )
        rows = cursor.fetchall()
        waiting = set()
        for workflow_id in {row[4] for row in rows}:
            waiting.update(_waiting(cursor, workflow_id))
        return [row[:4] for row in rows if row[0] not in waiting]


# Được gọi bởi: ledger_service.workflow_step
def signing_step(step_id):
    """((mã vai trò, trạng thái, mã phiên bản), bị chặn) của một bước; không có thì (None, False).

    Bị chặn khi bước còn chờ bước khác, hoặc quy trình đã bị từ chối."""
    with connections["workflow"].cursor() as cursor:
        cursor.execute(
            "SELECT s.role_id,s.status,w.version_id,w.id,w.status FROM workflow_workflowstep s"
            " JOIN workflow_workflow w ON w.id=s.workflow_id WHERE s.id=%s",
            [step_id],
        )
        row = cursor.fetchone()
        if not row:
            return None, False
        return row[:3], row[4] == "REJECTED" or step_id in _waiting(cursor, row[3])


# ========================================================================================
# SAU KHI FABRIC XÁC NHẬN: cập nhật bước duyệt
# ========================================================================================


# Được gọi bởi: ledger_service.sync_workflow
def synchronize_confirmed_signature(op):
    """Ghi quyết định đã ký vào bước duyệt, lưu chữ ký, rồi cập nhật trạng thái cả quy trình.

    Chạy lại nhiều lần vẫn chỉ có một dòng duyệt và một dòng chữ ký."""
    manifest = json.loads(op.manifest)
    decision = "REJECTED" if manifest.get("decision") == "REJECTED" else "APPROVED"
    evidence = "RSA verified; Fabric tx " + op.tx_id
    comment = f"{manifest['comment']} ({evidence})" if manifest.get("comment") else evidence
    with transaction.atomic(using="workflow"), connections["workflow"].cursor() as cursor:
        cursor.execute(
            "SELECT s.workflow_id, w.version_id FROM workflow_workflowstep s"
            " JOIN workflow_workflow w ON w.id=s.workflow_id WHERE s.id=%s FOR UPDATE OF s",
            [op.step_id],
        )
        row = cursor.fetchone()
        if not row or row[1] != op.version_id:
            raise ValueError("Không thể đồng bộ bước ký sang workflow.")
        cursor.execute(
            "UPDATE workflow_workflowstep SET status=%s, completed_at=%s"
            " WHERE id=%s AND status='PENDING'",
            [decision, op.confirmed_at, op.step_id],
        )
        _save_approval(cursor, op, decision, comment)
        _save_signature(cursor, op)
        _update_workflow_status(cursor, op, row[0], decision)


# Được gọi bởi: synchronize_confirmed_signature
def _save_approval(cursor, op, decision, comment):
    """Thêm dòng "ai đã duyệt hoặc từ chối bước này", nếu chưa có."""
    cursor.execute(
        "SELECT 1 FROM workflow_approval WHERE step_id=%s AND user_id=%s AND status=%s",
        [op.step_id, op.actor_id, decision],
    )
    if not cursor.fetchone():
        cursor.execute(
            "INSERT INTO workflow_approval (step_id,user_id,status,comment,approved_at)"
            " VALUES (%s,%s,%s,%s,%s)",
            [op.step_id, op.actor_id, decision, comment, op.confirmed_at],
        )


# Được gọi bởi: synchronize_confirmed_signature
def _save_signature(cursor, op):
    """Thêm dòng chữ ký kèm mã giao dịch Fabric, nếu chưa có."""
    cursor.execute(
        "SELECT 1 FROM workflow_digitalsignature WHERE step_id=%s AND user_id=%s AND tx_hash=%s",
        [op.step_id, op.actor_id, op.tx_id],
    )
    if not cursor.fetchone():
        cursor.execute(
            "INSERT INTO workflow_digitalsignature"
            " (step_id,user_id,signature_hash,signed_at,key_id,algorithm,block_hash,"
            "block_number,tx_hash,verified,verified_at)"
            " VALUES (%s,%s,%s,%s,NULL,%s,%s,%s,%s,true,%s)",
            [
                op.step_id,
                op.actor_id,
                hashlib.sha256(op.signature_base64.encode()).hexdigest(),
                op.accepted_at or op.confirmed_at,
                "RSA-3072 PKCS#1 v1.5 SHA-256",
                op.block_hash,
                op.block_number,
                op.tx_id,
                op.confirmed_at,
            ],
        )


# Được gọi bởi: synchronize_confirmed_signature
def _update_workflow_status(cursor, op, workflow_id, decision):
    """Một bước bị từ chối thì cả quy trình bị từ chối; mọi bước đã duyệt thì hoàn thành."""
    if decision == "REJECTED":
        cursor.execute(
            "UPDATE workflow_workflow SET status='REJECTED', completed_at=%s"
            " WHERE id=%s AND status <> 'COMPLETED'",
            [op.confirmed_at, workflow_id],
        )
        return
    cursor.execute(
        "SELECT count(*) FROM workflow_workflowstep WHERE workflow_id=%s AND status <> 'APPROVED'",
        [workflow_id],
    )
    complete = cursor.fetchone()[0] == 0
    # Quy trình bị từ chối trong lúc chữ ký này đang ghi thì vẫn giữ là bị từ chối.
    cursor.execute(
        "UPDATE workflow_workflow SET status=%s, completed_at=%s"
        " WHERE id=%s AND status <> 'REJECTED'",
        [
            "COMPLETED" if complete else "IN_PROGRESS",
            op.confirmed_at if complete else None,
            workflow_id,
        ],
    )
