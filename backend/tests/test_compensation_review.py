"""位移补偿复核链路测试：同测点/同窗口范围约束、更正幂等与单笔限制、
在途更正吸收、受理后不可回写、更正后新一轮、报告待审清单资格核对与签发比较。

运行：
    cd backend && .venv/bin/python -m pytest tests/test_compensation_review.py -q
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# 独立进程运行时使用全新库；会话内与其他测试共进程时由 reset_store 夹具逐用例重置。
os.environ.setdefault(
    "WORKBENCH_DB",
    os.path.join(tempfile.mkdtemp(prefix="test_comp_db_"), "workbench.sqlite3"),
)

import pytest
from fastapi.responses import JSONResponse

from app.store import store
from app.services.compensation_review import (
    CompensationError,
    CorrectionLimit,
    ScopeViolation,
    compensation_service as cs,
)
from app.services.report_generate import ReportGenerateService
from app.routers import compensation as comp_router
from app.routers.compensation import CorrectionPayload, ReviewRequestPayload

POINT = "W-3"
BRIDGE = "珠江跨海大桥"
WIN_S = "2026-09-04 08:00"
WIN_E = "2026-09-04 18:00"


@pytest.fixture(autouse=True)
def reset_store(tmp_path):
    """每个用例从种子数据开始，保证场景之间互不污染。"""
    store.reset_database(tmp_path / "compensation.sqlite3")
    yield


def _id(module: str, field: str, value: str) -> int:
    row = store.find_by_field(module, field, value)
    assert row is not None, f"缺少种子 {module}.{field}={value}"
    return int(row["id"])


def _temp_id(no: str) -> int:
    return _id("temperature_monitor", "记录编号", no)


def _disp_ids() -> list[int]:
    return [_id("displacement_data", "记录编号", "DISP-W3-B"),
            _id("displacement_data", "记录编号", "DISP-W3-A")]


def _review_payload(**overrides) -> dict:
    payload = {
        "point_code": POINT,
        "window_start": WIN_S,
        "window_end": WIN_E,
        "bridge_name": BRIDGE,
        "temperature_record_id": _temp_id("TEMP-W3-T21"),
        "displacement_record_ids": _disp_ids(),
        "reviewer": "复核员·林岚",
        "idempotency_key": "test-r1-21",
        "auto_complete": True,
    }
    payload.update(overrides)
    return payload


def _correction_payload(**overrides) -> dict:
    payload = {
        "point_code": POINT,
        "window_start": WIN_S,
        "window_end": WIN_E,
        "bridge_name": BRIDGE,
        "corrected_temperature_c": 18.0,
        "scale": "℃",
        "original_scale": "摄氏温标（℃，分度值 0.2℃）",
        "source": "人工复核：标准玻璃液体温度计",
        "source_doc": "检定证书 CAL-2026-0881；现场复核单 HF-W3-20260904",
        "submitted_by": "刘技师",
        "target_temperature_record_id": _temp_id("TEMP-W3-T21"),
        "correcting_temperature_record_id": _temp_id("TEMP-W3-T18"),
        "idempotency_key": "test-c1-18",
    }
    payload.update(overrides)
    return payload


class TestScopeGuards:
    """同测点、同桥、同窗口是计算的硬约束。"""

    def test_materials_screening_lists_eligible_and_excluded(self):
        materials = cs.screen_materials(POINT, WIN_S, WIN_E, BRIDGE)
        eligible_temps = {t["记录编号"] for t in materials["temperature_records"]}
        excluded = {t["记录编号"]: t for t in materials["temperature_excluded"]}
        eligible_disps = {d["记录编号"] for d in materials["displacement_records"]}

        assert {"TEMP-W3-T21", "TEMP-W3-T18"} <= eligible_temps
        assert {"DISP-W3-B", "DISP-W3-A"} <= eligible_disps

        cross = excluded["TEMP-CHJ-T12"]["screen"]["reasons"]
        assert any(r["code"] == "cross_bridge" for r in cross)
        out = excluded["TEMP-W3-OUT"]["screen"]["reasons"]
        assert any(r["code"] == "out_of_window" for r in out)

    def test_cross_bridge_temperature_rejected_for_review(self):
        with pytest.raises(ScopeViolation) as exc:
            cs.create_review(_review_payload(
                temperature_record_id=_temp_id("TEMP-CHJ-T12"),
                idempotency_key="bad-cross-review", auto_complete=False))
        codes = [r["code"] for r in exc.value.reasons]
        assert "cross_bridge" in codes
        # 被拒绝后不得留下复核记录
        assert not [r for r in cs.list_reviews(POINT)
                    if r["窗口开始"] == WIN_S and r["窗口结束"] == WIN_E]

    def test_out_of_window_temperature_rejected(self):
        with pytest.raises(ScopeViolation) as exc:
            cs.create_review(_review_payload(
                temperature_record_id=_temp_id("TEMP-W3-OUT"),
                idempotency_key="bad-window-review", auto_complete=False))
        assert "out_of_window" in [r["code"] for r in exc.value.reasons]

    def test_correction_source_cross_bridge_rejected(self):
        with pytest.raises(ScopeViolation) as exc:
            cs.submit_correction(_correction_payload(
                idempotency_key="bad-corr-cross",
                correcting_temperature_record_id=_temp_id("TEMP-CHJ-T12")))
        assert "cross_bridge" in [r["code"] for r in exc.value.reasons]


class TestCorrectionRules:
    """更正幂等与同一时段单笔限制。"""

    def test_duplicate_correction_counts_once(self):
        first, created = cs.submit_correction(_correction_payload())
        assert created and first["更正后温度值"] == 18.0
        second, created_again = cs.submit_correction(_correction_payload())
        assert not created_again and second["id"] == first["id"]
        scope_rows = [c for c in store.rows("temp_correction")
                     if c["测点编号"] == POINT and c["窗口开始"] == WIN_S]
        assert len(scope_rows) == 1

    def test_second_distinct_correction_same_window_rejected(self):
        cs.submit_correction(_correction_payload())
        with pytest.raises(CorrectionLimit):
            cs.submit_correction(_correction_payload(
                idempotency_key="test-c2-17", corrected_temperature_c=17.0,
                source="另一来源", source_doc="另一份证书"))

    def test_correction_requires_source_and_scale_lineage(self):
        # 不引用任何带来源的温度记录、且未填来源时必须拒绝
        with pytest.raises(CompensationError):
            cs.submit_correction(_correction_payload(
                idempotency_key="no-source", source="", original_scale="",
                correcting_temperature_record_id=None))
        # 引用带完整来源/原温标的第二来源记录时，谱系自动继承，更正合法
        corr, created = cs.submit_correction(_correction_payload(
            idempotency_key="lineage-inherited", source="", original_scale=""))
        assert created and corr["更正来源"] == "人工复核：标准玻璃液体温度计"
        assert "CAL-2026-0881" in corr["来源凭证"]


class TestReviewLifecycle:
    """复核计算口径、在途吸收与受理后冻结。"""

    def test_r1_at_21_computes_17_4_normal(self):
        r1, created = cs.create_review(_review_payload())
        assert created and r1["status"] == "已受理"
        result = r1["计算结果"]
        assert result["raw_change_mm"] == 18.0
        assert result["thermal_component_mm"] == 0.6
        assert result["compensated_change_mm"] == pytest.approx(17.4)
        assert result["verdict"] == "正常"
        assert result["verdict_code"] == "normal"
        assert r1["温度依据"]["temperature_c"] == 21.0

    def test_duplicate_review_key_returns_same_row(self):
        r1, _ = cs.create_review(_review_payload())
        r1_again, created = cs.create_review(_review_payload())
        assert not created and r1_again["id"] == r1["id"]
        rows = [r for r in cs.list_reviews(POINT)
                if r["窗口开始"] == WIN_S and r["窗口结束"] == WIN_E]
        assert len(rows) == 1

    def test_inflight_correction_merged_at_completion(self):
        rq, created = cs.create_review(_review_payload(
            idempotency_key="inflight-rq", auto_complete=False))
        assert created and rq["status"] == "复核中" and rq["计算结果"] is None

        corr, _ = cs.submit_correction(_correction_payload(idempotency_key="inflight-c"))
        rb = cs.complete_review(rq["id"])
        assert rb["status"] == "已受理"
        basis = rb["温度依据"]
        assert basis["kind"] == "correction"
        assert basis["temperature_c"] == 18.0
        assert basis["correction_id"] == corr["id"]
        assert basis["requested_temperature_record_id"] == _temp_id("TEMP-W3-T21")
        # 位移束仍是请求锁定的同窗口一对，未发生跨轮混算
        assert rb["选择"]["displacement_record_ids"] == _disp_ids()
        assert rb["计算结果"]["compensated_change_mm"] == pytest.approx(19.2)
        assert rb["计算结果"]["verdict"] == "关注"
        assert cs.review_publishability(rb["id"])["publishable"] is True

    def test_accepted_review_frozen_then_new_round_conflict(self):
        r1, _ = cs.create_review(_review_payload())
        cs.submit_correction(_correction_payload())

        # 审核入口立刻发现冲突
        eligibility = cs.review_publishability(r1["id"])
        assert eligibility["publishable"] is False
        assert eligibility["state"] == "basis_conflicted"
        assert eligibility["conflicting_correction"]["更正后温度值"] == 18.0

        # 已受理 R1 不被更正回写
        frozen = cs.get_review(r1["id"])
        assert frozen["温度依据"]["temperature_c"] == 21.0
        assert frozen["计算结果"]["compensated_change_mm"] == pytest.approx(17.4)
        assert frozen["status"] == "已受理"

        # 新一轮完整复核消化更正
        r2, created = cs.create_corrected_round(r1["id"])
        assert created and r2["复核轮次"] == 2
        assert r2["计算结果"]["compensated_change_mm"] == pytest.approx(19.2)
        assert r2["计算结果"]["verdict"] == "关注"
        r1_after = cs.get_review(r1["id"])
        assert r1_after["status"] == "已替代"
        assert r1_after["替代关系"]["superseded_by_review_id"] == r2["id"]
        assert cs.review_publishability(r2["id"])["state"] == "latest_complete"

        # 重复发起新一轮幂等
        r2_again, created_again = cs.create_corrected_round(r1["id"])
        assert not created_again and r2_again["id"] == r2["id"]


class TestReportReviewEntry:
    """复核结论关联报告待审清单、签发资格与责任比较。"""

    def _publish_report(self, report_id: int, action: str) -> dict:
        svc = ReportGenerateService()
        entry, msg = svc.run_action(report_id, action)
        assert entry is not None, msg
        return entry

    def test_full_act_a_issuance_comparison_and_duty(self):
        r1, _ = cs.create_review(_review_payload())
        rep1 = cs.create_report_for_review(r1["id"], {
            "report_no": "REPO-W3-01", "compiler": "张丰龙"})
        q0 = cs.create_report_for_review(r1["id"], {
            "report_no": "REPO-W3-Q0", "report_type": "月度简报"})
        self._publish_report(rep1["id"], "提交审核")
        self._publish_report(q0["id"], "提交审核")

        # 更正前可发布
        assert cs.material_check(rep1["id"])["publishable"] is True

        cs.submit_correction(_correction_payload())
        conflict = cs.material_check(rep1["id"])
        assert conflict["publishable"] is False and conflict["state"] == "basis_conflicted"

        # 第一次报告按指令实际发布，记录带待补责任的签发资格
        self._publish_report(rep1["id"], "审核发布")
        assess1 = cs.record_issuance_assessment(rep1["id"], actor="审批员·周明")
        assert assess1["qualification_code"] == "issued_with_conflict_duty"
        assert assess1["duty"]["status"] == "待补"

        # 更正后 R2 + 新报告
        r2, _ = cs.create_corrected_round(r1["id"])
        rep2 = cs.create_report_for_review(r2["id"], {"report_no": "REPO-W3-02"})
        self._publish_report(rep2["id"], "提交审核")
        assert cs.material_check(rep2["id"])["publishable"] is True
        self._publish_report(rep2["id"], "审核发布")
        assess2 = cs.record_issuance_assessment(rep2["id"])
        assert assess2["qualification_code"] == "complete_qualification"
        assert store.find("report_generate", rep2["id"])["评估等级"].startswith("C级")

        # 后续待审项 Q0 找到最新合法 R2，改挂后可发布
        q_check = cs.material_check(q0["id"])
        assert q_check["state"] == "superseded"
        assert q_check["eligibility"]["latest_legal_review"]["复核编号"] == r2["复核编号"]
        relinked = cs.relink_report(q0["id"], r2["id"])
        assert relinked["publishable"] is True

        queue = cs.report_queue(BRIDGE)
        q_row = next(q for q in queue if q["报告编号"] == "REPO-W3-Q0")
        assert q_row["publishable"] is True and q_row["latest_legal_review_no"] == r2["复核编号"]

        # 比较与责任关闭
        comparison = cs.compare_issuances(rep1["id"], rep2["id"])
        delta = comparison["delta"]
        assert delta["temperature_delta_c"] == -3.0
        assert delta["compensated_change_delta_mm"] == pytest.approx(1.8)
        assert delta["verdict_changed"] is True
        assert comparison["first_issuance"]["issuance_qualification_code"] == "issued_with_conflict_duty"
        assert comparison["corrected_issuance"]["temperature_c"] == 18.0

        closed = cs.close_supplement_duty(rep1["id"], rep2["id"])
        assert closed["duty"]["status"] == "已由新报告承接补正"
        assert closed["duty"]["closed_by_report_no"] == "REPO-W3-02"

    def test_report_without_review_flagged(self):
        # 种子里的待审核报告 REPO-002 未关联补偿复核
        check = cs.material_check(2)
        assert check["linked"] is False and check["state"] == "no_comp_review"


class TestRouterGlue:
    """直接调用路由函数，验证入参模型与错误响应形状（HTTP 层由 live smoke 覆盖）。"""

    def test_points_endpoint(self):
        result = comp_router.list_points()
        codes = {p["point_code"] for p in result["points"]}
        assert "W-3" in codes

    def test_create_review_endpoint_scope_error_shape(self):
        payload = ReviewRequestPayload(
            point_code=POINT, window_start=WIN_S, window_end=WIN_E, bridge_name=BRIDGE,
            temperature_record_id=_temp_id("TEMP-CHJ-T12"),
            displacement_record_ids=_disp_ids(), idempotency_key="router-bad")
        response = comp_router.create_review(payload)
        assert isinstance(response, JSONResponse)
        assert response.status_code == 400
        body = json.loads(response.body)
        assert body["ok"] is False and body["code"] == "scope_violation"
        assert any(r["code"] == "cross_bridge" for r in body["reasons"])

    def test_correction_and_queue_endpoints(self):
        payload = CorrectionPayload(
            point_code=POINT, window_start=WIN_S, window_end=WIN_E, bridge_name=BRIDGE,
            corrected_temperature_c=18.0,
            original_scale="摄氏温标（℃）",
            source="人工复核：标准玻璃液体温度计", source_doc="CAL-2026-0881",
            target_temperature_record_id=_temp_id("TEMP-W3-T21"),
            correcting_temperature_record_id=_temp_id("TEMP-W3-T18"),
            idempotency_key="router-corr")
        result = comp_router.submit_correction(payload)
        assert result["ok"] is True and result["correction"]["更正后温度值"] == 18.0

        queue = comp_router.report_queue(None)
        assert "items" in queue and queue["total"] >= 1  # 种子 REPO-002 待审核
