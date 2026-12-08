"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.bridge_register import BridgeRegisterService
from app.services.sensor_deploy import SensorDeployService
from app.services.strain_data import StrainDataService
from app.services.vibration_data import VibrationDataService
from app.services.displacement_data import DisplacementDataService
from app.services.inspection_task import InspectionTaskService
from app.services.defect_record import DefectRecordService
from app.services.repair_plan import RepairPlanService
from app.services.load_test import LoadTestService
from app.services.corrosion_monitor import CorrosionMonitorService
from app.services.cable_force import CableForceService
from app.services.temperature_monitor import TemperatureMonitorService
from app.services.tendon_monitor import TendonMonitorService
from app.services.damage_predict import DamagePredictService
from app.services.bearing_monitor import BearingMonitorService
from app.services.wind_monitor import WindMonitorService
from app.services.expansion_joint import ExpansionJointService
from app.services.crack_monitor import CrackMonitorService
from app.services.ai_model_config import AiModelConfigService
from app.services.report_generate import ReportGenerateService
from app.services.compensation_review import CompensationReviewService

SERVICES: dict[str, BaseModuleService] = {
    "bridge_register": BridgeRegisterService(),
    "sensor_deploy": SensorDeployService(),
    "strain_data": StrainDataService(),
    "vibration_data": VibrationDataService(),
    "displacement_data": DisplacementDataService(),
    "inspection_task": InspectionTaskService(),
    "defect_record": DefectRecordService(),
    "repair_plan": RepairPlanService(),
    "load_test": LoadTestService(),
    "corrosion_monitor": CorrosionMonitorService(),
    "cable_force": CableForceService(),
    "temperature_monitor": TemperatureMonitorService(),
    "tendon_monitor": TendonMonitorService(),
    "damage_predict": DamagePredictService(),
    "bearing_monitor": BearingMonitorService(),
    "wind_monitor": WindMonitorService(),
    "expansion_joint": ExpansionJointService(),
    "crack_monitor": CrackMonitorService(),
    "ai_model_config": AiModelConfigService(),
    "report_generate": ReportGenerateService(),
    "disp_comp_review": CompensationReviewService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
