from fastapi import APIRouter, Depends, HTTPException

from src.business.profile import PROFILE
from src.contracts import ReviewInput
from src.exports import as_csv
from src.changeovers import read_signoff
from src.reviews import decide, read_review
from src.runs_api import require_run
from src.security import identity, require_role
from src.settings import JWT_ISSUER
from src.storage import engine

router = APIRouter(prefix="/api/plans")


@router.get("/{run_id}")
def plan(run_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        run = require_run(conn, run_id, succeeded=True)
        review = read_review(conn, run_id)
        signoff = read_signoff(conn, run_id)
    if signoff is not None:
        items = signoff["items"]
        items_source = "signed_changeover_list"
        signoff_summary = {
            "model_role": signoff["model_role"], "model_id": signoff["model_id"],
            "judgment_id": signoff["judgment_id"], "uniform": True,
        }
    else:
        items = run["result"]["items"]
        items_source = "run_calculation"
        signoff_summary = None
    return {"run_id": run_id, "project": PROFILE["title"], "review": review,
            "signoff": signoff_summary, "items_source": items_source, "items": items}


@router.post("/{run_id}/review", status_code=201)
def review_plan(run_id: str, payload: ReviewInput, actor=Depends(require_role("reviewer"))):
    with engine.begin() as conn:
        require_run(conn, run_id, succeeded=True)
        review = decide(conn, run_id, actor["email"], payload.decision, payload.note)
        if review is None:
            raise HTTPException(409, "The plan already has a recorded decision; submit a new run")
    return review


@router.get("/{run_id}/export")
def export_plan(run_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        run = require_run(conn, run_id, succeeded=True)
        review = read_review(conn, run_id)
        signoff = read_signoff(conn, run_id)
    if review is None or review["decision"] != "approved":
        raise HTTPException(409, "Approval is required before handoff")
    # 换型合并签发的清单以单一模型同源结果为准；普通签发沿用 run 计算结果。
    items = signoff["items"] if signoff is not None else run["result"]["items"]
    return as_csv(items, f"{JWT_ISSUER}-{run_id[:8]}.csv")
