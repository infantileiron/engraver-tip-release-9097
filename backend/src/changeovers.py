"""换型判断、换型事件、现役模型指针与签发清单的持久化。

关键语义：

- ``changeover_judgments`` 保存每次判断（含失败尝试）；``idempotency_key``
  唯一，重放同一键直接返回原结果，不重复计算、不重复记换型。
- ``model_state`` 是单行现役指针；只有判断成功且结论为 switch、并且候选
  与当前现役不同时才移动指针，并在 ``changeover_switches`` 留一条唯一
  （按 judgment 唯一）的换型记录。判断失败 / keep / 重跑都不动指针。
- ``plan_signoffs`` 保存“换型 + 清单签发”同时提交时、由单一模型版本
  全同源产出的签发清单，供计划详情与导出使用。
"""

import json
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert

from src.audit import record
from src.business.changeover_demo import publication_record
from src.business.model_versions import ACTIVE_MODEL_ID, CANDIDATE_MODEL_ID
from src.datasets import read_dataset
from src.runs import runs
from src.storage import metadata

changeover_judgments = Table(
    "changeover_judgments", metadata,
    Column("id", String(32), primary_key=True),
    Column("idempotency_key", String(128), unique=True),
    Column("dataset_id", String(32)),
    Column("judge_group", String(20), nullable=False),
    Column("status", String(20), nullable=False),  # succeeded | failed
    Column("decision", String(20)),                # switch | keep
    Column("content_hash", String(64), nullable=False),
    Column("report", JSON),
    Column("error", Text),
    Column("actor", String(150), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

changeover_switches = Table(
    "changeover_switches", metadata,
    Column("id", String(32), primary_key=True),
    Column("judgment_id", String(32),
           ForeignKey(changeover_judgments.c.id), unique=True, nullable=False),
    Column("from_model_id", String(64), nullable=False),
    Column("to_model_id", String(64), nullable=False),
    Column("actor", String(150), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

model_state = Table(
    "model_state", metadata,
    Column("id", Integer, primary_key=True),  # 恒为 1 的单行表
    Column("active_model_id", String(64), nullable=False),
    Column("active_role", String(20), nullable=False),
    Column("last_judgment_id", String(32)),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

changeover_publications = Table(
    "changeover_publications", metadata,
    Column("period", String(20), primary_key=True),
    Column("model_id", String(64), nullable=False),
    Column("accuracy", Float, nullable=False),
    Column("source", String(200), nullable=False),
    Column("published_at", DateTime(timezone=True), server_default=func.now()),
)

plan_signoffs = Table(
    "plan_signoffs", metadata,
    Column("run_id", ForeignKey(runs.c.id), primary_key=True),
    Column("judgment_id", String(32),
           ForeignKey(changeover_judgments.c.id), nullable=False),
    Column("reviewer", String(150), nullable=False),
    Column("decision", String(20), nullable=False),  # approved | returned
    Column("note", String(500), nullable=False),
    Column("model_role", String(20), nullable=False),  # candidate | active
    Column("model_id", String(64), nullable=False),
    Column("item_count", Integer, nullable=False),
    Column("items", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

JUDGMENT_PUBLIC = (
    "id", "idempotency_key", "dataset_id", "judge_group", "status",
    "decision", "error", "actor", "created_at",
)


# ---------------------------------------------------------------------------
# 种子状态
# ---------------------------------------------------------------------------

def seed_changeover_state(conn):
    """幂等写入公布值与现役指针初始行（可在 seed 脚本 / 启动时调用）。"""
    publication = publication_record()
    conn.execute(
        insert(changeover_publications)
        .values(period=publication["period"], model_id=publication["model_id"],
                accuracy=publication["accuracy"], source=publication["source"])
        .on_conflict_do_nothing(index_elements=[changeover_publications.c.period])
    )
    conn.execute(
        insert(model_state)
        .values(id=1, active_model_id=ACTIVE_MODEL_ID, active_role="active")
        .on_conflict_do_nothing(index_elements=[model_state.c.id])
    )


def seed_changeover_state_autocommit():
    from src.storage import engine
    with engine.begin() as conn:
        seed_changeover_state(conn)


def get_publication(conn, period="2026-11"):
    row = conn.execute(
        select(changeover_publications).where(changeover_publications.c.period == period)
    ).mappings().one_or_none()
    return dict(row) if row is not None else publication_record()


def current_active(conn):
    row = conn.execute(select(model_state).where(model_state.c.id == 1)).mappings().one_or_none()
    if row is None:
        return {"model_id": ACTIVE_MODEL_ID, "role": "active", "last_judgment_id": None}
    return {
        "model_id": row["active_model_id"],
        "role": row["active_role"],
        "last_judgment_id": row["last_judgment_id"],
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


# ---------------------------------------------------------------------------
# 判断记录
# ---------------------------------------------------------------------------

def content_hash(inputs: dict, judge_group: str) -> str:
    payload = json.dumps(
        {"group": judge_group, "published": inputs.get("published"),
         "groups": inputs.get("groups"), "training": inputs.get("training_rows"),
         "pending": inputs.get("pending_rows")},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def find_judgment_by_key(conn, key: str):
    if not key:
        return None
    row = conn.execute(
        select(changeover_judgments).where(changeover_judgments.c.idempotency_key == key)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def get_judgment(conn, judgment_id: str):
    row = conn.execute(
        select(changeover_judgments).where(changeover_judgments.c.id == judgment_id)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def list_judgments(conn, limit=30, offset=0):
    fields = [changeover_judgments.c[key] for key in JUDGMENT_PUBLIC]
    rows = conn.execute(
        select(*fields).order_by(changeover_judgments.c.created_at.desc(),
                                 changeover_judgments.c.id).limit(limit).offset(offset)
    ).mappings().all()
    return [dict(row) for row in rows]


def insert_judgment(conn, *, idempotency_key=None, dataset_id=None, judge_group,
                     status, content_hash_value, actor, decision=None,
                     report=None, error=None):
    judgment_id = uuid4().hex
    conn.execute(changeover_judgments.insert().values(
        id=judgment_id, idempotency_key=idempotency_key, dataset_id=dataset_id,
        judge_group=judge_group, status=status, decision=decision,
        content_hash=content_hash_value, report=report, error=error, actor=actor,
    ))
    return judgment_id


def activate_candidate(conn, judgment_id: str, actor: str):
    """成功的 switch 才移动现役指针；指针未变则不重复记换型。返回是否新记换型。"""
    active = current_active(conn)
    if active["model_id"] == CANDIDATE_MODEL_ID:
        conn.execute(model_state.update().where(model_state.c.id == 1).values(
            last_judgment_id=judgment_id,
        ))
        return False
    switch_id = uuid4().hex
    conn.execute(changeover_switches.insert().values(
        id=switch_id, judgment_id=judgment_id,
        from_model_id=active["model_id"], to_model_id=CANDIDATE_MODEL_ID, actor=actor,
    ))
    conn.execute(
        insert(model_state)
        .values(id=1, active_model_id=CANDIDATE_MODEL_ID, active_role="candidate",
                last_judgment_id=judgment_id)
        .on_conflict_do_update(
            index_elements=[model_state.c.id],
            set_={"active_model_id": CANDIDATE_MODEL_ID, "active_role": "candidate",
                  "last_judgment_id": judgment_id},
        )
    )
    record(conn, actor, "model_switched", judgment_id)
    return True


# ---------------------------------------------------------------------------
# 签发清单
# ---------------------------------------------------------------------------

def save_signoff(conn, *, run_id, judgment_id, reviewer, decision, note,
                 model_role, model_id, items):
    statement = (
        insert(plan_signoffs)
        .values(run_id=run_id, judgment_id=judgment_id, reviewer=reviewer,
                decision=decision, note=note, model_role=model_role, model_id=model_id,
                item_count=len(items), items=items)
        .on_conflict_do_nothing(index_elements=[plan_signoffs.c.run_id])
        .returning(plan_signoffs.c.run_id)
    )
    saved = conn.execute(statement).scalar_one_or_none()
    return saved is not None


def read_signoff(conn, run_id: str):
    row = conn.execute(select(plan_signoffs).where(plan_signoffs.c.run_id == run_id)
                       ).mappings().one_or_none()
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------

def resolve_inputs(conn, dataset_id=None):
    """dataset_id 为空时使用代码内确定性演示场景；否则从导入数据集还原两组。"""
    if not dataset_id:
        from src.business.changeover_demo import seed_inputs
        return seed_inputs()
    rows = read_dataset(conn, dataset_id)
    if rows is None:
        from fastapi import HTTPException
        raise HTTPException(404, "Dataset not found")
    publication = get_publication(conn)
    return inputs_from_rows_with_publication(rows, publication)


def inputs_from_rows_with_publication(rows, publication):
    from src.business.changeover_demo import inputs_from_dataset_rows
    pub = {"period": publication["period"], "accuracy": float(publication["accuracy"]),
           "source": publication["source"]}
    return inputs_from_dataset_rows(rows, pub)
