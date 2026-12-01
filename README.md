# 惰光 · 社区黑白暗房红灯滤色片换档复照

青迳社区暗房由三个志愿值班员轮换黑白课。红灯滤色片换装时，肉眼亮度不能说明不同相纸的感光变化。旧流程偶尔拿错相纸批次，把未曝光条与实物混记，或在旧序号已经变更时继续签原任务。本服务跟踪灯框与序号、传感器剂量、同批次对照纸条和换档签单。数据与阈值均为合成课堂模拟。

| 角色 | 职责 |
|---|---|
| operator | 开复照、录三通道、提交估计及独立实纸执据 |
| admin | 录参考照度和签物理换档 |
| viewer | 查设备、相纸、模型及换档证 |

1. 09:00 查 `RED-HALL` 当前装片 `R-OLD`。
2. 09:03 核 `R-NEW` 适配矩形框，与相纸批 `RC-J08` 同次测试。
3. 09:10 抄传感器三通道和试照分钟数。
4. 09:15 模型给出相纸增雾预测。漏蓝高则提示保持旧片。
5. 09:25 修正后复测，另留未照纸条和同批曝光纸条。
6. 09:35 核实物差值 0.013 与候选装片序号。
7. 09:40 主管用现场定位签交换序号。

## 启动

```sh
cp .env.example .env
docker compose config --quiet
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
```

查 `docker compose port gateway 80`、`GET /health`、`GET /openapi.json`。 `POST /auth/login` 接收 `username`、`password` 返回 Bearer Token。演示账号 `admin`、`operator`、`viewer` 的密码依次为 `admin-wangxu-demo`、`operator-wangxu-demo`、`viewer-wangxu-demo`。

读 `GET /darkrooms/RED-HALL`。 用 `POST /filter-trials` 开案，在试验子路径 `/photometer`、`/fog-model`、`/paper-exposure` 和 `/replacement` 依次提交，或读取 `GET /jobs/{id}`、`GET /filter-trials/{code}`。

| 技术 | 用途 |
|---|---|
| Python 3.12 / FastAPI | 资产、相纸和换装接口 |
| NumPy / scikit-learn | 主成分和岭回归 |
| PostgreSQL | 独立读数、纸片与实物签 |
| Redis / Nginx | worker 心跳、网关 |
| Docker Compose | 五服务 |

`.env.example` 提供三端口、数据库、JWT 和 seed 配置。初次可覆写 `DEMO_ADMIN_PASSWORD`、`DEMO_OPERATOR_PASSWORD`、`DEMO_VIEWER_PASSWORD`，关闭 demo 用 `SEED_DEMO=false`。本机进入 `backend/` 安装依赖，设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`PROJECT_ID` 后运行 `uvicorn main:app` 和 `python -m core.queue_worker`。

模型只用同相纸类历史，将通道读数乘试照时间。标准化剂量后按版本所选方法拟合增雾：`principal_component` 取两主成分，`direct_dose` 直接对三通道剂量做岭回归；两者记录残差与参考摘要。释放规则审查预测加均方根误差、同批相纸实测和物理序号。 `PaperClass` 见 `backend/domain/contracts.py`、迁移 010。MIT License，见 [LICENSE](LICENSE)。

## 模型版本与盲测

增雾模型按纸类分别版本化（迁移 030）。每个纸类同一时刻只有一个 `enabled` 版本；seed 中 `pcr-2pc`（主成分）已启用，`dose-direct`（直接三色剂量）为 `draft` 候选。

1. `POST /model-versions` 用 `admin` 登记候选（`paper_class`、`label`、`method`）。
2. `POST /blind-tests` 按纸类开盲测单，一次定下 `baseline_version`、`candidate_version`、训练样 `training_refs`（省略则取该纸类除留验条外的全部参考）和 `strips` 留验纸条。留验条不得落在参考池或训练样内，且每张纸片全局唯一。
3. 两版必须先用 `POST /blind-tests/{code}/predictions/{version_id}` 各交齐预测；预测只读留验条的三色剂量，不读其实测增雾。重复提交同一版本幂等返回原预测，不重复计分。
4. 交齐后 `POST /blind-tests/{code}/reveal` 一次性提交每张留验条的 `measured_fog`，记录两版漏判/误拦计数并封存（`revealed`）。已揭晓的单重复揭晓返回留底结果，不重算。
5. 仅当候选漏判的超雾纸条更少、且误拦的合格纸条不多于对照版时，`POST /blind-tests/{code}/activate` 才把候选启用、旧对照版转 `retired`；重复启用同一单幂等。办单时若对照版已换，启用退回 409，需 `POST /blind-tests/{code}/void` 后重测。
6. 启用后新排队的预测用当时启用版本；`POST /filter-trials/{code}/fog-model` 把模型版本与训练摘要写进 job 负载和 `prediction_dispatches`，worker 与签单始终用接单时钉住的版本，即便之后又发生换型。

