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

数据导入按内容哈希去重。CSV 须包含下列字段和唯一的 `case_id`。
`cohort` 接受 `history`（参考或训练）和 `candidate`（待计算）。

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
