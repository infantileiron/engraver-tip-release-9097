# 溪纹标牌坊·雕刻刀尖再研分线

溪纹标牌坊为两条室内导向牌雕刻线回收刀尖。刀具班用木质余料试刻和刀尖显微测量判定哪些刀尖值得再研，哪些复测夹持，哪些退库报废。

## 业务流程

1. 08:00 刀具班从 tip_offcut_nov.csv 导入历班试刻和当班 7 支待查刀尖。
2. 08:15 显微工位登记圆角、最大崩边及端跳，台架回传切槽力增幅。
3. 08:25 参考样本按班次整组留出，查看三类准确率和误判工位。
4. 08:30 检查 RG-P01 与 RG-P02 的 11 分钟再研名额，并接受超额刀尖顺延。
5. 08:40 RG-P03 回夹持台复测，RG-P04 进入磨耗超限报废复核，RG-P05 的材料需要补标样。
6. 09:00 班长复核分线清单，下游工位执行再研并把复刻样留档。

以来源班次整组留出训练 ExtraTrees 多类分类器。输入含材料类别、圆角、崩边、切槽力增幅、跳动和已再研次数。给未知材料、参考跨度外样本及置信度不足者单独派复验，模型候选在可分配再研分钟内排班。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19544/healthz
```

示例配置启用模拟数据，适用于 localhost。API 文档位于
`http://127.0.0.1:19544/docs`。Python 必须为 **3.11.2**。
五个服务使用同一套 Compose，FastAPI 和计算 worker 共用 Python 镜像，
NGINX 提供本机 HTTP 入口，PostgreSQL 保存数据版本、计算和签审，Redis 提供 worker 唤醒与登录限流。

| 角色 | 演示账号 | 操作 |
|---|---|---|
| analyst | analyst@demo.local | 上传 CSV，提交异步计算 |
| reviewer | reviewer@demo.local | 查看审计，复核签发或退回 |
| viewer | viewer@demo.local | 查看数据、结果及签发清单 |

密码均为 `Yangfan-demo-2026`。通过 `POST /api/auth/login` 取得 JWT，
其余业务请求设置 `Authorization: Bearer <token>`。
`docker compose exec -T backend python -m scripts.seed_demo` 可重复初始化演示账号和快照。
独立部署时更新 `JWT_SECRET`、`DB_PASSWORD`，并将 `SEED_DEMO` 设为 `false`。

## 接口

| 流程 | 请求 |
|---|---|
| 读取字段与业务说明 | `GET /api/profile` |
| 读取样本版本和记录 | `GET /api/datasets`、`GET /api/datasets/{dataset_id}/rows` |
| 导入版本 | `POST /api/datasets`，请求体 UTF-8 CSV，头 `Content-Type: text/csv` 与 `X-Dataset-Name` |
| 提交计算 | `POST /api/runs`，JSON 为 `{"dataset_id":"…","options":{}}` |
| 轮询实算和查阅交接清单 | `GET /api/runs/{run_id}`、`GET /api/plans/{run_id}` |
| 记录复核 | `POST /api/plans/{run_id}/review`，JSON 为 `{"decision":"approved","note":"已核对明细"}`，退回用 `returned` |
| 导出已签发的工作清单 | `GET /api/plans/{run_id}/export` |
| 模型换型判断 / 换型与签发合并提交 | 见下文「模型换型判断」：`GET/POST /api/changeover/*`、`POST /api/plans/{run_id}/changeover-sign` |

数据导入按内容哈希去重。CSV 须包含下列字段和唯一的 `case_id`。
`cohort` 接受 `history`（参考或训练）、`candidate`（待计算）和
`trial`（已确认三类标签的换型评估试刻；`shift_lot` 以 `NOV` 开头归入
上月整月复核组，以 `DEC` 开头归入本班试刻组）。

| 字段 | 类型 |
|---|---|
| `shift_lot` | category |
| `material` | category |
| `radius_um` | number |
| `chip_um` | number |
| `force_rise_pct` | number |
| `runout_um` | number |
| `cycles` | number |
| `disposition` | optional_category |

## 模型换型判断

换型在“候选 ExtraTrees（`RG-ETREE-CAND-202612`）”与“现役工艺阈值规则
（`RG-RULE-ACTIVE-202603`）”之间进行，规则实现在
`backend/src/business/changeover.py`，持久化与幂等在
`backend/src/changeovers.py`，接口在 `backend/src/changeover_api.py`。

业务规则（与验收口径一一对应）：

1. **公布值对账**：上月公布准确率与上月整月复核组的实算准确率比较，
   绝对偏差 ≤ 2 个百分点才算对得上；超过则 `reconciliation.reconciled=false`、
   `gate="mismatch_rejected"`，公布值不参与换型，判断一律以复核实算召回为准。
   演示场景中公布值 0.942、整月复核实算 0.822，偏差约 12.0pp，还原
   “公布比复核高十几个点、按它换型会选错”的陷阱。
2. **两组齐三类、只按一组判断**：`last_month`（`NOV-REVIEW`，上月整月复核，
   对照组）与 `current_shift`（`DEC-TRIAL`，本班试刻，默认判断组）都必须
   覆盖 `regrind / fixture_retest / retire` 三类，缺类直接判失败并保留现役。
   请求可用 `judge_group` 切换判断组；响应同时给出判断组与对照组的完整召回。
3. **召回否决线**：结论给出 `judge_shift` 以及候选、现役在判断组上的三类召回。
   任一类候选召回比现役**低超过** 2pp（严格大于；恰好 2.00pp 放行）→
   `decision="keep"` 保留现役；否则 `decision="switch"`。演示场景本班试刻
   报废类候选召回 0.711、现役 1.000（落后 28.9pp），结论为不换。
4. **换型与签发同提交的一致性**：`POST /api/plans/{run_id}/changeover-sign`
   在一个事务内完成换型判断、复核签发与签发明细落库；签发清单由结论对应的
   单一模型对本班 7 支待查刀尖重新走 `route + allocate` 产出，每条带
   `model_role/model_id`，并经 `ensure_uniform_model` 守卫——混用候选与现役
   来源（一半候选一半现役）会被拒绝。keep 签发现役全清单，switch 签发候选
   全清单；`GET /api/plans/{run_id}` 与 `.../export` 优先返回该同源签发明细。
5. **失败 / 重跑安全**：判断异常或输入不合规时写 `changeover_judgments`
   `status=failed` 记录并返回 422，现役指针不动；`idempotency_key` 重放返回
   原判断；只有成功的 switch 且指针确实变化时才写一条按 judgment 唯一的
   `changeover_switches` 并移动 `model_state` 单行指针，重跑不重复记换型。
6. **20 秒上限**：一次判断覆盖整批历史（378 行训练）+ 两组试刻（216 行）+
   本班待查 7 支，报告 `performance.elapsed_ms / within_limit`；本机实测
   引擎约 0.05–0.2 秒、HTTP 端到端约 0.2 秒。

换型接口：

| 流程 | 请求 |
|---|---|
| 读取换型规则、模型、公布值、两组覆盖与现役指针 | `GET /api/changeover/context`（任意登录角色） |
| 执行换型判断（body：`{"dataset_id"?:…,"judge_group"?:…,"idempotency_key"?:…}`） | `POST /api/changeover/judgments`（analyst/reviewer） |
| 查看判断审计记录 | `GET /api/changeover/judgments`（任意登录角色） |
| 换型判断 + 清单签发同时提交（body 同 review，另加 `judge_group`、`idempotency_key`） | `POST /api/plans/{run_id}/changeover-sign`（reviewer） |

本地验证（无需 Docker，需 Python 3.11.2 与 requirements）：

```sh
cd backend
python -m pytest tests/ -q            # 25 个规则/接口测试；API 集成测试需本机 PG:15432 与 Redis:6379
DATABASE_URL=postgresql+psycopg://studio:pw@127.0.0.1:15432/workbench \
REDIS_URL=redis://127.0.0.1:6379/0 \
JWT_SECRET=local_dev_secret_0123456789abcdef_xyz JWT_ISSUER=yangfan-50-engraver-bits \
python -m scripts.seed_demo
```

## 模型参数

- `confidence_min` 允许自动分线的最小票率，默认 0.58，范围 0.34–0.95
- `bench_minutes` 本班可用于再研的分钟数，整数 0–180，默认 11

计算状态为 `queued`、`running`、`succeeded`、`failed`。
计算失败通过 run 的 `error` 返回，修正输入后可提交新 run。
种子由 `backend/src/business/demo.py` 生成，模型拟合与业务分流位于 `backend/src/business/`。
底层 API、存储和签审在 `backend/src/`，镜像启动与演示数据初始化位于 `backend/`。
本地开发可在 `backend/` 下安装 `requirements.txt`，设置 Compose 中的四个连接及认证变量并运行
`uvicorn src.main:app` 和 `python -m src.worker`。

停止栈用 `docker compose down`。项目采用 [MIT](LICENSE)。
