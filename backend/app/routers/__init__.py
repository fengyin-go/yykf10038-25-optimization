"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import cross, purchase, resource

# cross / purchase 路由必须在 resource 之前注册，
# 否则其固定路径会被 resource 的动态路由 /{module} 抢先匹配
ROUTERS = [cross, purchase, resource]
