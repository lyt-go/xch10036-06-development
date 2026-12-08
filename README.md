# 桥梁健康监测智能分析系统

桥梁工程师、检测技师和结构分析师共同监测桥梁健康状态，采集传感器数据，AI模型分析结构损伤趋势后按规范生成评估报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/CompensationReviewView.vue 位移补偿复核工作台（/compensation）
│   ├── src/data/modules.ts              业务模块配置（含位移补偿复核）
│   ├── src/api/              统一请求封装（compensation.ts 为补偿复核 API）
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/compensation.py 位移补偿复核专用 API（材料核对/更正/报告资格/签发比较）
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   ├── app/services/compensation_review.py 同点同窗校验、补偿计算、更正轮次、签发资格
│   ├── app/store.py          SQLite 数据仓库与示例数据（支持测试隔离重置）
│   ├── scripts/run_compensation_scenario.py  W-3 场景重演与断言
│   └── tests/test_compensation_review.py     补偿复核链路回归测试
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 桥梁档案 | `bridge_register` | 桥梁档案 | 桥梁编号、桥梁名称、结构类型 |
| 传感器部署 | `sensor_deploy` | 传感器档案 | 传感器编号、传感器类型、安装位置 |
| 应变数据 | `strain_data` | 应变记录 | 记录编号、传感器编号、应变值 |
| 振动数据 | `vibration_data` | 振动记录 | 记录编号、传感器编号、振动频率 |
| 位移监测 | `displacement_data` | 位移记录 | 记录编号、传感器编号、水平位移 |
| 位移补偿复核 | `disp_comp_review` | 位移补偿复核 | 复核编号、测点编号、观测窗口、温度依据、补偿后变化量 |
| 温度更正 | `temp_correction` | 温度更正记录 | 更正编号、测点编号、更正后温度值、原温标、来源凭证 |
| 巡检任务 | `inspection_task` | 巡检任务 | 任务编号、对应桥梁、巡检类型 |
| 病害记录 | `defect_record` | 病害记录 | 病害编号、对应桥梁、病害类型 |
| 维修方案 | `repair_plan` | 维修方案 | 方案编号、对应病害、维修工艺 |
| 荷载试验 | `load_test` | 试验记录 | 试验编号、对应桥梁、试验类型 |
| 腐蚀监测 | `corrosion_monitor` | 腐蚀记录 | 记录编号、对应桥梁、检测部位 |
| 索力监测 | `cable_force` | 索力记录 | 记录编号、对应桥梁、拉索编号 |
| 温度监测 | `temperature_monitor` | 温度记录 | 记录编号、对应桥梁、测点位置 |
| 预应力监测 | `tendon_monitor` | 预应力记录 | 记录编号、对应桥梁、钢束编号 |
| 损伤预测 | `damage_predict` | 预测结果 | 预测编号、对应桥梁、预测模型 |
| 支座监测 | `bearing_monitor` | 支座记录 | 记录编号、对应桥梁、支座编号 |
| 风振监测 | `wind_monitor` | 风振记录 | 记录编号、对应桥梁、风速值 |
| 伸缩缝监测 | `expansion_joint` | 伸缩缝记录 | 记录编号、对应桥梁、缝编号 |
| 裂缝监测 | `crack_monitor` | 裂缝记录 | 记录编号、对应桥梁、裂缝位置 |
| AI模型配置 | `ai_model_config` | 模型配置 | 模型编号、模型名称、预测目标 |
| 报告生成 | `report_generate` | 评估报告 | 报告编号、对应桥梁、报告类型 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 位移补偿复核（同测点空气温度核对）

位移监测新增了“用同测点空气温度核对读数”的专用入口：前端导航「位移补偿复核」
（`/compensation`，对应 `CompensationReviewView.vue`），后端领域逻辑在
`app/services/compensation_review.py`，专用 API 在 `app/routers/compensation.py`
（路由先于通用 `/api/{module}/{entry_id}` 注册，避免两段路径被动态模块路由吞掉）。

### 业务不变量

1. 复核必须选择**同一测点**（`测点编号`）和**同一观测时间窗口**；范围核对同时校验
   桥梁、测点、时间窗口，跨桥温度（如长江公路大桥同一时刻记录 `TEMP-CHJ-T12`）与
   窗口外记录（如 `TEMP-W3-OUT`）一律拒绝参与计算，错误携带 `cross_bridge` /
   `point_mismatch` / `out_of_window` 原因码。
2. 一个复核束 = 同一轮锁定的基线/当前位移对 + 当时合法的温度依据。补偿口径：
   `补偿后变化 = (当前水平位移 − 基线水平位移) − k × (温度 − 基准温度)`，
   W-3 标定 `k=0.60mm/℃`、基准 `20℃`、关注阈值 `18mm`、告警 `25mm`。
3. 同一时段只允许补录**一笔有来源、附原温标**的温度更正（`temp_correction` 模块）；
   相同幂等键/自然键重复提交只返回同一笔（`duplicate=true`）。
4. 已正式受理的复核不可被后来的更正回写；更正与完整结果冲突时，只能用同一窗口位移束
   + 更正温度发起**新一轮完整复核**（旧轮置「已替代」并建立 `review_supersedes` 关联），
   绝不把前一轮位移与后一轮温度拼接混算。若更正恰好在复核请求返回前到达，完成在途
   复核时一次性吸收最新合法更正，报告看到的仍是一次完整复核，事件留痕
   `correction_merged_before_return`。
5. 复核通过 `补偿复核编号` 字段与 `report_to_comp_review` 跨模块引用关联到评估报告；
   报告审核入口 `GET /api/compensation/reports/{id}/material-check` 给出
   `latest_complete / basis_conflicted / superseded / review_incomplete / no_comp_review`
   资格结论；`GET /api/compensation/report-queue` 是报告待审清单，后续待审项始终
   解析到最新合法复核。签发后 `POST /api/compensation/reports/{id}/issue` 固化
   「第一次实际签发资格 + 待补责任」，`GET /api/compensation/compare` 输出两次签发的
   资格对比与责任承接。

### W-3 验收场景（21℃ → 18℃）

种子数据在 `seed.py` 中以 W-3 为案例：位移 `DISP-W3-B`（08:00，12.0mm）/
`DISP-W3-A`（12:00，30.0mm），同点两份不同来源温度 `TEMP-W3-T21`（自动站 21.0℃）
与 `TEMP-W3-T18`（人工标准温度计 18.0℃，附原温标与检定证书 CAL-2026-0881），
另备跨桥同时间记录与窗口外记录用于排除。

- 21℃ 复核 R1：原始变化 18.0mm，温度分量 +0.6mm，补偿后 **17.4mm（正常）**。
- 18℃ 更正后 R2：温度分量 −1.2mm，补偿后 **19.2mm（关注）**，判定翻转、冲突可解释。
- 第一份报告 `REPO-W3-01` 按流程实际发布：签发时点依据已正式收件的 R1 合法，
  但签发前 18℃ 更正已到达且冲突，资格判定为 `issued_with_conflict_duty`，
  承担待补责任；更正后新报告 `REPO-W3-02` 依据 R2 发布，资格
  `complete_qualification`，待补责任由新报告承接关闭。
- Act B 在隔离库重演“审核请求尚未返回时更正”，并三次尝试跨桥/窗口外材料均被排除。

一键重演（63 项断言，通过后退出码 0，结构化结果写入
`backend/runtime/w3_compensation_scenario_result.json`）：

```bash
make scenario            # 或 cd backend && .venv/bin/python scripts/run_compensation_scenario.py
```

回归测试（含范围拒绝、更正幂等/单笔限制、在途吸收、受理后冻结、报告待审清单与
签发比较、路由错误形状）：

```bash
make test-backend        # 或 cd backend && .venv/bin/python -m pytest tests/ -q
```

前端类型检查与构建：

```bash
make typecheck-frontend
make build-frontend
```

启动后端后可用 curl 快速核对：

```bash
curl 'http://127.0.0.1:8000/api/compensation/materials?point_code=W-3&window_start=2026-09-04%2008:00&window_end=2026-09-04%2018:00'
curl http://127.0.0.1:8000/api/compensation/points
curl http://127.0.0.1:8000/api/compensation/report-queue
```
