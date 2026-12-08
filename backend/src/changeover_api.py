"""换型判断与“换型 + 清单签发”合并提交接口。

路由：

- ``GET  /api/changeover/context``       规则、两个模型、公布值、两组覆盖与现役指针
- ``GET  /api/changeover/judgments``      历史判断记录（审计）
- ``POST /api/changeover/judgments``     执行一次换型判断（幂等键可选）
- ``POST /api/plans/{run_id}/changeover-sign``
                                         换型判断与班长签发在同一事务内提交；
                                         签发清单由结论对应的单一模型全同源产出

失败语义：判断计算失败只写 failed 记录并返回 422，现役指针不变；
成功结论为 keep 时指针不动；switch 且指针变化时才记一条换型事件。
"""

import logging
from collections import Counter
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from src import changeovers as co
from src.audit import record
from src.business.changeover import (
    CLASS_ORDER,
    DEFAULT_JUDGE_GROUP,
    PERFORMANCE_LIMIT_MS,
    RECALL_MARGIN_PP,
    RECONCILE_TOLERANCE_PP,
    ChangeoverError,
    build_signed_items,
    ensure_uniform_model,
    evaluate_with_models,
)
from src.business.changeover_demo import seed_inputs
from src.business.model_versions import (
    ACTIVE_MODEL_ID,
    ACTIVE_MODEL_KIND,
    ACTIVE_MODEL_LABEL,
    CANDIDATE_MODEL_ID,
    CANDIDATE_MODEL_KIND,
    CANDIDATE_MODEL_LABEL,
)
from src.contracts import ChangeoverSignInput, JudgmentInput
from src.reviews import decide, read_review
from src.runs_api import require_run
from src.security import identity, require_role
from src.storage import engine

LOG = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


def require_roles(*roles):
    def authorize(actor=Depends(identity)):
        if actor["role"] not in roles:
            raise HTTPException(403, f"Role required: {' or '.join(roles)}")
        return actor
    return authorize


def _summary(row: dict) -> dict:
    return {key: row.get(key) for key in co.JUDGMENT_PUBLIC}


def _signoff_summary(row: dict) -> dict:
    if row is None:
        return None
    return {
        "run_id": row["run_id"],
        "judgment_id": row["judgment_id"],
        "reviewer": row["reviewer"],
        "decision": row["decision"],
        "note": row["note"],
        "model_role": row["model_role"],
        "model_id": row["model_id"],
        "item_count": row["item_count"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "uniform": True,
    }


def _failed_response(exc: Exception, *, payload_key, dataset_id, judge_group,
                     hash_value, actor, status_code=422):
    """落一条 failed 判断（不触碰现役指针），并返回失败响应。"""
    message = str(exc) or exc.__class__.__name__
    try:
        with engine.begin() as conn:
            # 失败尝试只作审计，不占用 idempotency_key：同键重试应重新判断，
            # 且失败路径绝不移动现役指针、不写换型事件。
            judgment_id = co.insert_judgment(
                conn, idempotency_key=None, dataset_id=dataset_id,
                judge_group=judge_group, status="failed",
                content_hash_value=hash_value or uuid4().hex, actor=actor,
                error=message[:1000],
            )
            record(conn, actor, "changeover_failed", judgment_id)
            active = co.current_active(conn)
    except Exception:  # 审计落库本身失败时不能掩盖原始判断错误
        LOG.exception("Failed to persist changeover failure record")
        with engine.connect() as conn:
            active = co.current_active(conn)
        judgment_id = None
    return JSONResponse(status_code=status_code, content={
        "status": "failed", "judgment_id": judgment_id, "detail": message,
        "active_model": active,
        "rule": "判断失败时保留现役，不记录换型",
    })


@router.get("/changeover/context")
def changeover_context(actor=Depends(identity)):
    with engine.connect() as conn:
        active = co.current_active(conn)
        publication = co.get_publication(conn)
        recent = co.list_judgments(conn, limit=5)
    inputs = seed_inputs()
    groups_manifest = {}
    for key in ("last_month", "current_shift"):
        spec = inputs["groups"][key]
        counts = Counter(row["disposition"] for row in spec["rows"])
        groups_manifest[key] = {
            "shift_lot": spec["shift_lot"],
            "title": spec["title"],
            "n": len(spec["rows"]),
            "class_counts": {label: counts.get(label, 0) for label in CLASS_ORDER},
            "classes_complete": all(counts.get(label, 0) > 0 for label in CLASS_ORDER),
        }
    return {
        "rules": {
            "reconcile_tolerance_pp": RECONCILE_TOLERANCE_PP,
            "recall_margin_pp": RECALL_MARGIN_PP,
            "performance_limit_ms": PERFORMANCE_LIMIT_MS,
            "default_judge_group": DEFAULT_JUDGE_GROUP,
            "judge_groups": [
                {"key": "current_shift", "title": "本班试刻", "shift_lot": "DEC-TRIAL"},
                {"key": "last_month", "title": "上月整月复核", "shift_lot": "NOV-REVIEW"},
            ],
            "decision_rule": "判断组上任一类候选召回比现役低超过 2 个百分点则保留现役，否则可以换型；只按一个判断组决策，另一组作对照。",
            "reconcile_rule": "公布准确率与整月复核实算值偏差不超过 2 个百分点方可对照；否则公布值不得用于换型。",
        },
        "models": {
            "active": {"model_id": ACTIVE_MODEL_ID, "kind": ACTIVE_MODEL_KIND,
                       "label": ACTIVE_MODEL_LABEL},
            "candidate": {"model_id": CANDIDATE_MODEL_ID, "kind": CANDIDATE_MODEL_KIND,
                          "label": CANDIDATE_MODEL_LABEL},
        },
        "publication": publication,
        "groups": groups_manifest,
        "batch": {
            "training_rows": len(inputs["training_rows"]),
            "pending_rows": len(inputs["pending_rows"]),
        },
        "active_model": active,
        "recent_judgments": recent,
    }


@router.get("/changeover/judgments")
def list_changeover_judgments(limit: int = 30, offset: int = 0,
                              actor=Depends(identity)):
    limit = min(max(limit, 1), 100)
    offset = max(offset, 0)
    with engine.connect() as conn:
        return {"items": co.list_judgments(conn, limit, offset)}


@router.post("/changeover/judgments")
def submit_changeover_judgment(payload: JudgmentInput,
                               actor=Depends(require_roles("analyst", "reviewer"))):
    with engine.connect() as conn:
        if payload.idempotency_key:
            existing = co.find_judgment_by_key(conn, payload.idempotency_key)
            if existing is not None:
                active = co.current_active(conn)
                body = {
                    "replayed": True,
                    "judgment": _summary(existing),
                    "report": existing.get("report"),
                    "active_model": active,
                }
                if existing["status"] == "failed":
                    return JSONResponse(status_code=422, content={
                        "status": "failed", "judgment_id": existing["id"],
                        "detail": existing.get("error"), "active_model": active,
                        "replayed": True,
                    })
                return body
        inputs = co.resolve_inputs(conn, payload.dataset_id)
        hash_value = co.content_hash(inputs, payload.judge_group)
        active_before = co.current_active(conn)

    try:
        report, _models = evaluate_with_models(inputs, payload.judge_group)
    except Exception as exc:  # 任何判断失败都 fail-closed 到现役
        LOG.exception("Changeover judgment failed")
        return _failed_response(
            exc, payload_key=payload.idempotency_key, dataset_id=payload.dataset_id,
            judge_group=payload.judge_group, hash_value=hash_value, actor=actor["email"],
        )

    with engine.begin() as conn:
        judgment_id = co.insert_judgment(
            conn, idempotency_key=payload.idempotency_key, dataset_id=payload.dataset_id,
            judge_group=payload.judge_group, status="succeeded",
            decision=report["judge"]["decision"], content_hash_value=hash_value,
            report=report, actor=actor["email"],
        )
        switch_recorded = False
        if report["judge"]["decision"] == "switch":
            switch_recorded = co.activate_candidate(conn, judgment_id, actor["email"])
        record(conn, actor["email"], "changeover_judged", judgment_id)
        active = co.current_active(conn)

    return {
        "replayed": False,
        "judgment_id": judgment_id,
        "status": "succeeded",
        "switch_recorded": switch_recorded,
        "active_before": active_before,
        "active_model": active,
        "report": report,
    }


@router.post("/plans/{run_id}/changeover-sign", status_code=201)
def sign_plan_with_changeover(run_id: str, payload: ChangeoverSignInput,
                              actor=Depends(require_role("reviewer"))):
    with engine.connect() as conn:
        run = require_run(conn, run_id, succeeded=True)
        existing_signoff = co.read_signoff(conn, run_id)
        if existing_signoff is not None:
            judgment = co.get_judgment(conn, existing_signoff["judgment_id"])
            review = read_review(conn, run_id)
            active = co.current_active(conn)
            return JSONResponse(status_code=200, content=jsonable_encoder({
                "replayed": True,
                "run_id": run_id,
                "review": review,
                "signoff": _signoff_summary(existing_signoff),
                "judgment": {"judgment_id": judgment["id"], "status": judgment["status"],
                             "decision": judgment.get("decision"),
                             "report": judgment.get("report")} if judgment else None,
                "active_model": active,
                "items": existing_signoff["items"],
            }))
        if read_review(conn, run_id) is not None:
            raise HTTPException(409, "The plan already has a recorded decision; submit a new run")
        keyed = (co.find_judgment_by_key(conn, payload.idempotency_key)
                 if payload.idempotency_key else None)
        inputs = co.resolve_inputs(conn, run["dataset_id"])
        hash_value = co.content_hash(inputs, payload.judge_group)
        run_options = run["options"] or {}

    if keyed is not None and keyed["status"] == "succeeded" and keyed.get("report"):
        # 幂等键复用已有判断：结论沿用原报告，模型按同输入重建以产出清单。
        report = keyed["report"]
        _report, models = evaluate_with_models(inputs, payload.judge_group)
    else:
        try:
            report, models = evaluate_with_models(inputs, payload.judge_group)
        except Exception as exc:
            LOG.exception("Changeover sign judgment failed")
            return _failed_response(
                exc, payload_key=payload.idempotency_key, dataset_id=run["dataset_id"],
                judge_group=payload.judge_group, hash_value=hash_value, actor=actor["email"],
            )

    decision = report["judge"]["decision"]
    model_role = "candidate" if decision == "switch" else "active"
    try:
        items = build_signed_items(
            pending_rows=inputs["pending_rows"], training_rows=inputs["training_rows"],
            options=run_options, role=model_role, models=models,
        )
        ensure_uniform_model(items)
    except ChangeoverError as exc:
        return _failed_response(
            exc, payload_key=payload.idempotency_key, dataset_id=run["dataset_id"],
            judge_group=payload.judge_group, hash_value=hash_value, actor=actor["email"],
        )

    with engine.begin() as conn:
        review = decide(conn, run_id, actor["email"], payload.decision, payload.note)
        new_judgment = keyed is None
        if keyed is not None:
            # 复用幂等键对应的既有判断：其换型效果在该判断创建时已处理，
            # 这里只把签发明细挂到同一判断上，不重复记换型。
            judgment_id = keyed["id"]
        else:
            judgment_id = co.insert_judgment(
                conn, idempotency_key=payload.idempotency_key,
                dataset_id=run["dataset_id"], judge_group=payload.judge_group,
                status="succeeded", decision=decision, content_hash_value=hash_value,
                report=report, actor=actor["email"],
            )
            record(conn, actor["email"], "changeover_judged", judgment_id)

        switch_recorded = False
        signoff_row = None
        if payload.decision == "approved":
            co.save_signoff(
                conn, run_id=run_id, judgment_id=judgment_id, reviewer=actor["email"],
                decision="approved", note=payload.note, model_role=model_role,
                model_id=models[model_role].model_id, items=items,
            )
            if decision == "switch" and new_judgment:
                switch_recorded = co.activate_candidate(conn, judgment_id, actor["email"])
            signoff_row = co.read_signoff(conn, run_id)
        else:
            record(conn, actor["email"], "changeover_sign_returned", run_id)
        active = co.current_active(conn)

    return {
        "replayed": False,
        "run_id": run_id,
        "review": review,
        "judgment": {
            "judgment_id": judgment_id,
            "status": "succeeded",
            "decision": decision,
            "decision_cn": report["judge"].get("decision_cn"),
            "switch_recorded": switch_recorded,
            "judge_shift": report["judge"]["judge_shift"],
            "candidate_recalls": report["judge"]["candidate_recalls"],
            "active_recalls": report["judge"]["active_recalls"],
            "blockers": report["judge"]["blockers"],
            "reconciliation": report["reconciliation"],
            "performance": report["performance"],
        },
        "signoff": _signoff_summary(signoff_row),
        "active_model": active,
        "items": items,
    }
