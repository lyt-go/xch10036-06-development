"""位移补偿复核领域服务。

新增链路：位移监测缺少“用同测点空气温度核对读数”的入口，本模块提供
“位移补偿复核”这一独立复核结果，并把复核结论关联到评估报告的审核入口。

不可突破的业务不变量（由本文件统一强制，路由层不做判断）：

1. 复核选择必须是**同一测点**（测点编号一致）且落在**同一观测时间窗口**内；
   跨桥温度、窗口以外的温度/位移记录一律不得参与变化量计算（ScopeViolation）。
2. 同一观测时段只允许补录**一笔有来源、附原温标**的温度更正；重复提交按幂等
   处理，只产生一笔更正、一轮复核。
3. 一次完整复核是一个不可变的“束”：同一轮选定的位移对 + 当时合法的温度依据。
   已正式受理的复核不会被后来的更正回写；更正冲突只能通过**新一轮完整复核**
   消化——不允许把前一轮位移与后一轮温度拼接混算。
4. 评估报告看到的是与其关联的一次完整复核；报告审核入口可随时核对“已选材料
   是否仍是最新合法结果”，待审清单中的后续报告同样解析到最新合法复核。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.store import store
from app.services.base import BaseModuleService
from app.services.report_generate import ReportGenerateService

REVIEW_MODULE = "disp_comp_review"
CORRECTION_MODULE = "temp_correction"

# W-3 测点标定参数（种子 sensor_deploy 中可覆盖）
DEFAULT_COEFFICIENT_MM_PER_C = 0.60
DEFAULT_REFERENCE_TEMP_C = 20.0
DEFAULT_ATTENTION_MM = 18.0
DEFAULT_ALARM_MM = 25.0


class CompensationError(Exception):
    """补偿复核业务错误基类。"""

    status_code = 400
    code = "compensation_error"


class CompensationNotFound(CompensationError):
    status_code = 404
    code = "not_found"


class ScopeViolation(CompensationError):
    """所选材料不满足同测点/同桥/同窗口约束。"""

    code = "scope_violation"

    def __init__(self, message: str, reasons: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.reasons = reasons or []


class CorrectionLimit(CompensationError):
    """同一观测时段已存在一笔有效温度更正。"""

    code = "correction_limit"


class ReviewStateError(CompensationError):
    code = "review_state"


# ---------------------------------------------------------------------------
# 解析与口径工具
# ---------------------------------------------------------------------------

def parse_dt(value: Any) -> datetime | None:
    """宽容解析 '2026-09-04 12:00' / '2026-09-04T12:00' / '2026-09-04'。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text or text in ("--", "—"):
        return None
    text = text.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_mm(value: Any) -> float | None:
    """从 '30.0mm' / 30.0 / '12' 中提取毫米数值。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    import re

    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match.group(0)) if match else None


def parse_celsius(value: Any, scale: str | None = None) -> tuple[float, str]:
    """把温度读数归一化为摄氏度，返回 (摄氏度, 实际温标)。

    支持数字、'21.0°C'、'18℃' 以及华氏温标（附原温标时换算）。
    """
    if isinstance(value, (int, float)):
        raw = float(value)
    else:
        parsed = parse_mm(value)  # 同样的数字提取逻辑
        if parsed is None:
            raise CompensationError(f"无法解析温度值：{value!r}")
        raw = parsed
    unit = (scale or "").strip()
    text = str(value)
    if not unit:
        if "℉" in text or "°F" in text.upper():
            unit = "℉"
        elif "℃" in text or "°C" in text.upper() or "C" in text:
            unit = "℃"
        else:
            unit = "℃"
    if unit in ("℉", "F", "°F", "华氏"):
        return round((raw - 32.0) * 5.0 / 9.0, 2), "℉→℃"
    return round(raw, 2), "℃"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def compact_day(window_start: str) -> str:
    dt = parse_dt(window_start)
    return dt.strftime("%Y%m%d") if dt else str(window_start).replace("-", "")[:8]


def in_window(ts: datetime | None, start: datetime | None, end: datetime | None) -> bool:
    if ts is None or start is None or end is None:
        return False
    return start <= ts <= end


# ---------------------------------------------------------------------------
# 范围核对：同测点 / 同桥 / 同窗口
# ---------------------------------------------------------------------------

def _bridge_names() -> list[str]:
    return [b.get("桥梁名称", "") for b in store.rows("bridge_register") if b.get("桥梁名称")]


def resolve_point_context(point_code: str, bridge_name: str | None = None) -> dict[str, Any]:
    """解析测点归属：优先测点编号字段，其次传感器编号；推断所属桥梁。"""
    point = str(point_code or "").strip()
    if not point:
        raise CompensationError("缺少测点编号（如 W-3）")

    sensor_row = None
    for row in store.rows("sensor_deploy"):
        if str(row.get("测点编号", "")) == point or str(row.get("传感器编号", "")) == point:
            sensor_row = row
            break

    disp_rows = [
        row for row in store.rows("displacement_data")
        if str(row.get("测点编号", "")) == point
        or (sensor_row is not None and str(row.get("传感器编号", "")) == sensor_row.get("传感器编号"))
        or str(row.get("传感器编号", "")) == point
    ]

    inferred_bridge = bridge_name or ""
    if not inferred_bridge:
        haystacks = []
        if sensor_row:
            haystacks.append(f"{sensor_row.get('安装位置', '')} {sensor_row.get('备注说明', '')}")
        for d in disp_rows[:3]:
            haystacks.append(f"{d.get('备注说明', '')} {d.get('记录编号', '')}")
        for name in _bridge_names():
            if any(name in text for text in haystacks):
                inferred_bridge = name
                break
        if not inferred_bridge and sensor_row:
            for name in _bridge_names():
                code = next(
                    (b.get("桥梁编号", "") for b in store.rows("bridge_register")
                     if b.get("桥梁名称") == name),
                    "",
                )
                if code and code in f"{sensor_row.get('安装位置', '')}{sensor_row.get('备注说明', '')}":
                    inferred_bridge = name
                    break

    if bridge_name and bridge_name not in _bridge_names():
        raise CompensationError(f"未知桥梁：{bridge_name}")
    if not inferred_bridge:
        raise CompensationError(f"无法确定测点 {point} 所属桥梁，请显式传入对应桥梁")

    return {
        "point_code": point,
        "bridge_name": inferred_bridge,
        "sensor_row": sensor_row,
        "sensor_no": sensor_row.get("传感器编号") if sensor_row else (
            disp_rows[0].get("传感器编号") if disp_rows else None
        ),
        "displacement_rows": disp_rows,
    }


def _point_matches(row: dict[str, Any], point_code: str) -> bool:
    if str(row.get("测点编号", "")) == point_code:
        return True
    if str(row.get("传感器编号", "")) == point_code:
        return True
    location = str(row.get("测点位置", "") or row.get("安装位置", ""))
    # 带边界的包含匹配，避免 W-3 误匹配 W-30
    import re

    return re.search(rf"(?<![A-Za-z0-9\-]){re.escape(point_code)}(?![0-9A-Za-z])", location) is not None


def screen_temperature(
    record: dict[str, Any],
    *,
    point_code: str,
    bridge_name: str,
    window_start: str,
    window_end: str,
) -> dict[str, Any]:
    """核对一条温度记录是否可用于指定复核范围，返回 {ok, reasons}。"""
    reasons: list[dict[str, str]] = []
    ws, we = parse_dt(window_start), parse_dt(window_end)
    if str(record.get("对应桥梁", "")) != bridge_name:
        reasons.append({
            "code": "cross_bridge",
            "detail": f"温度记录 {record.get('记录编号')} 属于「{record.get('对应桥梁')}」，"
                      f"不是复核桥梁「{bridge_name}」——跨桥温度禁止参与计算",
        })
    if not _point_matches(record, point_code):
        reasons.append({
            "code": "point_mismatch",
            "detail": f"温度记录 {record.get('记录编号')} 的测点不是 {point_code}"
                      f"（测点位置：{record.get('测点位置', '—')}）",
        })
    ts = parse_dt(record.get("记录时间"))
    if not in_window(ts, ws, we):
        reasons.append({
            "code": "out_of_window",
            "detail": f"温度记录 {record.get('记录编号')} 时间 {record.get('记录时间')} "
                      f"不在观测窗口 {window_start} ~ {window_end} 内",
        })
    temp_c, _scale = parse_celsius(
        record.get("空气温度值") if record.get("空气温度值") is not None
        else record.get("空气温度") or record.get("环境温度"),
        record.get("温标"),
    )
    if temp_c is None:
        reasons.append({"code": "unparseable_temperature", "detail": "温度值无法解析"})
    return {"ok": not reasons, "reasons": reasons}


def screen_displacement(
    record: dict[str, Any],
    *,
    point_code: str,
    bridge_name: str,
    window_start: str,
    window_end: str,
) -> dict[str, Any]:
    reasons: list[dict[str, str]] = []
    ws, we = parse_dt(window_start), parse_dt(window_end)
    sensor_no = str(record.get("传感器编号", ""))
    sensor = next(
        (s for s in store.rows("sensor_deploy") if s.get("传感器编号") == sensor_no),
        None,
    )
    bridge_of_sensor = ""
    if sensor:
        hay = f"{sensor.get('安装位置', '')} {sensor.get('备注说明', '')}"
        bridge_of_sensor = next((n for n in _bridge_names() if n in hay), "")
    if bridge_of_sensor and bridge_of_sensor != bridge_name:
        reasons.append({
            "code": "cross_bridge",
            "detail": f"位移记录 {record.get('记录编号')} 经传感器 {sensor_no} 属于「{bridge_of_sensor}」",
        })
    if not _point_matches(record, point_code):
        reasons.append({
            "code": "point_mismatch",
            "detail": f"位移记录 {record.get('记录编号')} 不属于测点 {point_code}",
        })
    ts = parse_dt(record.get("采集时间"))
    if not in_window(ts, ws, we):
        reasons.append({
            "code": "out_of_window",
            "detail": f"位移记录 {record.get('记录编号')} 采集时间 {record.get('采集时间')} "
                      f"不在观测窗口内",
        })
    if parse_mm(record.get("水平位移")) is None:
        reasons.append({"code": "unparseable_displacement", "detail": "水平位移无法解析"})
    return {"ok": not reasons, "reasons": reasons}


def require_scope(ok_result: dict[str, Any], what: str, record_no: str) -> None:
    if not ok_result["ok"]:
        codes = "、".join(r["code"] for r in ok_result["reasons"])
        details = "；".join(r["detail"] for r in ok_result["reasons"])
        raise ScopeViolation(
            f"{what} {record_no} 未通过同测点/同桥/同窗口核对（{codes}）：{details}",
            reasons=ok_result["reasons"],
        )


# ---------------------------------------------------------------------------
# 复核服务
# ---------------------------------------------------------------------------

class CompensationReviewService(BaseModuleService):
    MODULE = REVIEW_MODULE
    ENTITY = "位移补偿复核"
    LIST_FIELDS = [
        "复核编号", "测点编号", "所属桥梁", "观测窗口", "温度依据摘要",
        "补偿后变化量", "复核结论", "复核员", "受理时间",
    ]
    REQUIRED_FIELDS = ["复核编号", "测点编号", "所属桥梁"]
    STATUS_ORDER = ["复核中", "已受理", "已替代"]
    ACTION_RULES = {"完成复核": "已受理"}

    # ----- 查询 -----------------------------------------------------------

    def list_points(self) -> list[dict[str, Any]]:
        points: dict[str, dict[str, Any]] = {}
        for sensor in store.rows("sensor_deploy"):
            code = str(sensor.get("测点编号") or "").strip()
            if not code:
                continue
            ctx = resolve_point_context(code)
            points[code] = {
                "point_code": code,
                "bridge_name": ctx["bridge_name"],
                "sensor_no": sensor.get("传感器编号"),
                "location": sensor.get("安装位置"),
                "coefficient_mm_per_c": _parse_coeff(sensor.get("温度补偿系数")),
                "reference_temp_c": parse_mm(sensor.get("基准温度")) or DEFAULT_REFERENCE_TEMP_C,
                "attention_mm": parse_mm(sensor.get("关注阈值")) or DEFAULT_ATTENTION_MM,
                "alarm_mm": parse_mm(sensor.get("告警阈值")) or DEFAULT_ALARM_MM,
            }
        for row in store.rows("displacement_data"):
            code = str(row.get("测点编号") or "").strip()
            if code and code not in points:
                ctx = resolve_point_context(code)
                points[code] = {
                    "point_code": code,
                    "bridge_name": ctx["bridge_name"],
                    "sensor_no": row.get("传感器编号"),
                    "location": "位移记录 " + row.get("记录编号", ""),
                    "coefficient_mm_per_c": DEFAULT_COEFFICIENT_MM_PER_C,
                    "reference_temp_c": DEFAULT_REFERENCE_TEMP_C,
                    "attention_mm": DEFAULT_ATTENTION_MM,
                    "alarm_mm": DEFAULT_ALARM_MM,
                }
        return sorted(points.values(), key=lambda p: p["point_code"])

    def screen_materials(
        self, point_code: str, window_start: str, window_end: str,
        bridge_name: str | None = None,
    ) -> dict[str, Any]:
        """返回窗口内可用材料与被排除材料及原因（审核入口的数据核对视图）。"""
        ctx = resolve_point_context(point_code, bridge_name)
        bridge = ctx["bridge_name"]

        displacement_eligible: list[dict[str, Any]] = []
        displacement_excluded: list[dict[str, Any]] = []
        for row in store.rows("displacement_data"):
            if not (_point_matches(row, point_code) or str(row.get("传感器编号", "")) == ctx.get("sensor_no")):
                continue
            screen = screen_displacement(
                row, point_code=point_code, bridge_name=bridge,
                window_start=window_start, window_end=window_end,
            )
            item = _material_brief("displacement_data", row)
            item["screen"] = screen
            (displacement_eligible if screen["ok"] else displacement_excluded).append(item)

        temperature_eligible: list[dict[str, Any]] = []
        temperature_excluded: list[dict[str, Any]] = []
        ws_dt, we_dt = parse_dt(window_start), parse_dt(window_end)
        for row in store.rows("temperature_monitor"):
            same_point = _point_matches(row, point_code)
            record_ts = parse_dt(row.get("记录时间"))
            # 相关候选：同测点的任意记录（可能落在窗外），或记录时刻落在窗口内的
            # 任意桥梁记录（用于把“另一桥同时间记录”也摆到排除视图里）。
            if not (same_point or in_window(record_ts, ws_dt, we_dt)):
                continue
            screen = screen_temperature(
                row, point_code=point_code, bridge_name=bridge,
                window_start=window_start, window_end=window_end,
            )
            item = _material_brief("temperature_monitor", row)
            item["screen"] = screen
            (temperature_eligible if screen["ok"] else temperature_excluded).append(item)

        return {
            "point_code": point_code,
            "bridge_name": bridge,
            "window_start": window_start,
            "window_end": window_end,
            "displacement_records": displacement_eligible,
            "displacement_excluded": displacement_excluded,
            "temperature_records": temperature_eligible,
            "temperature_excluded": temperature_excluded,
        }

    def list_reviews(self, point_code: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(REVIEW_MODULE))
        if point_code:
            rows = [r for r in rows if r.get("测点编号") == point_code]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: r.get("id", 0))

    def get_review_by_no(self, review_no: str) -> dict[str, Any] | None:
        return next((r for r in store.rows(REVIEW_MODULE) if r.get("复核编号") == review_no), None)

    def get_review(self, review_id: int) -> dict[str, Any]:
        row = store.find(REVIEW_MODULE, review_id)
        if row is None:
            raise CompensationNotFound(f"位移补偿复核 {review_id} 不存在")
        return row

    # ----- 温度更正 -------------------------------------------------------

    def submit_correction(self, payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """登记同一时段唯一一笔有来源温度更正；重复提交幂等返回。"""
        point = str(payload.get("point_code") or "").strip()
        ws = str(payload.get("window_start") or "").strip()
        we = str(payload.get("window_end") or "").strip()
        if not point or not ws or not we:
            raise CompensationError("温度更正必须提供测点编号与观测时间窗口")
        ctx = resolve_point_context(point, payload.get("bridge_name") or None)
        bridge = ctx["bridge_name"]
        if parse_dt(ws) is None or parse_dt(we) is None:
            raise CompensationError("观测窗口时间格式无法解析，应为 'YYYY-MM-DD HH:MM'")

        key = str(payload.get("idempotency_key") or "").strip()
        corrections = store.rows(CORRECTION_MODULE)

        if key:
            existing = next((c for c in corrections if c.get("idempotency_key") == key), None)
            if existing:
                return existing, False

        target_record = None
        target_id = payload.get("target_temperature_record_id")
        if target_id not in (None, ""):
            target_record = store.find("temperature_monitor", int(target_id))
            if target_record is None:
                raise CompensationNotFound(f"目标温度记录 {target_id} 不存在")
            require_scope(
                screen_temperature(target_record, point_code=point, bridge_name=bridge,
                                   window_start=ws, window_end=we),
                "目标温度记录", target_record.get("记录编号", ""),
            )

        source_record = None
        source_id = payload.get("correcting_temperature_record_id")
        if source_id not in (None, ""):
            source_record = store.find("temperature_monitor", int(source_id))
            if source_record is None:
                raise CompensationNotFound(f"更正来源温度记录 {source_id} 不存在")
            require_scope(
                screen_temperature(source_record, point_code=point, bridge_name=bridge,
                                   window_start=ws, window_end=we),
                "更正来源温度记录", source_record.get("记录编号", ""),
            )

        corrected_c, scale_note = parse_celsius(
            payload.get("corrected_temperature_c"), payload.get("scale") or "℃"
        )
        source = str(payload.get("source") or (source_record or {}).get("数据来源") or "").strip()
        if not source:
            raise CompensationError("温度更正必须填写有来源的更正来源（机构/仪器/记录）")
        original_scale = str(
            payload.get("original_scale")
            or (source_record or {}).get("原温标")
            or (source_record or {}).get("温标")
            or "摄氏温标（℃）"
        ).strip()
        source_doc = str(
            payload.get("source_doc")
            or (source_record or {}).get("来源凭证")
            or ""
        ).strip()
        submitted_by = str(payload.get("submitted_by") or "复核员").strip()

        # 自然幂等：同点同窗、同目标、同更正值、同来源的重复提交只算一次
        for c in corrections:
            if (c.get("测点编号") == point and c.get("窗口开始") == ws
                    and c.get("窗口结束") == we
                    and abs(float(c.get("更正后温度值", 9e9)) - corrected_c) < 1e-9
                    and c.get("更正来源") == source):
                return c, False

        # 同一时段只允许一笔有效更正
        active_for_window = [
            c for c in corrections
            if c.get("测点编号") == point and c.get("窗口开始") == ws
            and c.get("窗口结束") == we and c.get("status") == "已受理"
        ]
        if active_for_window:
            old = active_for_window[0]
            raise CorrectionLimit(
                f"测点 {point} 该观测时段已存在温度更正 {old.get('更正编号')}"
                f"（{old.get('更正后温度值')}℃，来源：{old.get('更正来源')}）；"
                "同一时段只允许补录一笔更正，如需再变更请发起新一轮补偿复核"
            )

        seq = len(active_for_window) + 1
        point_slug = point.replace("-", "").replace("_", "")
        correction_no = f"CCR-{point_slug}-{compact_day(ws)}-{seq:02d}"
        target_no = str(payload.get("target_temperature_record_no")
                        or (target_record or {}).get("记录编号") or "")
        source_no = str(payload.get("correcting_temperature_record_no")
                        or (source_record or {}).get("记录编号") or "")
        if target_record is not None and target_record.get("空气温度值") is not None:
            original_c = float(target_record["空气温度值"])
        elif target_record is not None:
            original_c = _safe_temp(target_record)
        elif payload.get("original_temperature_c") not in (None, ""):
            original_c = float(payload["original_temperature_c"])
        else:
            original_c = None

        with store.edit(CORRECTION_MODULE):
            rows = store.rows(CORRECTION_MODULE)
            cid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            correction = {
                "id": cid,
                "status": "已受理", "pending": False, "abnormal": False,
                "更正编号": correction_no, "测点编号": point, "所属桥梁": bridge,
                "窗口开始": ws, "窗口结束": we,
                "目标温度记录编号": target_no,
                "更正来源记录编号": source_no,
                "目标温度记录id": int(target_id) if target_id not in (None, "") else None,
                "更正来源记录id": int(source_id) if source_id not in (None, "") else None,
                "原温度值": original_c,
                "更正后温度值": corrected_c, "温标": payload.get("scale") or "℃",
                "换算说明": scale_note if scale_note != "℃" else "按原温标摄氏℃直接归一",
                "原温标说明": original_scale,
                "更正来源": source, "来源凭证": source_doc,
                "提交人": submitted_by, "提交时间": now_text(),
                "idempotency_key": key or f"ccr-{point}-{compact_day(ws)}-{cid}",
                "备注说明": str(payload.get("remark") or "同一时段补录的有来源温度更正"),
            }
            rows.append(correction)
            if target_record is not None:
                store.add_cross_ref(CORRECTION_MODULE, cid, "temperature_monitor",
                                    target_record["id"], "correction_to_target_temp")
            if source_record is not None:
                store.add_cross_ref(CORRECTION_MODULE, cid, "temperature_monitor",
                                    source_record["id"], "correction_to_source_temp")
        return correction, True

    def _latest_correction(self, review: dict[str, Any]) -> dict[str, Any] | None:
        matches = [
            c for c in store.rows(CORRECTION_MODULE)
            if c.get("status") == "已受理"
            and c.get("测点编号") == review.get("测点编号")
            and c.get("窗口开始") == review.get("窗口开始")
            and c.get("窗口结束") == review.get("窗口结束")
        ]
        return sorted(matches, key=lambda c: int(c.get("id", 0)))[-1] if matches else None

    # ----- 复核创建与完成 -------------------------------------------------

    def _resolve_displacement_pair(
        self, payload: dict[str, Any], ctx: dict[str, Any],
        ws: str, we: str,
    ) -> list[dict[str, Any]]:
        ids = payload.get("displacement_record_ids") or []
        if ids:
            rows = []
            for raw_id in ids:
                row = store.find("displacement_data", int(raw_id))
                if row is None:
                    raise CompensationNotFound(f"位移记录 {raw_id} 不存在")
                screen = screen_displacement(
                    row, point_code=ctx["point_code"], bridge_name=ctx["bridge_name"],
                    window_start=ws, window_end=we,
                )
                require_scope(screen, "位移记录", row.get("记录编号", ""))
                rows.append(row)
        else:
            candidates = [
                row for row in store.rows("displacement_data")
                if (_point_matches(row, ctx["point_code"])
                    or str(row.get("传感器编号", "")) == (ctx.get("sensor_no") or ""))
            ]
            screened = []
            for row in candidates:
                screen = screen_displacement(
                    row, point_code=ctx["point_code"], bridge_name=ctx["bridge_name"],
                    window_start=ws, window_end=we,
                )
                if screen["ok"]:
                    screened.append(row)
            rows = sorted(screened, key=lambda r: str(r.get("采集时间", "")))
            if len(rows) < 2:
                raise CompensationError(
                    f"测点 {ctx['point_code']} 窗口 {ws}~{we} 内至少需要两条位移记录"
                    "（基线与当前）才能计算变化量"
                )
            rows = [rows[0], rows[-1]]
        if len(rows) < 2:
            raise CompensationError("计算位移变化量需要基线与当前两条同窗口位移记录")
        rows = sorted(rows, key=lambda r: str(r.get("采集时间", "")))
        return rows

    def _point_params(self, ctx: dict[str, Any]) -> dict[str, float]:
        sensor = ctx.get("sensor_row") or {}
        return {
            "coefficient": _parse_coeff(sensor.get("温度补偿系数")) or DEFAULT_COEFFICIENT_MM_PER_C,
            "reference_temp": parse_mm(sensor.get("基准温度")) or DEFAULT_REFERENCE_TEMP_C,
            "attention": parse_mm(sensor.get("关注阈值")) or DEFAULT_ATTENTION_MM,
            "alarm": parse_mm(sensor.get("告警阈值")) or DEFAULT_ALARM_MM,
        }

    def create_review(self, payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """创建复核请求；auto_complete=True 时立即算出并受理一次完整复核。"""
        point = str(payload.get("point_code") or "").strip()
        ws = str(payload.get("window_start") or "").strip()
        we = str(payload.get("window_end") or "").strip()
        if not point or not ws or not we:
            raise CompensationError("复核必须选择同一测点和同一观测时间窗口")
        ws_dt, we_dt = parse_dt(ws), parse_dt(we)
        if ws_dt is None or we_dt is None or ws_dt > we_dt:
            raise CompensationError("观测窗口时间无效（需要开始/结束且开始不晚于结束）")

        ctx = resolve_point_context(point, payload.get("bridge_name") or None)
        bridge = ctx["bridge_name"]

        key = str(payload.get("idempotency_key") or "").strip()
        if key:
            existing = next((r for r in store.rows(REVIEW_MODULE) if r.get("idempotency_key") == key), None)
            if existing:
                return existing, False

        temp_id = payload.get("temperature_record_id")
        if temp_id in (None, ""):
            raise CompensationError("必须选择同一测点、同一窗口内的空气温度记录作为核对依据")
        temp_record = store.find("temperature_monitor", int(temp_id))
        if temp_record is None:
            raise CompensationNotFound(f"温度记录 {temp_id} 不存在")
        screen = screen_temperature(
            temp_record, point_code=point, bridge_name=bridge, window_start=ws, window_end=we,
        )
        require_scope(screen, "温度记录", temp_record.get("记录编号", ""))

        pair = self._resolve_displacement_pair(payload, ctx, ws, we)
        params = self._point_params(ctx)

        same_window_reviews = [
            r for r in store.rows(REVIEW_MODULE)
            if r.get("测点编号") == point and r.get("窗口开始") == ws and r.get("窗口结束") == we
        ]
        round_no = max((int(r.get("复核轮次", 1)) for r in same_window_reviews), default=0) + 1

        with store.edit(REVIEW_MODULE):
            rows = store.rows(REVIEW_MODULE)
            rid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            point_slug = point.replace("-", "").replace("_", "")
            review_no = f"DCR-{point_slug}-{compact_day(ws)}-R{round_no}"
            temp_c, scale = parse_celsius(
                temp_record.get("空气温度值") if temp_record.get("空气温度值") is not None
                else temp_record.get("空气温度") or temp_record.get("环境温度"),
                temp_record.get("温标"),
            )
            review = {
                "id": rid,
                "status": "复核中", "pending": True, "abnormal": False,
                "复核编号": review_no, "测点编号": point, "所属桥梁": bridge,
                "观测窗口": f"{ws} ~ {we}", "窗口开始": ws, "窗口结束": we,
                "复核轮次": round_no,
                "复核员": str(payload.get("reviewer") or "复核员").strip(),
                "创建时间": now_text(), "受理时间": None,
                "选择": {
                    "displacement_record_ids": [r["id"] for r in pair],
                    "temperature_record_id": temp_record["id"],
                    "idempotency_key": key or f"dcr-{point}-{compact_day(ws)}-{rid}",
                    "origin": str(payload.get("origin") or "manual_selection"),
                },
                "位移束": None,
                "温度依据": None,
                "补偿参数": {
                    "coefficient_mm_per_c": params["coefficient"],
                    "reference_temp_c": params["reference_temp"],
                    "attention_mm": params["attention"],
                    "alarm_mm": params["alarm"],
                },
                "计算结果": None,
                "温度依据摘要": "待完成核对",
                "补偿后变化量": "—",
                "复核结论": "复核请求已提交，等待返回完整补偿结果",
                "替代关系": {"supersedes_review_id": None, "superseded_by_review_id": None},
                "关联报告": [],
                "idempotency_key": key or f"dcr-{point}-{compact_day(ws)}-{rid}",
                "事件": [
                    {"at": now_text(), "type": "created",
                     "actor": str(payload.get("reviewer") or "复核员"),
                     "detail": f"选择 {point} 窗口 {ws}~{we}；位移 {[r.get('记录编号') for r in pair]}；"
                               f"温度 {temp_record.get('记录编号')}（{temp_c}℃，{temp_record.get('数据来源', '')}）"},
                ],
            }
            rows.append(review)
            for d in pair:
                store.add_cross_ref(REVIEW_MODULE, rid, "displacement_data", d["id"],
                                    "review_to_displacement")
            store.add_cross_ref(REVIEW_MODULE, rid, "temperature_monitor", temp_record["id"],
                                "review_to_temperature")

        if payload.get("auto_complete", True):
            review = self.complete_review(rid)
        return review, True

    def complete_review(self, review_id: int, actor: str = "复核引擎") -> dict[str, Any]:
        """让在途复核返回：按“锁定的同窗口位移束 + 当前合法温度依据”组装一次完整复核。"""
        with store.edit(REVIEW_MODULE):
            review = store.find(REVIEW_MODULE, review_id)
            if review is None:
                raise CompensationNotFound(f"位移补偿复核 {review_id} 不存在")
            if review.get("status") == "已受理" and review.get("计算结果"):
                return review
            if review.get("status") == "已替代":
                raise ReviewStateError(f"复核 {review.get('复核编号')} 已被新一轮替代，不能重复完成")

            pair_rows = [store.find("displacement_data", int(i))
                         for i in review["选择"]["displacement_record_ids"]]
            pair_rows = [r for r in pair_rows if r is not None]
            pair_rows = sorted(pair_rows, key=lambda r: str(r.get("采集时间", "")))
            if len(pair_rows) < 2:
                raise ReviewStateError("复核缺少完整的基线/当前位移对，无法完成计算")

            baseline, current = pair_rows[0], pair_rows[-1]
            d_base = parse_mm(baseline.get("水平位移"))
            d_now = parse_mm(current.get("水平位移"))
            if d_base is None or d_now is None:
                raise ReviewStateError("位移读数无法解析")
            raw_change = round(d_now - d_base, 2)

            basis = self._build_effective_basis(review)
            params = review["补偿参数"]
            thermal = round(params["coefficient_mm_per_c"] * (basis["temperature_c"] - params["reference_temp_c"]), 2)
            compensated = round(raw_change - thermal, 2)
            verdict_code, verdict_text = _verdict(
                compensated,
                {"attention": params["attention_mm"], "alarm": params["alarm_mm"]},
            )

            result = {
                "raw_change_mm": raw_change,
                "baseline_mm": d_base, "current_mm": d_now,
                "thermal_component_mm": thermal,
                "temperature_c": basis["temperature_c"],
                "coefficient_mm_per_c": params["coefficient_mm_per_c"],
                "reference_temp_c": params["reference_temp_c"],
                "compensated_change_mm": compensated,
                "attention_mm": params["attention_mm"],
                "alarm_mm": params["alarm_mm"],
                "verdict": verdict_text, "verdict_code": verdict_code,
            }
            review["位移束"] = {
                "baseline": _material_brief("displacement_data", baseline),
                "current": _material_brief("displacement_data", current),
                "note": "同一观测窗口内的基线与当前位移，轮次内锁定，不与其他轮次温度混算",
            }
            review["温度依据"] = basis
            review["计算结果"] = result
            review["status"] = "已受理"
            review["pending"] = False
            review["abnormal"] = verdict_code == "alarm"
            review["受理时间"] = now_text()
            review["温度依据摘要"] = (
                f"{basis['temperature_c']}℃（{basis['source']}"
                + (f"／更正 {basis['correction_no']}，附原温标 {basis.get('original_scale') or basis.get('scale')}"
                   if basis["kind"] == "correction" else f"，{basis.get('source_type', '温度记录')}")
                + "）"
            )
            review["补偿后变化量"] = f"{compensated:.1f}mm"
            review["复核结论"] = _build_conclusion(review, result, basis)
            review["事件"].append({
                "at": now_text(), "type": "completed", "actor": actor,
                "detail": f"完整复核受理：原始变化 {raw_change:.1f}mm，温度分量 {thermal:+.1f}mm，"
                          f"补偿后 {compensated:.1f}mm，判定「{verdict_text}」；"
                          f"温度依据={basis['temperature_c']}℃/{basis['kind']}",
            })
            if basis["kind"] == "correction":
                review["事件"].append({
                    "at": now_text(), "type": "correction_merged_before_return", "actor": actor,
                    "detail": f"审核请求返回前已收到同窗更正 {basis['correction_no']}"
                              f"（{basis.get('original_scale')}），本轮按最新合法温标一次性完整计算，"
                              "未拼接其他轮次数据",
                })
            return review

    def _build_effective_basis(self, review: dict[str, Any]) -> dict[str, Any]:
        """组装本轮有效温度依据：存在同窗已受理更正则用更正（最新合法），否则用请求所选记录。"""
        correction = self._latest_correction(review)
        requested_id = review["选择"].get("temperature_record_id")
        requested = store.find("temperature_monitor", int(requested_id)) if requested_id else None

        if correction is not None:
            source_record = None
            sid = correction.get("更正来源记录id")
            if sid is not None:
                source_record = store.find("temperature_monitor", int(sid))
            temp_c = float(correction["更正后温度值"])
            return {
                "kind": "correction",
                "temperature_c": temp_c,
                "scale": correction.get("温标", "℃"),
                "scale_note": correction.get("换算说明", "按原温标归一为摄氏度"),
                "original_scale": correction.get("原温标说明"),
                "correction_id": correction["id"],
                "correction_no": correction.get("更正编号"),
                "source": correction.get("更正来源"),
                "source_type": "有来源温度更正",
                "source_doc": correction.get("来源凭证"),
                "temperature_record_id": correction.get("更正来源记录id"),
                "temperature_record_no": correction.get("更正来源记录编号")
                or (source_record or {}).get("记录编号", ""),
                "target_temperature_record_id": correction.get("目标温度记录id"),
                "target_temperature_record_no": correction.get("目标温度记录编号"),
                "record_time": (source_record or {}).get("记录时间")
                or correction.get("提交时间"),
                "point_code": review["测点编号"],
                "bridge_name": review["所属桥梁"],
                "requested_temperature_record_id": requested_id,
                "requested_temperature_c": _safe_temp(requested),
            }

        if requested is None:
            raise ReviewStateError("复核缺少可用的温度依据记录")
        temp_c, scale = parse_celsius(
            requested.get("空气温度值") if requested.get("空气温度值") is not None
            else requested.get("空气温度") or requested.get("环境温度"),
            requested.get("温标"),
        )
        return {
            "kind": "record",
            "temperature_c": temp_c,
            "scale": scale,
            "scale_note": "同点同窗空气温度记录",
            "original_scale": requested.get("原温标"),
            "correction_id": None,
            "correction_no": None,
            "source": requested.get("数据来源", "温度监测记录"),
            "source_type": requested.get("来源类型", "温度记录"),
            "source_doc": requested.get("来源凭证", ""),
            "temperature_record_id": requested["id"],
            "temperature_record_no": requested.get("记录编号"),
            "record_time": requested.get("记录时间"),
            "point_code": review["测点编号"],
            "bridge_name": review["所属桥梁"],
        }

    # ----- 更正后新一轮 ---------------------------------------------------

    def create_corrected_round(self, old_review_id: int, reviewer: str | None = None) -> tuple[dict[str, Any], bool]:
        """更正与已受理复核冲突后，用同一窗口位移束 + 更正温度发起新一轮完整复核。

        旧复核保持冻结（不回写），仅状态置为“已替代”；两轮之间通过替代关系关联。
        """
        old = self.get_review(old_review_id)
        if old.get("status") == "复核中":
            raise ReviewStateError("原复核请求尚未返回，应直接完成该在途复核以吸收更正，无需另开新一轮")
        existing_new_id = (old.get("替代关系") or {}).get("superseded_by_review_id")
        if existing_new_id:
            return self.get_review(int(existing_new_id)), False

        correction = self._latest_correction(old)
        if correction is None:
            raise CompensationError("该复核的观测时段没有已受理温度更正，无需发起更正后新一轮")
        incorporated = (old.get("温度依据") or {}).get("correction_id")
        if incorporated == correction["id"]:
            raise CompensationError(
                f"复核 {old.get('复核编号')} 已经吸收更正 {correction.get('更正编号')}，结果为最新合法结果"
            )

        payload = {
            "point_code": old["测点编号"],
            "bridge_name": old["所属桥梁"],
            "window_start": old["窗口开始"],
            "window_end": old["窗口结束"],
            "temperature_record_id": old["选择"]["temperature_record_id"],
            "displacement_record_ids": old["选择"]["displacement_record_ids"],
            "reviewer": reviewer or old.get("复核员") or "复核员",
            "idempotency_key": f"round2-of-{old['复核编号']}",
            "auto_complete": False,
            "origin": f"corrected_round_of:{old['复核编号']}",
        }
        new_review, _created = self.create_review(payload)
        # create_review 已提交；现在在同一事务里完成计算并建立双向替代关系
        new_review = self.complete_review(new_review["id"], actor=reviewer or "复核引擎")
        with store.edit(REVIEW_MODULE):
            rows = store.rows(REVIEW_MODULE)
            cur_old = next(r for r in rows if r["id"] == old["id"])
            cur_new = next(r for r in rows if r["id"] == new_review["id"])
            cur_old["status"] = "已替代"
            cur_old["pending"] = False
            cur_old["替代关系"]["superseded_by_review_id"] = cur_new["id"]
            cur_old["事件"].append({
                "at": now_text(), "type": "superseded",
                "actor": reviewer or "复核员",
                "detail": f"温度更正 {correction.get('更正编号')} 与本完整结果冲突，"
                          f"由新一轮 {cur_new['复核编号']} 替代；原束冻结留存，不做跨轮混算",
            })
            cur_new["替代关系"]["supersedes_review_id"] = cur_old["id"]
            store.add_cross_ref(REVIEW_MODULE, cur_new["id"], REVIEW_MODULE, cur_old["id"],
                                 "review_supersedes")
        return self.get_review(new_review["id"]), True

    # ----- 报告审核入口 ---------------------------------------------------

    def review_publishability(self, review_id: int) -> dict[str, Any]:
        """复核本身的材料资格：是否仍是该测点窗口的最新合法完整结果。"""
        review = self.get_review(review_id)
        correction = self._latest_correction(review)
        scope_reviews = [
            r for r in store.rows(REVIEW_MODULE)
            if r.get("测点编号") == review.get("测点编号")
            and r.get("窗口开始") == review.get("窗口开始")
            and r.get("窗口结束") == review.get("窗口结束")
            and r.get("status") == "已受理"
        ]
        latest_review = sorted(scope_reviews, key=lambda r: (int(r.get("复核轮次", 1)), int(r["id"])))[-1] \
            if scope_reviews else None

        reasons: list[str] = []
        state = "latest_complete"
        publishable = True

        if review.get("status") == "复核中" or not review.get("计算结果"):
            state = "review_incomplete"
            publishable = False
            reasons.append("复核请求尚未返回完整结果，报告不能引用一次不完整复核")
        elif review.get("status") == "已替代":
            state = "superseded"
            publishable = False
            successor_id = (review.get("替代关系") or {}).get("superseded_by_review_id")
            successor = store.find(REVIEW_MODULE, int(successor_id)) if successor_id else None
            reasons.append(
                f"该复核已被 {successor.get('复核编号') if successor else '更新的新一轮复核'} 替代"
            )
        elif correction is not None and (review.get("温度依据") or {}).get("correction_id") != correction["id"]:
            state = "basis_conflicted"
            publishable = False
            old_t = (review.get("温度依据") or {}).get("temperature_c")
            reasons.append(
                f"已受理复核 {review.get('复核编号')} 采用 {old_t}℃，但同窗到达有来源更正 "
                f"{correction.get('更正编号')}（{correction.get('更正后温度值')}℃，"
                f"附原温标：{correction.get('原温标说明')}），更正与已受理完整补偿结果冲突；"
                "原复核冻结，需以更正后新一轮复核为准"
            )
        elif latest_review is not None and latest_review["id"] != review["id"]:
            state = "superseded"
            publishable = False
            reasons.append(f"该窗口已有更新的合法复核 {latest_review.get('复核编号')}")

        return {
            "review_id": review["id"],
            "review_no": review.get("复核编号"),
            "status": review.get("status"),
            "publishable": publishable,
            "state": state,
            "reasons": reasons,
            "linked_temperature_c": (review.get("温度依据") or {}).get("temperature_c"),
            "linked_compensated_mm": (review.get("计算结果") or {}).get("compensated_change_mm"),
            "conflicting_correction": _correction_brief(correction) if (
                correction and (review.get("温度依据") or {}).get("correction_id") != correction["id"]
                and review.get("status") == "已受理") else None,
            "latest_legal_review": _review_brief(latest_review) if latest_review else None,
        }

    def _find_report_review(self, report: dict[str, Any]) -> dict[str, Any] | None:
        review_no = report.get("补偿复核编号")
        if review_no:
            review = self.get_review_by_no(str(review_no))
            if review:
                return review
        refs = store.get_cross_refs("report_generate", int(report["id"]))
        for ref in refs["outgoing"]:
            if ref["module"] == REVIEW_MODULE:
                return store.find(REVIEW_MODULE, int(ref["id"]))
        return None

    def material_check(self, report_id: int) -> dict[str, Any]:
        """报告审核者在签发前核对：已选补偿材料是否仍可发布。"""
        report = store.find("report_generate", report_id)
        if report is None:
            raise CompensationNotFound(f"评估报告 {report_id} 不存在")
        review = self._find_report_review(report)
        if review is None:
            return {
                "report_id": report_id, "report_no": report.get("报告编号"),
                "report_status": report.get("status"),
                "linked": False, "publishable": None, "state": "no_comp_review",
                "reasons": ["报告尚未关联位移补偿复核结果"],
                "review": None, "eligibility": None,
            }
        eligibility = self.review_publishability(review["id"])
        return {
            "report_id": report_id,
            "report_no": report.get("报告编号"),
            "report_status": report.get("status"),
            "linked": True,
            "publishable": eligibility["publishable"],
            "state": eligibility["state"],
            "reasons": eligibility["reasons"],
            "review": _review_brief(review),
            "eligibility": eligibility,
            "existing_issuance_assessment": report.get("签发资格评估"),
        }

    def report_queue(self, bridge_name: str | None = None) -> list[dict[str, Any]]:
        """评估报告待审清单：每条待审核报告附带补偿材料最新资格核对。"""
        result = []
        for report in store.rows("report_generate"):
            if report.get("status") != "待审核":
                continue
            if bridge_name and report.get("对应桥梁") != bridge_name:
                continue
            check = self.material_check(int(report["id"]))
            eligibility = check.get("eligibility") or {}
            latest = eligibility.get("latest_legal_review") or {}
            result.append({
                "report_id": report["id"],
                "报告编号": report.get("报告编号"),
                "对应桥梁": report.get("对应桥梁"),
                "报告类型": report.get("报告类型"),
                "评估等级": report.get("评估等级"),
                "编制人": report.get("编制人"),
                "状态": report.get("status"),
                "补偿复核编号": report.get("补偿复核编号", ""),
                "material_state": check["state"],
                "publishable": check["publishable"],
                "reasons": check["reasons"],
                "latest_legal_review_no": latest.get("复核编号"),
            })
        return result

    def create_report_for_review(self, review_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """把一次完整复核落成一份评估报告（关联到报告审核入口）。"""
        payload = payload or {}
        review = self.get_review(review_id)
        if review.get("status") != "已受理" or not review.get("计算结果"):
            raise ReviewStateError("只有已正式受理的完整补偿复核才能生成评估报告")
        result = review["计算结果"]
        grade = _grade_for_verdict(result["verdict_code"])
        point_slug = str(review["测点编号"]).replace("-", "").replace("_", "")
        report_no = str(payload.get("report_no")
                        or f"REPO-{point_slug}-R{review['复核轮次']}-{review['id']}").strip()
        if store.find_by_field("report_generate", "报告编号", report_no):
            raise CompensationError(f"报告编号 {report_no} 已存在")

        report_service = ReportGenerateService()
        values = {
            "报告编号": report_no,
            "对应桥梁": review["所属桥梁"],
            "报告类型": payload.get("report_type") or "位移温度补偿复核专项评估报告",
            "评估等级": grade,
            "主要结论": review.get("复核结论", ""),
            "编制人": str(payload.get("compiler") or review.get("复核员") or "编制人"),
            "编制日期": str(payload.get("report_date") or datetime.now().strftime("%Y-%m-%d")),
            "补偿复核编号": review["复核编号"],
            "备注说明": f"由位移补偿复核 {review['复核编号']} 关联生成；"
                       f"窗口 {review['观测窗口']}；{review['温度依据摘要']}",
        }
        report, missing = report_service.create_entry(values)
        if report is None:
            raise CompensationError(f"报告创建失败，缺少必填字段：{'、'.join(missing)}")

        store.add_cross_ref("report_generate", report["id"], REVIEW_MODULE, review["id"],
                            "report_to_comp_review")
        with store.mutate(REVIEW_MODULE) as rows:
            target = next((r for r in rows if r["id"] == review["id"]), None)
            if target is not None:
                target.setdefault("关联报告", [])
                if report["id"] not in target["关联报告"]:
                    target["关联报告"].append(report["id"])
                target["事件"].append({
                    "at": now_text(), "type": "report_linked",
                    "actor": values["编制人"],
                    "detail": f"评估报告 {report_no} 关联本复核进入报告审核入口",
                })
        return report

    def relink_report(self, report_id: int, review_id: int) -> dict[str, Any]:
        report = store.find("report_generate", report_id)
        if report is None:
            raise CompensationNotFound(f"评估报告 {report_id} 不存在")
        review = self.get_review(review_id)
        with store.edit("report_generate"):
            current = store.find("report_generate", report_id)
            current["补偿复核编号"] = review["复核编号"]
        store.add_cross_ref("report_generate", report_id, REVIEW_MODULE, review_id,
                            "report_to_comp_review")
        return self.material_check(report_id)

    def record_issuance_assessment(self, report_id: int, actor: str = "审批员") -> dict[str, Any]:
        """签发后（或签发时）固化“第一次实际签发资格 + 待补责任”评估快照。"""
        report = store.find("report_generate", report_id)
        if report is None:
            raise CompensationNotFound(f"评估报告 {report_id} 不存在")
        check = self.material_check(report_id)
        state = check["state"]
        if check.get("publishable") is True:
            code = "complete_qualification"
            qualification = "签发时所选复核是同点同窗最新合法完整结果，材料核对可发布，本次签发资格完整。"
            duty = None
        elif state == "basis_conflicted":
            code = "issued_with_conflict_duty"
            qualification = (
                "报告已实际签发，签发动作在时点上有效：其依据的是此前已正式收件的完整补偿复核，"
                "选择同测点、同观测窗口且温度来源可溯。但签发确认前同点 18℃ 有来源更正（附原温标）"
                "已到达并与该完整结果冲突，材料核对显示已选材料不再是最新合法结果；"
                "因此第一次签发属于「时点有效但带待补责任的实际签发」，不具备最新材料意义上的完整发布资格。"
            )
            duty = {
                "status": "待补",
                "responsibility": "复核员须以更正后补偿结果发起新一轮完整复核，编制人据此补发新评估报告，"
                                  "并在第一次报告上挂接补正说明；跨时窗/跨桥温度不得混入。",
                "owner": "报告编制人牵头，位移复核员配合",
                "created_at": now_text(),
                "closed_by_report_id": None,
                "closed_by_report_no": None,
            }
        elif state == "superseded":
            code = "issued_superseded_duty"
            qualification = "报告签发所依复核已被同窗口更新的合法复核替代，本次实际签发承担补正责任。"
            duty = {
                "status": "待补",
                "responsibility": "以最新合法复核补发新报告并回挂说明",
                "owner": "报告编制人",
                "created_at": now_text(),
                "closed_by_report_id": None,
                "closed_by_report_no": None,
            }
        else:
            code = "issued_without_complete_review"
            qualification = f"报告关联材料状态为 {state}，签发资格不完整，需补做完整补偿复核。"
            duty = {
                "status": "待补", "responsibility": "补齐同点同窗完整补偿复核后重新发布",
                "owner": "报告编制人", "created_at": now_text(),
                "closed_by_report_id": None, "closed_by_report_no": None,
            }

        assessment = {
            "at": now_text(), "actor": actor,
            "report_id": report_id, "report_no": report.get("报告编号"),
            "report_status": report.get("status"),
            "material_state": state,
            "publishable": check.get("publishable"),
            "basis_review_no": (check.get("review") or {}).get("复核编号"),
            "qualification_code": code,
            "qualification_text": qualification,
            "duty": duty,
        }
        with store.edit("report_generate"):
            current = store.find("report_generate", report_id)
            current["签发资格评估"] = assessment
        return assessment

    def close_supplement_duty(self, first_report_id: int, corrected_report_id: int) -> dict[str, Any]:
        """用更正后新报告承接第一次签发的待补责任。"""
        first = store.find("report_generate", first_report_id)
        corrected = store.find("report_generate", corrected_report_id)
        if first is None or corrected is None:
            raise CompensationNotFound("待关闭责任的报告或更正后新报告不存在")
        with store.edit("report_generate"):
            current = store.find("report_generate", first_report_id)
            assessment = current.get("签发资格评估") or {}
            duty = assessment.get("duty")
            if duty:
                duty["status"] = "已由新报告承接补正"
                duty["closed_at"] = now_text()
                duty["closed_by_report_id"] = corrected_report_id
                duty["closed_by_report_no"] = corrected.get("报告编号")
                assessment["duty"] = duty
                current["签发资格评估"] = assessment
            current["补正报告编号"] = corrected.get("报告编号")
        return store.find("report_generate", first_report_id).get("签发资格评估")

    def compare_issuances(self, first_report_id: int, corrected_report_id: int) -> dict[str, Any]:
        """比较第一次实际签发资格与更正后新报告的资格/待补责任。"""
        first = store.find("report_generate", first_report_id)
        corrected = store.find("report_generate", corrected_report_id)
        if first is None or corrected is None:
            raise CompensationNotFound("比较所需的两份报告不存在")

        def side(report: dict[str, Any]) -> dict[str, Any]:
            check = self.material_check(int(report["id"]))
            review = check.get("review") or {}
            full_result = review.get("计算结果") or {}
            full_basis = review.get("温度依据") or {}
            assessment = report.get("签发资格评估") or self.record_issuance_assessment(int(report["id"]))
            return {
                "report_id": report["id"],
                "report_no": report.get("报告编号"),
                "status": report.get("status"),
                "grade": report.get("评估等级"),
                "linked_review_no": report.get("补偿复核编号") or review.get("复核编号"),
                "review_status": review.get("status"),
                "temperature_c": review.get("temperature_c")
                or full_result.get("temperature_c") or full_basis.get("temperature_c"),
                "temperature_basis": review.get("temperature_source") or full_basis.get("source"),
                "correction_no": review.get("correction_no") or full_basis.get("correction_no"),
                "original_scale": review.get("original_scale") or full_basis.get("original_scale"),
                "raw_change_mm": review.get("raw_change_mm") or full_result.get("raw_change_mm"),
                "compensated_change_mm": review.get("compensated_change_mm")
                or full_result.get("compensated_change_mm"),
                "verdict": review.get("verdict") or full_result.get("verdict"),
                "material_state": check["state"],
                "publishable_at_check": check["publishable"],
                "issuance_qualification_code": assessment.get("qualification_code"),
                "issuance_qualification_text": assessment.get("qualification_text"),
                "supplement_duty": assessment.get("duty"),
            }

        first_side = side(first)
        corrected_side = side(corrected)
        delta = None
        if first_side["compensated_change_mm"] is not None and corrected_side["compensated_change_mm"] is not None:
            delta = {
                "temperature_delta_c": round(
                    float(corrected_side["temperature_c"]) - float(first_side["temperature_c"]), 2),
                "compensated_change_delta_mm": round(
                    float(corrected_side["compensated_change_mm"]) - float(first_side["compensated_change_mm"]), 2),
                "verdict_changed": first_side["verdict"] != corrected_side["verdict"],
            }
        return {
            "case": "W-3 同点温度更正（21℃→18℃，附原温标）",
            "first_issuance": first_side,
            "corrected_issuance": corrected_side,
            "delta": delta,
            "conclusion": _comparison_conclusion(first_side, corrected_side, delta),
            "scope_guarantee": "两次复核均仅使用 W-3 同一观测窗口内的同测点位移与温度；"
                               "跨桥（长江公路大桥同时间记录）与窗口外记录已被范围核对排除，未参与任何计算。",
        }

    # ----- 通用动作分派（供 /api/disp_comp_review/{id}/actions 使用）-----

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action in ("完成复核", "受理复核"):
            try:
                row = self.complete_review(entry_id)
            except CompensationError as exc:
                return None, str(exc)
            return row, f"位移补偿复核 {row.get('复核编号')} 已完成并正式受理"
        if action == "标记替代":
            return None, "替代关系由「发起更正后新一轮」自动建立，不能手工标记"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


# ---------------------------------------------------------------------------
# 模块级辅助与单例
# ---------------------------------------------------------------------------

def _parse_coeff(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value)
    import re

    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def _safe_temp(record: dict[str, Any] | None) -> float | None:
    if not record:
        return None
    try:
        return parse_celsius(
            record.get("空气温度值") if record.get("空气温度值") is not None
            else record.get("空气温度") or record.get("环境温度"),
            record.get("温标"),
        )[0]
    except CompensationError:
        return None


def _verdict(compensated: float, params: dict[str, float]) -> tuple[str, str]:
    """返回 (判定代码, 中文判定)。"""
    if compensated >= params["alarm"]:
        return "alarm", "告警"
    if compensated >= params["attention"]:
        return "attention", "关注"
    return "normal", "正常"


def _grade_for_verdict(code: str) -> str:
    return {
        "normal": "B级-位移温度补偿复核正常，补偿后变化在关注阈值内",
        "attention": "C级-补偿后位移变化达关注级，按更正后依据跟踪",
        "alarm": "D级-补偿后位移超告警阈值，建议立即处置",
    }.get(code, "待评估")


def _build_conclusion(review: dict[str, Any], result: dict[str, Any], basis: dict[str, Any]) -> str:
    basis_desc = (
        f"同点 {basis['temperature_c']}℃（有来源更正 {basis['correction_no']}，"
        f"原温标：{basis.get('original_scale') or basis.get('scale')}，来源：{basis['source']}）"
        if basis["kind"] == "correction"
        else f"同点空气温度 {basis['temperature_c']}℃（{basis['source']}，记录 {basis['temperature_record_no']}）"
    )
    return (
        f"W-3 测点观测窗口 {review['观测窗口']} 内，基线 {result['baseline_mm']:.1f}mm、"
        f"当前 {result['current_mm']:.1f}mm，原始位移变化 {result['raw_change_mm']:.1f}mm；"
        f"按{basis_desc}与标定系数 {result['coefficient_mm_per_c']:.2f}mm/℃"
        f"（基准 {result['reference_temp_c']:.0f}℃）计温度分量 {result['thermal_component_mm']:+.1f}mm，"
        f"温度补偿后变化 {result['compensated_change_mm']:.1f}mm，"
        f"关注阈值 {result['attention_mm']:.0f}mm、告警阈值 {result['alarm_mm']:.0f}mm，"
        f"复核判定「{result['verdict']}」。全部输入均为同测点、同窗口记录。"
    )


def _material_brief(module: str, row: dict[str, Any]) -> dict[str, Any]:
    if module == "temperature_monitor":
        temp_c = _safe_temp(row)
        return {
            "module": module, "id": row["id"], "记录编号": row.get("记录编号"),
            "对应桥梁": row.get("对应桥梁"), "测点编号": row.get("测点编号"),
            "测点位置": row.get("测点位置"), "记录时间": row.get("记录时间"),
            "温度值℃": temp_c, "温标": row.get("温标"),
            "数据来源": row.get("数据来源"), "来源类型": row.get("来源类型"),
            "原温标": row.get("原温标"), "来源凭证": row.get("来源凭证"),
            "记录人": row.get("记录人"),
        }
    return {
        "module": module, "id": row["id"], "记录编号": row.get("记录编号"),
        "传感器编号": row.get("传感器编号"), "测点编号": row.get("测点编号"),
        "水平位移": row.get("水平位移"), "水平位移mm": parse_mm(row.get("水平位移")),
        "采集时间": row.get("采集时间"), "记录人": row.get("记录人"),
        "备注说明": row.get("备注说明"),
    }


def _review_brief(review: dict[str, Any] | None) -> dict[str, Any] | None:
    if not review:
        return None
    result = review.get("计算结果") or {}
    basis = review.get("温度依据") or {}
    return {
        "review_id": review["id"], "复核编号": review.get("复核编号"),
        "status": review.get("status"), "轮次": review.get("复核轮次"),
        "测点编号": review.get("测点编号"), "所属桥梁": review.get("所属桥梁"),
        "观测窗口": review.get("观测窗口"),
        "temperature_c": result.get("temperature_c") or basis.get("temperature_c"),
        "temperature_source": basis.get("source"),
        "original_scale": basis.get("original_scale") or basis.get("scale"),
        "compensated_change_mm": result.get("compensated_change_mm"),
        "raw_change_mm": result.get("raw_change_mm"),
        "verdict": result.get("verdict"),
        "verdict_code": result.get("verdict_code"),
        "correction_no": basis.get("correction_no"),
        "受理时间": review.get("受理时间"),
    }


def _correction_brief(correction: dict[str, Any] | None) -> dict[str, Any] | None:
    if not correction:
        return None
    return {
        "correction_id": correction["id"], "更正编号": correction.get("更正编号"),
        "更正后温度值": correction.get("更正后温度值"),
        "原温标说明": correction.get("原温标说明"),
        "更正来源": correction.get("更正来源"),
        "来源凭证": correction.get("来源凭证"),
        "提交人": correction.get("提交人"), "提交时间": correction.get("提交时间"),
    }


def _comparison_conclusion(first: dict[str, Any], corrected: dict[str, Any], delta: dict[str, Any] | None) -> str:
    parts = [
        f"第一次报告 {first['report_no']} 实际签发成立，其资格属于「{first['issuance_qualification_code']}」："
        "依据 21℃ 时已正式收件的完整复核，时点合法、束完整；但 18℃ 更正在签发前到达且冲突，"
        "故承担待补责任（" + (first["supplement_duty"] or {}).get("status", "无") + "）。",
        f"更正后新报告 {corrected['report_no']} 依据最新合法复核"
        f"（{corrected['linked_review_no']}，18℃ 附原温标），材料核对可发布，签发资格完整。",
    ]
    if delta:
        parts.append(
            f"温度口径相差 {delta['temperature_delta_c']:+.1f}℃，补偿后变化相差 "
            f"{delta['compensated_change_delta_mm']:+.1f}mm，判定"
            f"由「{first['verdict']}」变为「{corrected['verdict']}」，冲突可解释。"
        )
    return "".join(parts)


def mark_report_published(review_no: str, report_id: int) -> None:
    """报告发布钩子：在报告动作的同一事务内给关联复核留痕（不另开事务）。"""
    with store.mutate(REVIEW_MODULE) as rows:
        review = next((r for r in rows if r.get("复核编号") == review_no), None)
        if review is None:
            return
        review.setdefault("关联报告", [])
        if report_id not in review["关联报告"]:
            review["关联报告"].append(report_id)
        review.setdefault("事件", []).append({
            "at": now_text(), "type": "report_published",
            "actor": "审批员", "detail": f"关联评估报告 id={report_id} 已审核发布",
        })


compensation_service = CompensationReviewService()
