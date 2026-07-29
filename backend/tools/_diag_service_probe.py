"""service_state 适配器失真根因实证 — 容器内运行,只读。

对 17 个非 running 服务逐一核实:
  1. probe 声称的实例获取路径是否真实存在
  2. 真实运行实例的属性签名(_task / _running / 自定义)
"""
import importlib
import traceback

CHECKS = [
    # (service_id, 模块, 工厂名候选, 实例属性候选)
    ("connection_manager", "execution.connection_manager", ["get_connection_manager", "ConnectionManager.get_instance"], ["_instances", "_connections", "_pool"]),
    ("order_reconciler", "execution.order_reconciler", ["get_order_reconciler", "get_instance", "OrderReconciler.get_instance"], ["_task", "_running"]),
    ("order_reconciler_alt", "positions.reconciliation", ["get_order_reconciler"], ["_task", "_running"]),
    ("liquidation_monitor", "risk.liquidation_monitor", ["LiquidationMonitor.get_instance", "get_instance"], ["_task", "_running"]),
    ("local_stop_monitor", "risk.local_stop_monitor", ["LocalStopMonitor.get_instance"], ["_task", "_running"]),
    ("ghost_patrol", "positions.ghost_patrol", ["GhostPatrol.get_instance", "get_instance"], ["_task", "_running"]),
    ("position_monitor", "positions.monitor", ["PositionMonitor.get_instance", "get_instance"], ["_task", "_running"]),
    ("all_tickers_poller", "market_data.all_tickers", ["get_poller", "get_instance"], ["_running", "_task"]),
    ("rest_fallback_poller", "market_data.rest_fallback", ["get_instance", "get_poller"], ["_running", "_task"]),
    ("market_data_bus", "market_data.bus", ["MarketDataBus.get_instance", "get_bus", "get_instance"], ["_task", "_running", "_subscribers"]),
    ("notification_bus", "notifications.bus", ["NotificationBus.get_instance", "get_bus", "get_instance"], ["_task", "_running", "_handlers"]),
    ("notification_event_bus", "notifications.event_bus", ["get_event_bus", "EventBus.get_instance", "get_instance"], ["_task", "_running"]),
    ("report_scheduler", "notifications.reports", ["ReportScheduler.get_instance", "get_report_scheduler", "get_instance"], ["_task", "_running"]),
    ("model_router", "ai.agents.model_router", ["ModelRouter.get_instance", "get_model_router", "get_instance"], ["_providers", "_task", "_running"]),
    ("strategy_evolution", "ai.evolution.orchestrator", ["get_instance", "get_orchestrator", "EvolutionOrchestrator.get_instance"], ["_task", "_running"]),
    ("opportunity_scanner", "scanner.dispatcher", ["OpportunityScanner.get_instance", "get_scanner", "get_instance"], ["_task", "_running"]),
    ("opportunity_scanner_alt", "scanner.opportunity_scanner", ["OpportunityScanner.get_instance", "get_scanner", "get_instance"], ["_task", "_running"]),
    ("plugin_manager", "plugins.manager", ["PluginManager.get_instance", "get_plugin_manager", "get_instance"], ["_plugins", "plugins", "_task", "_running"]),
    ("maintenance_scheduler", "maintenance.scheduler", ["MaintenanceScheduler.get_instance", "get_scheduler", "get_instance"], ["_task", "_running"]),
    ("key_health_checker", "admin.key_health", ["get_instance", "KeyHealthChecker.get_instance", "get_checker"], ["_task", "_running"]),
    ("ingestion", "market_data.ingestion", ["get_ingestion"], ["_all_tickers", "_poller", "_bus", "_running"]),
]


def resolve(mod, dotted):
    """支持 'Class.method' 形式。"""
    if "." in dotted:
        cls_name, meth = dotted.rsplit(".", 1)
        cls = getattr(mod, cls_name, None)
        return getattr(cls, meth, None) if cls else None
    return getattr(mod, dotted, None)


for svc, modpath, getters, attrs in CHECKS:
    try:
        mod = importlib.import_module(modpath)
    except Exception as e:
        print(f"[{svc}] IMPORT FAIL {modpath}: {type(e).__name__} {e}")
        continue
    inst = None
    used = None
    for g in getters:
        fn = resolve(mod, g)
        if fn is None:
            continue
        try:
            inst = fn()
            used = g
            break
        except Exception as e:
            print(f"[{svc}] getter {g} raised: {type(e).__name__} {e}")
    if inst is None:
        print(f"[{svc}] NO INSTANCE (getters tried: {getters})")
        continue
    sig = {}
    for a in attrs:
        v = getattr(inst, a, "<absent>")
        if v == "<absent>":
            continue
        if hasattr(v, "done"):  # asyncio.Task
            sig[a] = f"Task(done={v.done()})"
        elif isinstance(v, (dict, list)):
            sig[a] = f"{type(v).__name__}(len={len(v)})"
        else:
            sig[a] = repr(v)[:60]
    print(f"[{svc}] OK via {used} -> {sig}")
