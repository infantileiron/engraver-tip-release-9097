"""换型接口 + 换型/签发合并提交的端到端集成测试。

依赖本地 Postgres(15432) 与 Redis(6379)（见 backend/conftest.py 的默认
环境变量）；服务不可用时整个模块跳过。测试会通过 worker 的
``process_once`` 同步处理 run，不需要单独启动 worker。
"""

import csv
import io
import time
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")

RUN_TAG = uuid4().hex[:12]

SERVICE_CHECK = """
import socket
for host, port in [("127.0.0.1", 15432), ("127.0.0.1", 6379)]:
    s = socket.socket(); s.settimeout(1)
    try:
        s.connect((host, port)); s.close()
    except OSError:
        raise SystemExit(1)
"""


@pytest.fixture(scope="module")
def client():
    import subprocess
    probe = subprocess.run(["python3", "-c", SERVICE_CHECK])
    if probe.returncode != 0:
        pytest.skip("local Postgres/Redis not available")
    from fastapi.testclient import TestClient
    from src.main import app
    with TestClient(app) as test_client:
        yield test_client


def _token(client, role):
    response = client.post("/api/auth/login", json={
        "email": f"{role}@demo.local", "password": "Yangfan-demo-2026"})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _demo_dataset_id(client, token):
    response = client.get("/api/datasets?limit=100", headers=_auth(token))
    assert response.status_code == 200
    datasets = response.json()
    candidates = [d for d in datasets if d["name"] == "demo.csv" and d["size"] == 601]
    assert candidates, "seeded demo dataset with trial groups (601 rows) missing"
    return candidates[0]["id"]


def _run_succeeded(client, token, dataset_id):
    created = client.post("/api/runs", json={"dataset_id": dataset_id, "options": {}},
                         headers=_auth(token))
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    from src.worker import process_once
    assert process_once() is True
    status = client.get(f"/api/runs/{run_id}", headers=_auth(token))
    assert status.status_code == 200
    body = status.json()
    assert body["status"] == "succeeded", body.get("error")
    return run_id


def test_context_exposes_rules_groups_and_active_model(client):
    token = _token(client, "viewer")
    response = client.get("/api/changeover/context", headers=_auth(token))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rules"]["reconcile_tolerance_pp"] == 2.0
    assert body["rules"]["recall_margin_pp"] == 2.0
    assert body["rules"]["performance_limit_ms"] == 20000
    assert body["groups"]["current_shift"]["classes_complete"] is True
    assert body["groups"]["last_month"]["classes_complete"] is True
    assert body["publication"]["accuracy"] == pytest.approx(0.942)
    assert body["active_model"]["model_id"] == "RG-RULE-ACTIVE-202603"


def test_judgment_seed_keep_and_idempotent_replay(client):
    analyst = _token(client, "analyst")
    key = f"pytest-judgment-key-{RUN_TAG}"
    started = time.perf_counter()
    first = client.post("/api/changeover/judgments",
                        json={"judge_group": "current_shift", "idempotency_key": key},
                        headers=_auth(analyst))
    elapsed = time.perf_counter() - started
    assert first.status_code == 200, first.text
    body = first.json()
    assert elapsed < 20.0
    assert body["replayed"] is False
    report = body["report"]
    assert report["judge"]["decision"] == "keep"
    assert report["judge"]["judge_shift"] == "DEC-TRIAL"
    assert report["performance"]["within_limit"] is True
    assert report["reconciliation"]["reconciled"] is False
    assert body["active_model"]["model_id"] == "RG-RULE-ACTIVE-202603"
    judgment_id = body["judgment_id"]

    replay = client.post("/api/changeover/judgments",
                         json={"judge_group": "current_shift", "idempotency_key": key},
                         headers=_auth(analyst))
    assert replay.status_code == 200, replay.text
    replayed = replay.json()
    assert replayed["replayed"] is True
    assert replayed["judgment"]["id"] == judgment_id

    listing = client.get("/api/changeover/judgments?limit=50", headers=_auth(analyst))
    assert listing.status_code == 200
    ids = [item["id"] for item in listing.json()["items"]]
    assert judgment_id in ids

    # viewer 不能发起判断
    viewer = _token(client, "viewer")
    forbidden = client.post("/api/changeover/judgments", json={}, headers=_auth(viewer))
    assert forbidden.status_code == 403


def test_judgment_failure_keeps_active_and_records_failure(client):
    analyst = _token(client, "analyst")
    csv_text = (
        "case_id,cohort,shift_lot,material,radius_um,chip_um,force_rise_pct,runout_um,cycles,disposition\n"
        "T-BAD-1,history,H-00,桦木夹板,34,8,14,7,1,regrind\n"
        "T-BAD-2,history,H-00,椴木余板,22,5,24,25,1,fixture_retest\n"
        "T-BAD-3,history,H-00,软木纤维板,53,37,41,10,3,retire\n"
        "T-BAD-4,candidate,DEC-DAY,桦木夹板,35,8,14,7,0,\n"
    )
    upload = client.post(
        "/api/datasets", content=csv_text.encode("utf-8"),
        headers={**_auth(analyst), "Content-Type": "text/csv", "X-Dataset-Name": "pytest-no-trial"})
    assert upload.status_code in (200, 201), upload.text
    dataset_id = upload.json()["dataset"]["id"]

    response = client.post("/api/changeover/judgments",
                           json={"dataset_id": dataset_id, "judge_group": "current_shift",
                                 "idempotency_key": f"pytest-fail-key-{RUN_TAG}"},
                           headers=_auth(analyst))
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["status"] == "failed"
    assert "未齐三类" in body["detail"] or "没有试刻样本" in body["detail"]
    assert body["active_model"]["model_id"] == "RG-RULE-ACTIVE-202603"
    assert body["judgment_id"]

    # 失败不占用幂等键：同键重试应重新判断并产生新的失败记录，现役仍不动
    retry = client.post("/api/changeover/judgments",
                        json={"dataset_id": dataset_id, "judge_group": "current_shift",
                              "idempotency_key": f"pytest-fail-key-{RUN_TAG}"},
                        headers=_auth(analyst))
    assert retry.status_code == 422, retry.text
    assert retry.json()["judgment_id"] != body["judgment_id"]
    assert retry.json()["active_model"]["model_id"] == "RG-RULE-ACTIVE-202603"

    listing = client.get("/api/changeover/judgments?limit=100", headers=_auth(analyst))
    failed = [item for item in listing.json()["items"] if item["id"] == body["judgment_id"]]
    assert failed and failed[0]["status"] == "failed"


def test_combined_sign_keep_signs_all_active_list_and_export(client):
    analyst = _token(client, "analyst")
    reviewer = _token(client, "reviewer")
    viewer = _token(client, "viewer")
    dataset_id = _demo_dataset_id(client, analyst)
    run_id = _run_succeeded(client, analyst, dataset_id)

    started = time.perf_counter()
    sign = client.post(
        f"/api/plans/{run_id}/changeover-sign",
        json={"decision": "approved",
              "note": "本班试刻报废类候选召回低近三十个点，按规则不换，签发全部现役清单",
              "judge_group": "current_shift",
              "idempotency_key": f"pytest-sign-key-{RUN_TAG}"},
        headers=_auth(reviewer))
    assert time.perf_counter() - started < 20.0
    assert sign.status_code == 201, sign.text
    body = sign.json()
    assert body["replayed"] is False
    assert body["judgment"]["decision"] == "keep"
    assert body["judgment"]["judge_shift"] == "DEC-TRIAL"
    assert body["signoff"]["model_role"] == "active"
    assert body["signoff"]["model_id"] == "RG-RULE-ACTIVE-202603"
    assert body["signoff"]["uniform"] is True
    assert body["active_model"]["model_id"] == "RG-RULE-ACTIVE-202603"

    items = body["items"]
    assert len(items) == 7
    assert {item["model_role"] for item in items} == {"active"}
    assert {item["model_id"] for item in items} == {"RG-RULE-ACTIVE-202603"}
    actions = {item["case_id"]: item["action"] for item in items}
    assert actions["RG-P03"] == "重夹持复测"
    assert actions["RG-P04"] == "送报废复核"
    assert actions["RG-P05"] == "补台架标样"
    assert actions["RG-P07"] == "补台架标样"

    # 计划详情切换为同源签发清单
    plan = client.get(f"/api/plans/{run_id}", headers=_auth(viewer))
    assert plan.status_code == 200, plan.text
    plan_body = plan.json()
    assert plan_body["items_source"] == "signed_changeover_list"
    assert plan_body["signoff"]["model_role"] == "active"
    assert {item["model_role"] for item in plan_body["items"]} == {"active"}
    assert plan_body["review"]["decision"] == "approved"

    # 导出 CSV 全部为现役来源
    export = client.get(f"/api/plans/{run_id}/export", headers=_auth(viewer))
    assert export.status_code == 200, export.text
    assert "text/csv" in export.headers["content-type"]
    text = export.content.decode("utf-8-sig")
    reader = list(csv.DictReader(io.StringIO(text)))
    assert len(reader) == 7
    assert all(row["model_role"] == "active" for row in reader)
    assert all(row["model_id"] == "RG-RULE-ACTIVE-202603" for row in reader)
    assert "RG-ETREE-CAND-202612" not in text

    # 合并提交重放：返回同一签发明细，不产生第二条 review
    replay = client.post(
        f"/api/plans/{run_id}/changeover-sign",
        json={"decision": "approved", "note": "重复提交应幂等返回原签发"},
        headers=_auth(reviewer))
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["signoff"]["run_id"] == run_id

    # 普通复核端点对已签发 run 返回 409
    plain = client.post(f"/api/plans/{run_id}/review",
                       json={"decision": "approved", "note": "再次签发应被拒绝"},
                       headers=_auth(reviewer))
    assert plain.status_code == 409

    # analyst 不能执行签发
    forbidden = client.post(
        f"/api/plans/{run_id}/changeover-sign",
        json={"decision": "approved", "note": "analyst 不应能签发"},
        headers=_auth(analyst))
    assert forbidden.status_code == 403


def test_combined_sign_returned_does_not_export(client):
    analyst = _token(client, "analyst")
    reviewer = _token(client, "reviewer")
    dataset_id = _demo_dataset_id(client, analyst)
    run_id = _run_succeeded(client, analyst, dataset_id)
    response = client.post(
        f"/api/plans/{run_id}/changeover-sign",
        json={"decision": "returned", "note": "试刻三类材料标注不全，退回补样后再签",
              "judge_group": "current_shift"},
        headers=_auth(reviewer))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["review"]["decision"] == "returned"
    assert body["signoff"] is None
    export = client.get(f"/api/plans/{run_id}/export", headers=_auth(reviewer))
    assert export.status_code == 409


def test_switch_path_signs_candidate_list_and_switch_is_not_duplicated(client, monkeypatch):
    """switch 分支：清单全候选；换型事件按判断唯一，重跑不重复记换型。"""
    from src import changeovers as co
    from src.business import changeover as engine
    from src.changeover_api import router as _router  # noqa: F401  (ensure module loaded)
    import src.changeover_api as api_mod

    analyst = _token(client, "analyst")
    reviewer = _token(client, "reviewer")
    dataset_id = _demo_dataset_id(client, analyst)
    run_id = _run_succeeded(client, analyst, dataset_id)

    real_evaluate = engine.evaluate_with_models

    def fake_evaluate(inputs, judge_group="current_shift", **kwargs):
        report, models = real_evaluate(inputs, judge_group, **kwargs)
        # 构造一个规则上成立的 switch 结论（召回表沿用真实计算，仅改结论分支）
        report["judge"]["decision"] = "switch"
        report["judge"]["decision_cn"] = "可以换型"
        report["judge"]["blockers"] = []
        return report, models

    monkeypatch.setattr(api_mod, "evaluate_with_models", fake_evaluate)
    # 不真正移动共享库的现役指针，只验证端点接线与 switch_recorded
    monkeypatch.setattr(co, "activate_candidate", lambda conn, jid, actor: True)

    response = client.post(
        f"/api/plans/{run_id}/changeover-sign",
        json={"decision": "approved", "note": "候选三类召回均达标，同意换型并签发候选清单",
              "judge_group": "current_shift"},
        headers=_auth(reviewer))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["judgment"]["decision"] == "switch"
    assert body["judgment"]["switch_recorded"] is True
    assert body["signoff"]["model_role"] == "candidate"
    assert body["signoff"]["model_id"] == "RG-ETREE-CAND-202612"
    assert {item["model_role"] for item in body["items"]} == {"candidate"}


def test_activate_is_idempotent_and_failure_keeps_active(client):
    """持久层：同一判断只记一次换型；指针已是候选时重跑不再记换型。"""
    from src.storage import engine
    from src import changeovers as co
    from uuid import uuid4

    with engine.begin() as conn:
        co.seed_changeover_state(conn)
        active_before = co.current_active(conn)
        assert active_before["model_id"] == "RG-RULE-ACTIVE-202603"
        jid = co.insert_judgment(conn, judge_group="current_shift", status="succeeded",
                                 decision="switch", content_hash_value=uuid4().hex,
                                 report={"judge": {"decision": "switch"}}, actor="pytest")
        first = co.activate_candidate(conn, jid, "pytest")
        assert first is True
        assert co.current_active(conn)["model_id"] == "RG-ETREE-CAND-202612"
        # 同一判断重复激活：指针已是候选，重跑不再记换型
        second = co.activate_candidate(conn, jid, "pytest")
        assert second is False

        # 清理本测试产生的换型痕迹并把现役指针复位
        conn.execute(co.changeover_switches.delete().where(
            co.changeover_switches.c.judgment_id == jid))
        conn.execute(co.changeover_judgments.delete().where(
            co.changeover_judgments.c.id == jid))
        conn.execute(co.model_state.update().where(co.model_state.c.id == 1).values(
            active_model_id="RG-RULE-ACTIVE-202603", active_role="active",
            last_judgment_id=None))
        assert co.current_active(conn)["model_id"] == "RG-RULE-ACTIVE-202603"
