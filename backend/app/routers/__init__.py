"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

补偿复核路由包含 /api/compensation/<两段> 路径，必须先于通用资源路由
（/api/{module}/{entry_id}）注册，避免被动态模块路径抢先匹配。
"""
from app.routers import compensation, resource, cross_ref

ROUTERS = [compensation, resource, cross_ref]
