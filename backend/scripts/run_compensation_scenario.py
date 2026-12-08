#!/usr/bin/env python3
"""W-3 位移补偿复核场景重演与验收脚本（服务层全链路，确定性数据）。

对应任务叙事的两幕：

Act A（正式收件后更正冲突）：
  W-3 同测点同一窗口，按 21℃ 第一来源温度完成一次完整补偿复核 R1 并正式收件；
  复核结论落入评估报告待审清单；审批员确认签发前收到同点 18℃ 有来源更正（附原温标），
  与已受理完整结果冲突；报告审核入口可查到材料不可发布；第一次报告仍按指令实际发布，
  系统固化“第一次实际签发资格 + 待补责任”；随后用 18℃ 更正后的 R2 发新报告并比较；
  待审清单后续项改挂最新合法结果。

Act B（审核请求尚未返回时更正 + 跨桥排除）：
  独立隔离库中，W-3 两份不同来源温度记录（21℃ 自动站 / 18℃ 人工标准温度计附原温标）；
  在途复核请求选定 21℃ 后、返回前登记 18℃ 更正（重复提交只算一次）；
  用另一桥（长江公路大桥）同一时刻记录与窗口外记录各试一次，必须被范围核对排除；
  在途复核一次性产出可解释的完整复核，新报告资格完整。

运行：
    cd backend && .venv/bin/python scripts/run_compensation_scenario.py
退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# 必须在 import app.store 之前指定全新的临时数据库，保证重演不污染开发库
os.environ.setdefault(
    "WORKBENCH_DB",
    str(Path(tempfile.mkdtemp(prefix="w3_compensation_actA_")) / "workbench.sqlite3"),
)

from app.store import store  # noqa: E402
from app.services.compensation_review import (  # noqa: E402
    ScopeViolation,
    compensation_service as cs,
)
from app.services.report_generate import ReportGenerateService  # noqa: E402

POINT = "W-3"
BRIDGE = "珠江跨海大桥"
WIN_S = "2026-09-04 08:00"
WIN_E = "2026-09-04 18:00"
TEMP_21_NO = "TEMP-W3-T21"
TEMP_18_NO = "TEMP-W3-T18"
TEMP_CROSS_BRIDGE_NO = "TEMP-CHJ-T12"
TEMP_OUT_WINDOW_NO = "TEMP-W3-OUT"
DISP_B_NO = "DISP-W3-B"
DISP_A_NO = "DISP-W3-A"


class Reporter:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.step_no = 0

    def step(self, title: str, detail: str = "") -> None:
        self.step_no += 1
        print(f"\n[{self.step_no:02d}] {title}")
        if detail:
            for line in detail.splitlines():
                print(f"     {line}")

    def check(self, condition: bool, label: str, detail: str = "") -> bool:
        self.checks.append({"ok": bool(condition), "label": label, "detail": detail})
        mark = "PASS" if condition else "FAIL"
        print(f"     {mark}  {label}" + (f" —— {detail}" if detail and not condition else ""))
        if not condition and detail:
            print(f"          详情: {detail}")
        return condition

    def expect_scope_rejected(self, fn, expect_code: str, label: str) -> None:
        try:
            fn()
        except ScopeViolation as exc:
            codes = [r["code"] for r in exc.reasons]
            self.check(expect_code in codes, label, f"codes={codes} msg={exc}")
            return
        except Exception as exc:  # noqa: BLE001
            self.check(False, label, f"抛出了非预期异常 {type(exc).__name__}: {exc}")
            return
        self.check(False, label, "范围外记录竟被接受")

    @property
    def failures(self) -> list[dict]:
        return [c for c in self.checks if not c["ok"]]


def rid_of(module: str, field: str, value: str) -> int:
    row = store.find_by_field(module, field, value)
    assert row is not None, f"种子数据缺少 {module}.{field}={value}"
    return int(row["id"])


def run_act_a(rep: Reporter) -> dict:
    rep.step("Act A · 载入 W-3 同点同窗材料",
             f"测点 {POINT}（{BRIDGE}）窗口 {WIN_S} ~ {WIN_E}")
    materials = cs.screen_materials(POINT, WIN_S, WIN_E, BRIDGE)
    eligible_temps = {t["记录编号"]: t for t in materials["temperature_records"]}
    excluded_temps = {t["记录编号"]: t for t in materials["temperature_excluded"]}
    eligible_disps = {d["记录编号"]: d for d in materials["displacement_records"]}

    rep.check(TEMP_21_NO in eligible_temps, "21℃ 自动站记录同点同窗可用",
              str(eligible_temps.get(TEMP_21_NO)))
    rep.check(TEMP_18_NO in eligible_temps, "18℃ 人工来源记录同点同窗可用",
              str(eligible_temps.get(TEMP_18_NO)))
    rep.check(DISP_B_NO in eligible_disps and DISP_A_NO in eligible_disps,
              "窗口内基线/当前两条位移记录可用")
    cross = excluded_temps.get(TEMP_CROSS_BRIDGE_NO)
    rep.check(cross is not None and any(r["code"] == "cross_bridge" for r in cross["screen"]["reasons"]),
              "另一桥同时间记录被排除（cross_bridge）",
              json.dumps(cross["screen"]["reasons"], ensure_ascii=False) if cross else "未出现在排除视图")
    out = excluded_temps.get(TEMP_OUT_WINDOW_NO)
    rep.check(out is not None and any(r["code"] == "out_of_window" for r in out["screen"]["reasons"]),
              "W-3 窗口外温度记录被排除（out_of_window）",
              json.dumps(out["screen"]["reasons"], ensure_ascii=False) if out else "未出现在排除视图")

    t21 = rid_of("temperature_monitor", "记录编号", TEMP_21_NO)
    t18 = rid_of("temperature_monitor", "记录编号", TEMP_18_NO)
    d_b = rid_of("displacement_data", "记录编号", DISP_B_NO)
    d_a = rid_of("displacement_data", "记录编号", DISP_A_NO)

    rep.step("Act A · 按 21℃ 发起并正式受理一次完整补偿复核 R1")
    r1, created = cs.create_review({
        "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
        "bridge_name": BRIDGE, "temperature_record_id": t21,
        "displacement_record_ids": [d_b, d_a],
        "reviewer": "复核员·林岚", "idempotency_key": "actA-r1-21",
        "auto_complete": True,
    })
    res1 = r1["计算结果"]
    rep.check(created and r1["status"] == "已受理", "R1 已正式收件（已受理）", r1.get("复核编号"))
    rep.check(r1["温度依据"]["temperature_c"] == 21.0 and r1["温度依据"]["kind"] == "record",
              "R1 温度依据冻结为 21℃ 第一来源", json.dumps(r1["温度依据"], ensure_ascii=False))
    rep.check(res1["raw_change_mm"] == 18.0, "原始位移变化 30.0-12.0=18.0mm", str(res1))
    rep.check(res1["thermal_component_mm"] == 0.6, "21℃ 相对基准 20℃ 温度分量 +0.6mm", str(res1))
    rep.check(abs(res1["compensated_change_mm"] - 17.4) < 1e-9,
              "21℃ 补偿后变化 17.4mm", str(res1["compensated_change_mm"]))
    rep.check(res1["verdict"] == "正常", "R1 判定正常（17.4 < 关注阈值 18.0）", res1["verdict"])
    print(f"     复核编号={r1['复核编号']} 结论={r1['复核结论']}")

    r1_dup, created_dup = cs.create_review({
        "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
        "bridge_name": BRIDGE, "temperature_record_id": t21,
        "displacement_record_ids": [d_b, d_a],
        "reviewer": "复核员·林岚", "idempotency_key": "actA-r1-21",
        "auto_complete": True,
    })
    window_reviews = [r for r in cs.list_reviews(POINT)
                      if r["窗口开始"] == WIN_S and r["窗口结束"] == WIN_E]
    rep.check(not created_dup and r1_dup["id"] == r1["id"] and len(window_reviews) == 1,
              "同一复核重复提交只算一次", f"window_reviews={[r['复核编号'] for r in window_reviews]}")

    rep.step("Act A · R1 结论关联评估报告，落入报告待审清单")
    report_svc = ReportGenerateService()
    rep1 = cs.create_report_for_review(r1["id"], {
        "report_no": "REPO-W3-01", "compiler": "张丰龙", "report_date": "2026-09-04",
        "report_type": "位移温度补偿复核专项评估报告",
    })
    q0 = cs.create_report_for_review(r1["id"], {
        "report_no": "REPO-W3-Q0", "compiler": "吴工",
        "report_type": "月度安全简报（W-3 节）", "report_date": "2026-09-04",
    })
    for report in (rep1, q0):
        entry, msg = report_svc.run_action(report["id"], "提交审核")
        rep.check(entry is not None and entry["status"] == "待审核",
                  f"{report['报告编号']} 提交审核进入待审清单", msg)
    queue = cs.report_queue(BRIDGE)
    queue_nos = {q["报告编号"] for q in queue}
    rep.check({"REPO-W3-01", "REPO-W3-Q0"} <= queue_nos, "待审清单包含两份 W-3 报告", str(sorted(queue_nos)))

    rep.step("Act A · 更正抵达前，审核入口核对已选材料可发布")
    check_before = cs.material_check(rep1["id"])
    rep.check(check_before["publishable"] is True and check_before["state"] == "latest_complete",
              "更正前 REPO-W3-01 材料核对：可发布（最新完整复核）",
              json.dumps(check_before["reasons"], ensure_ascii=False))

    rep.step("Act A · 确认签发前收到同点 18℃ 更正（第二来源，附原温标）")
    correction_payload = {
        "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
        "bridge_name": BRIDGE, "corrected_temperature_c": 18.0, "scale": "℃",
        "original_scale": "摄氏温标（℃，分度值 0.2℃）",
        "source": "人工复核：标准玻璃液体温度计",
        "source_doc": "检定证书 CAL-2026-0881；现场复核单 HF-W3-20260904",
        "submitted_by": "刘技师",
        "target_temperature_record_id": t21,
        "correcting_temperature_record_id": t18,
        "idempotency_key": "actA-c1-18",
    }
    corr, corr_created = cs.submit_correction(correction_payload)
    rep.check(corr_created and corr["更正后温度值"] == 18.0
              and corr["原温标说明"] and "CAL-2026-0881" in corr["来源凭证"],
              "18℃ 更正正式受理且附原温标/来源凭证", corr.get("更正编号", ""))
    corr_dup, corr_created_dup = cs.submit_correction(dict(correction_payload))
    corr_count = [c for c in store.rows("temp_correction")
                  if c["测点编号"] == POINT and c["窗口开始"] == WIN_S]
    rep.check(not corr_created_dup and corr_dup["id"] == corr["id"] and len(corr_count) == 1,
              "更正重复提交只算一笔", f"corrections={[c['更正编号'] for c in corr_count]}")

    rep.step("Act A · 审核入口复查：已选材料与已受理完整结果冲突，不可发布")
    check_conflict = cs.material_check(rep1["id"])
    rep.check(check_conflict["publishable"] is False
              and check_conflict["state"] == "basis_conflicted",
              "REPO-W3-01 材料核对：basis_conflicted / 不可发布",
              " | ".join(check_conflict["reasons"]))
    q0_check = cs.material_check(q0["id"])
    rep.check(q0_check["publishable"] is False and q0_check["state"] == "basis_conflicted",
              "待审项 REPO-W3-Q0 同样查到冲突")
    r1_frozen = cs.get_review(r1["id"])
    rep.check(r1_frozen["温度依据"]["temperature_c"] == 21.0
              and abs(r1_frozen["计算结果"]["compensated_change_mm"] - 17.4) < 1e-9
              and r1_frozen["status"] == "已受理",
              "已受理 R1 束被冻结：仍为 21℃/17.4mm，未被更正回写（不混算）")

    rep.step("Act A · 按指令对第一次评估报告执行实际发布，并固化签发资格与待补责任")
    published, pub_msg = report_svc.run_action(rep1["id"], "审核发布")
    rep.check(published is not None and published["status"] == "已发布",
              "REPO-W3-01 第一次实际发布成功", pub_msg)
    assess1 = cs.record_issuance_assessment(rep1["id"], actor="审批员·周明")
    rep.check(assess1["qualification_code"] == "issued_with_conflict_duty",
              "第一次签发资格判定：时点有效但带待补责任", assess1["qualification_code"])
    rep.check(assess1["duty"] and assess1["duty"]["status"] == "待补"
              and "新一轮完整复核" in assess1["duty"]["responsibility"],
              "生成待补责任：以 18℃ 更正后复核补发新报告", json.dumps(assess1["duty"], ensure_ascii=False))

    rep.step("Act A · 用更正后的补偿结果发起第二轮完整复核 R2（同窗口位移束 + 18℃）")
    r2, r2_created = cs.create_corrected_round(r1["id"])
    res2 = r2["计算结果"]
    rep.check(r2_created and r2["status"] == "已受理" and r2["复核轮次"] == 2,
              "R2 已受理", r2.get("复核编号"))
    rep.check(r2["温度依据"]["kind"] == "correction"
              and r2["温度依据"]["temperature_c"] == 18.0
              and r2["温度依据"]["correction_id"] == corr["id"],
              "R2 温度依据为 18℃ 更正（含原温标谱系）", json.dumps(r2["温度依据"], ensure_ascii=False))
    rep.check(res2["thermal_component_mm"] == -1.2, "18℃ 相对基准温度分量 -1.2mm", str(res2))
    rep.check(abs(res2["compensated_change_mm"] - 19.2) < 1e-9,
              "18℃ 补偿后变化 19.2mm", str(res2["compensated_change_mm"]))
    rep.check(res2["verdict"] == "关注", "R2 判定升级为「关注」（19.2 ≥ 18.0）", res2["verdict"])
    r1_after = cs.get_review(r1["id"])
    rep.check(r1_after["status"] == "已替代"
              and r1_after["替代关系"]["superseded_by_review_id"] == r2["id"]
              and abs(r1_after["计算结果"]["compensated_change_mm"] - 17.4) < 1e-9,
              "R1 标记已替代但原计算结果保持 17.4mm 不变")
    r2_again, r2_created_again = cs.create_corrected_round(r1["id"])
    rep.check(not r2_created_again and r2_again["id"] == r2["id"],
              "重复发起新一轮只返回同一 R2")

    rep.step("Act A · 用更正后补偿结果发一份新报告 REPO-W3-02 并发布")
    rep2 = cs.create_report_for_review(r2["id"], {
        "report_no": "REPO-W3-02", "compiler": "张丰龙", "report_date": "2026-09-04",
        "report_type": "位移温度补偿复核更正后评估报告",
    })
    e2, m2 = report_svc.run_action(rep2["id"], "提交审核")
    rep.check(e2 and e2["status"] == "待审核", "REPO-W3-02 提交审核", m2)
    check_r2 = cs.material_check(rep2["id"])
    rep.check(check_r2["publishable"] is True and check_r2["state"] == "latest_complete",
              "新报告材料核对：依据最新合法 R2，可发布", " | ".join(check_r2["reasons"]))
    pub2, m2b = report_svc.run_action(rep2["id"], "审核发布")
    rep.check(pub2 and pub2["status"] == "已发布", "REPO-W3-02 实际发布", m2b)
    assess2 = cs.record_issuance_assessment(rep2["id"], actor="审批员·周明")
    rep.check(assess2["qualification_code"] == "complete_qualification",
              "新报告签发资格完整（最新合法结果）", assess2["qualification_code"])

    rep.step("Act A · 后续待审项 REPO-W3-Q0 继续能找到最新合法结果")
    q_latest = cs.material_check(q0["id"])
    latest_no = (q_latest.get("eligibility") or {}).get("latest_legal_review", {}).get("复核编号")
    rep.check(q_latest["publishable"] is False and q_latest["state"] == "superseded"
              and latest_no == r2["复核编号"],
              "Q0 旧挂 R1 被提示替代，并解析到最新合法 R2", f"latest={latest_no}")
    relink = cs.relink_report(q0["id"], r2["id"])
    rep.check(relink["publishable"] is True and relink["state"] == "latest_complete",
              "Q0 改挂 R2 后材料核对可发布，仍留在待审清单")
    queue_after = {q["报告编号"]: q for q in cs.report_queue(BRIDGE)}
    rep.check("REPO-W3-Q0" in queue_after and queue_after["REPO-W3-Q0"]["publishable"] is True,
              "待审清单中后续项保持最新合法资格")

    rep.step("Act A · 比较第一次实际签发资格与待补责任")
    comparison = cs.compare_issuances(rep1["id"], rep2["id"])
    delta = comparison["delta"]
    rep.check(delta and delta["temperature_delta_c"] == -3.0
              and abs(delta["compensated_change_delta_mm"] - 1.8) < 1e-9
              and delta["verdict_changed"] is True,
              "21→18℃ 使补偿后变化 +1.8mm，结论 正常→关注，冲突可解释",
              json.dumps(delta, ensure_ascii=False))
    first_side = comparison["first_issuance"]
    second_side = comparison["corrected_issuance"]
    rep.check(first_side["issuance_qualification_code"] == "issued_with_conflict_duty"
              and first_side["supplement_duty"]["status"] == "待补",
              "第一次实际签发资格=时点有效+待补责任", first_side["issuance_qualification_code"])
    rep.check(second_side["issuance_qualification_code"] == "complete_qualification"
              and second_side["temperature_c"] == 18.0,
              "新报告资格=完整，依据 18℃ 更正", second_side["issuance_qualification_code"])
    print("     比较结论：" + comparison["conclusion"])

    closed = cs.close_supplement_duty(rep1["id"], rep2["id"])
    rep.check(closed["duty"]["status"] == "已由新报告承接补正"
              and closed["duty"]["closed_by_report_no"] == "REPO-W3-02",
              "第一次报告待补责任由 REPO-W3-02 承接关闭")

    return comparison


def run_act_b(rep: Reporter) -> dict:
    rep.step("Act B · 切换到隔离状态，重演「审核请求尚未返回时 21 更正为 18」")
    act_b_db = Path(tempfile.mkdtemp(prefix="w3_compensation_actB_")) / "workbench.sqlite3"
    store.reset_database(act_b_db)
    rep.check(store.module_names().__len__() == 22, "隔离库重新播种 22 个模块")

    materials = cs.screen_materials(POINT, WIN_S, WIN_E, BRIDGE)
    eligible = {t["记录编号"]: t for t in materials["temperature_records"]}
    excluded = {t["记录编号"]: t for t in materials["temperature_excluded"]}
    rep.check(TEMP_21_NO in eligible and TEMP_18_NO in eligible,
              "W-3 同点两份不同来源温度记录均在窗口内")
    rep.check(TEMP_CROSS_BRIDGE_NO in excluded, "另一桥同时间记录在排除视图中")

    t21 = rid_of("temperature_monitor", "记录编号", TEMP_21_NO)
    t18 = rid_of("temperature_monitor", "记录编号", TEMP_18_NO)
    t_cross = rid_of("temperature_monitor", "记录编号", TEMP_CROSS_BRIDGE_NO)
    t_out = rid_of("temperature_monitor", "记录编号", TEMP_OUT_WINDOW_NO)
    d_b = rid_of("displacement_data", "记录编号", DISP_B_NO)
    d_a = rid_of("displacement_data", "记录编号", DISP_A_NO)

    rep.step("Act B · 创建在途复核请求（选定 21℃，请求尚未返回）")
    rq, created = cs.create_review({
        "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
        "bridge_name": BRIDGE, "temperature_record_id": t21,
        "displacement_record_ids": [d_b, d_a],
        "reviewer": "复核员·林岚", "idempotency_key": "actB-rq-21",
        "auto_complete": False,
    })
    rep.check(created and rq["status"] == "复核中" and rq["计算结果"] is None,
              "复核请求处于「复核中」，尚无返回结果")

    rep.step("Act B · 请求未返回期间登记 18℃ 更正（不同来源、附原温标）")
    c_payload = {
        "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
        "bridge_name": BRIDGE, "corrected_temperature_c": 18.0,
        "original_scale": "摄氏温标（℃，分度值 0.2℃）",
        "source": "人工复核：标准玻璃液体温度计",
        "source_doc": "检定证书 CAL-2026-0881；现场复核单 HF-W3-20260904",
        "submitted_by": "刘技师",
        "target_temperature_record_id": t21,
        "correcting_temperature_record_id": t18,
        "idempotency_key": "actB-c1-18",
    }
    corr, c_created = cs.submit_correction(c_payload)
    corr_dup, c_dup = cs.submit_correction(dict(c_payload))
    rep.check(c_created and corr["更正后温度值"] == 18.0, "在途期间更正受理")
    rep.check(not c_dup and corr_dup["id"] == corr["id"], "更正重复提交只算一次")

    rep.step("Act B · 用另一桥同时间记录与窗口外记录试一次排除")
    rep.expect_scope_rejected(
        lambda: cs.create_review({
            "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
            "bridge_name": BRIDGE, "temperature_record_id": t_cross,
            "displacement_record_ids": [d_b, d_a],
            "idempotency_key": "actB-bad-cross", "auto_complete": False}),
        "cross_bridge", "跨桥同时间温度不得作为 W-3 复核依据")
    rep.expect_scope_rejected(
        lambda: cs.create_review({
            "point_code": POINT, "window_start": WIN_S, "window_end": WIN_E,
            "bridge_name": BRIDGE, "temperature_record_id": t_out,
            "displacement_record_ids": [d_b, d_a],
            "idempotency_key": "actB-bad-window", "auto_complete": False}),
        "out_of_window", "窗口外 W-3 温度不得参与")
    rep.expect_scope_rejected(
        lambda: cs.submit_correction({
            **c_payload, "idempotency_key": "actB-bad-correction-cross",
            "correcting_temperature_record_id": t_cross}),
        "cross_bridge", "更正来源引用另一桥记录同样被排除")
    sept_reviews = [r for r in cs.list_reviews(POINT)
                    if r["窗口开始"] == WIN_S and r["窗口结束"] == WIN_E]
    rep.check(len(sept_reviews) == 1 and sept_reviews[0]["id"] == rq["id"],
              "被拒绝的选择没有产生任何复核记录")

    rep.step("Act B · 在途复核返回：一次性产出吸收 18℃ 更正的完整复核（可解释）")
    rb = cs.complete_review(rq["id"])
    res = rb["计算结果"]
    basis = rb["温度依据"]
    rep.check(rb["status"] == "已受理", "复核正式受理")
    rep.check(basis["kind"] == "correction" and basis["temperature_c"] == 18.0
              and basis["correction_id"] == corr["id"],
              "完成时采用最新合法 18℃ 更正作为温度依据")
    rep.check(basis["requested_temperature_record_id"] == t21
              and basis["target_temperature_record_no"] == TEMP_21_NO
              and basis["temperature_record_no"] == TEMP_18_NO,
              "谱系完整：请求所选 21℃ 记录与更正来源 18℃ 记录均可追溯")
    rep.check(rb["选择"]["displacement_record_ids"] == [d_b, d_a],
              "位移束锁定为本轮同窗口 [DISP-W3-B, DISP-W3-A]，未与其他轮次混算")
    rep.check(abs(res["compensated_change_mm"] - 19.2) < 1e-9 and res["verdict"] == "关注",
              "复核结果 19.2mm / 关注，与 18℃ 口径一致", json.dumps(res, ensure_ascii=False))
    elig = cs.review_publishability(rb["id"])
    rep.check(elig["publishable"] is True and elig["state"] == "latest_complete",
              "该复核是当前窗口最新合法完整结果")
    merged_events = [e["type"] for e in rb["事件"]]
    rep.check("correction_merged_before_return" in merged_events,
              "事件留痕：更正于返回前并入本轮完整复核")

    rep.step("Act B · 用该复核生成新报告并核对资格（审核入口闭环）")
    report_svc = ReportGenerateService()
    rep_b = cs.create_report_for_review(rb["id"], {
        "report_no": "REPO-W3-B1", "compiler": "张丰龙", "report_date": "2026-09-04",
    })
    e, m = report_svc.run_action(rep_b["id"], "提交审核")
    rep.check(e and e["status"] == "待审核", "REPO-W3-B1 进入待审清单", m)
    chk = cs.material_check(rep_b["id"])
    rep.check(chk["publishable"] is True, "新报告材料核对可发布")
    pub, m2 = report_svc.run_action(rep_b["id"], "审核发布")
    rep.check(pub and pub["status"] == "已发布", "REPO-W3-B1 签发发布", m2)
    assess_b = cs.record_issuance_assessment(rep_b["id"], actor="审批员·周明")
    rep.check(assess_b["qualification_code"] == "complete_qualification",
              "Act B 新报告签发资格完整")

    return {"review_no": rb["复核编号"], "report_no": "REPO-W3-B1",
            "compensated_mm": res["compensated_change_mm"], "verdict": res["verdict"]}


def main() -> int:
    rep = Reporter()
    print("=" * 78)
    print("W-3 位移补偿复核 · 场景重演（同测点 / 同窗口 / 跨桥与窗外排除 / 更正幂等）")
    print("=" * 78)
    comparison = run_act_a(rep)
    act_b_summary = run_act_b(rep)

    print("\n" + "=" * 78)
    print(f"断言合计 {len(rep.checks)} 项，通过 {len(rep.checks) - len(rep.failures)} 项，"
          f"失败 {len(rep.failures)} 项")
    if rep.failures:
        print("\n失败项：")
        for c in rep.failures:
            print(f"  - {c['label']} :: {c['detail']}")

    result_path = BACKEND_DIR / "runtime" / "w3_compensation_scenario_result.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps({
        "total": len(rep.checks),
        "passed": len(rep.checks) - len(rep.failures),
        "failed": len(rep.failures),
        "checks": rep.checks,
        "act_a_comparison": comparison,
        "act_b": act_b_summary,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结构化结果已写入：{result_path}")
    print("=" * 78)
    return 1 if rep.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
