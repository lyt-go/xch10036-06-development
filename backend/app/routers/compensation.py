"""位移补偿复核 API：同测点/同窗口材料核对、复核受理、温度更正、报告审核入口。

路由前缀 /api/compensation 与通用资源路由 /api/{module}/{entry_id} 存在两段路径
重叠，因此本路由在 routers 汇总中先于 resource 注册，具体路径优先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.services.compensation_review import (
    CompensationError,
    compensation_service,
)

router = APIRouter(prefix="/api/compensation", tags=["位移补偿复核"])


class ReviewRequestPayload(BaseModel):
    point_code: str
    window_start: str
    window_end: str
    bridge_name: str | None = None
    temperature_record_id: int | None = None
    displacement_record_ids: list[int] | None = None
    reviewer: str | None = "复核员"
    idempotency_key: str | None = None
    auto_complete: bool = True
    origin: str | None = None


class CorrectionPayload(BaseModel):
    point_code: str
    window_start: str
    window_end: str
    bridge_name: str | None = None
    corrected_temperature_c: float | str
    scale: str | None = "℃"
    original_scale: str | None = None
    source: str | None = None
    source_doc: str | None = None
    submitted_by: str | None = "复核员"
    target_temperature_record_id: int | None = None
    correcting_temperature_record_id: int | None = None
    target_temperature_record_no: str | None = None
    correcting_temperature_record_no: str | None = None
    original_temperature_c: float | None = None
    idempotency_key: str | None = None
    remark: str | None = None


class ReportForReviewPayload(BaseModel):
    report_no: str | None = None
    report_type: str | None = None
    compiler: str | None = None
    report_date: str | None = None


class RelinkPayload(BaseModel):
    review_id: int


class IssuePayload(BaseModel):
    actor: str | None = "审批员"


def _error_response(exc: CompensationError) -> JSONResponse:
    content: dict[str, Any] = {"ok": False, "code": exc.code, "message": str(exc)}
    reasons = getattr(exc, "reasons", None)
    if reasons:
        content["reasons"] = reasons
    return JSONResponse(status_code=exc.status_code, content=content)


@router.get("/points")
def list_points() -> dict[str, Any]:
    """可做补偿复核的测点清单（含标定系数）。"""
    return {"ok": True, "points": compensation_service.list_points()}


@router.get("/materials")
def screen_materials(
    point_code: str = Query(...),
    window_start: str = Query(...),
    window_end: str = Query(...),
    bridge_name: str | None = Query(default=None),
) -> dict[str, Any]:
    """加载某测点某窗口的位移/温度材料，并列出被范围核对排除的记录及原因。"""
    try:
        return {"ok": True, "materials": compensation_service.screen_materials(
            point_code, window_start, window_end, bridge_name)}
    except CompensationError as exc:
        return _error_response(exc)


@router.get("/reviews")
def list_reviews(
    point_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    rows = compensation_service.list_reviews(point_code=point_code, status=status)
    return {"ok": True, "items": rows, "total": len(rows)}


@router.get("/reviews/{review_id}")
def get_review(review_id: int) -> dict[str, Any]:
    try:
        return {"ok": True, "review": compensation_service.get_review(review_id)}
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reviews")
def create_review(payload: ReviewRequestPayload) -> dict[str, Any]:
    """创建复核请求；auto_complete=true 时直接返回一次完整受理复核。"""
    try:
        review, created = compensation_service.create_review(payload.model_dump())
        return {
            "ok": True,
            "message": "位移补偿复核已受理，形成一次完整复核" if review.get("status") == "已受理"
            else "复核请求已创建，等待返回完整结果",
            "review": review,
            "duplicate": not created,
        }
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reviews/{review_id}/complete")
def complete_review(review_id: int) -> dict[str, Any]:
    try:
        review = compensation_service.complete_review(review_id)
        return {"ok": True, "message": f"复核 {review['复核编号']} 已完成并正式受理", "review": review}
    except CompensationError as exc:
        return _error_response(exc)


@router.get("/reviews/{review_id}/publishability")
def review_publishability(review_id: int) -> dict[str, Any]:
    try:
        return {"ok": True, "eligibility": compensation_service.review_publishability(review_id)}
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reviews/{review_id}/new-round")
def create_corrected_round(review_id: int) -> dict[str, Any]:
    """更正冲突后，用同一窗口位移束与更正温度发起新一轮完整复核。"""
    try:
        review, created = compensation_service.create_corrected_round(review_id)
        return {
            "ok": True,
            "message": f"更正后新一轮复核 {review['复核编号']} 已受理，原复核已标记替代",
            "review": review,
            "duplicate": not created,
        }
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reviews/{review_id}/reports")
def create_report_for_review(review_id: int, payload: ReportForReviewPayload) -> dict[str, Any]:
    """把一次完整复核关联生成评估报告，进入报告待审清单。"""
    try:
        report = compensation_service.create_report_for_review(
            review_id, payload.model_dump(exclude_none=True))
        return {"ok": True, "message": f"评估报告 {report['报告编号']} 已创建并关联复核", "report": report}
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/corrections")
def submit_correction(payload: CorrectionPayload) -> dict[str, Any]:
    """登记同一时段唯一一笔有来源、附原温标的温度更正；重复提交幂等。"""
    try:
        correction, created = compensation_service.submit_correction(payload.model_dump())
        return {
            "ok": True,
            "message": (
                f"温度更正 {correction['更正编号']} 已受理"
                if created else f"重复提交已识别，沿用既有更正 {correction['更正编号']}（只算一次）"
            ),
            "correction": correction,
            "duplicate": not created,
        }
    except CompensationError as exc:
        return _error_response(exc)


@router.get("/report-queue")
def report_queue(bridge_name: str | None = Query(default=None)) -> dict[str, Any]:
    """评估报告待审清单，每条附补偿材料最新合法资格核对。"""
    return {"ok": True, "items": compensation_service.report_queue(bridge_name),
            "total": len(compensation_service.report_queue(bridge_name))}


@router.get("/reports/{report_id}/material-check")
def material_check(report_id: int) -> dict[str, Any]:
    """报告审核入口：核对已选补偿材料是否还可发布。"""
    try:
        return {"ok": True, "check": compensation_service.material_check(report_id)}
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reports/{report_id}/issue")
def record_issuance(report_id: int, payload: IssuePayload) -> dict[str, Any]:
    """确认签发后固化第一次实际签发资格与待补责任评估。"""
    try:
        assessment = compensation_service.record_issuance_assessment(
            report_id, actor=payload.actor or "审批员")
        return {"ok": True, "message": "签发资格与待补责任评估已记录", "assessment": assessment}
    except CompensationError as exc:
        return _error_response(exc)


@router.post("/reports/{report_id}/relink")
def relink_report(report_id: int, payload: RelinkPayload) -> dict[str, Any]:
    """把待审报告改挂到最新合法复核（后续待审项找到最新结果）。"""
    try:
        check = compensation_service.relink_report(report_id, payload.review_id)
        return {"ok": True, "message": "报告已改挂最新合法复核", "check": check}
    except CompensationError as exc:
        return _error_response(exc)


@router.get("/compare")
def compare_issuances(
    first_report_id: int = Query(...),
    corrected_report_id: int = Query(...),
) -> dict[str, Any]:
    """比较第一次实际签发资格与更正后新报告的资格/待补责任。"""
    try:
        return {"ok": True, "comparison": compensation_service.compare_issuances(
            first_report_id, corrected_report_id)}
    except CompensationError as exc:
        return _error_response(exc)
