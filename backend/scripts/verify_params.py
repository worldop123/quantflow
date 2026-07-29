"""验证运行中进程的 micro_profit_threshold_pct 参数。"""
from common.config import settings
print("=== 运行中进程的风险参数 ===")
print(f"stop_loss_pct             = {settings.stop_loss_pct} ({settings.stop_loss_pct*100}%)")
print(f"micro_profit_threshold_pct= {settings.micro_profit_threshold_pct} ({settings.micro_profit_threshold_pct*100}%)")
print(f"min_stop_loss_pct         = {getattr(settings, 'min_stop_loss_pct', 'N/A')}")
print(f"max_concurrent_positions  = {getattr(settings, 'max_concurrent_positions_per_trader', 'N/A')}")
print()
# 验证盈亏平衡胜率
sl = settings.stop_loss_pct
tp = settings.micro_profit_threshold_pct
fee = 0.002  # 0.2% 双向手续费
breakeven = (sl + fee) / (sl + tp) * 100
print(f"盈亏比: SL={sl*100}% TP={tp*100}% = 1:{tp/sl:.1f}")
print(f"手续费: {fee*100}% (双向)")
print(f"盈亏平衡胜率: {breakeven:.1f}%")
print(f"当前实际: 需监控收集(过滤股票后预期 >50%)")
