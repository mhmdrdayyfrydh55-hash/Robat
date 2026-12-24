"""Research-only test of inverted BTC strategy signals with strict walk-forward selection."""
import backtest_traps as bt

# Invert LONG/SHORT only for this isolated research experiment.
_original_signal = bt._strategy_signal

def _inverted_signal(kind, i, candles, indicators, params):
    side = _original_signal(kind, i, candles, indicators, params)
    if side == "LONG":
        return "SHORT"
    if side == "SHORT":
        return "LONG"
    return None

bt._strategy_signal = _inverted_signal

FAMILIES = {
    "trend_pullback": [
        {"fast": 20, "slow": 50, "stop": 1.5, "rr": 2.0, "hold": 24},
        {"fast": 9, "slow": 35, "stop": 1.8, "rr": 2.2, "hold": 32},
        {"fast": 20, "slow": 100, "stop": 2.0, "rr": 2.5, "hold": 40},
    ],
    "donchian": [
        {"fast": 20, "slow": 50, "lookback": 20, "stop": 1.5, "rr": 2.0, "hold": 24},
        {"fast": 20, "slow": 100, "lookback": 40, "stop": 2.0, "rr": 2.5, "hold": 40},
    ],
    "mean_reversion": [
        {"fast": 10, "slow": 40, "z": 1.5, "rsi_low": 35, "rsi_high": 65, "mean_period": 30, "stop": 1.5, "rr": 1.2, "hold": 16},
        {"fast": 10, "slow": 50, "z": 2.0, "rsi_low": 30, "rsi_high": 70, "mean_period": 40, "stop": 1.8, "rr": 1.5, "hold": 24},
    ],
    "momentum": [
        {"fast": 9, "slow": 35, "lookback": 4, "move": 0.003, "stop": 1.5, "rr": 2.0, "hold": 16},
        {"fast": 20, "slow": 50, "lookback": 8, "move": 0.006, "stop": 2.0, "rr": 2.5, "hold": 32},
    ],
    "volatility_breakout": [
        {"fast": 20, "slow": 50, "vol": 1.3, "stop": 1.5, "rr": 2.0, "hold": 16},
        {"fast": 20, "slow": 100, "vol": 1.6, "stop": 2.0, "rr": 2.5, "hold": 24},
    ],
}
FOLDS = ((0.50, 0.65), (0.65, 0.80), (0.80, 0.95))


def run():
    print("--- آزمایش معکوس سیگنال‌ها؛ پژوهش مستقل و بدون تغییر سیگنال زنده ---")
    candles = bt.fetch_history()
    if len(candles) < 1000:
        raise RuntimeError(f"تعداد کندل کافی نیست: {len(candles)}")
    print(f"کندل‌های بسته‌شده: {len(candles)} | روزهای هدف: {bt.DAYS}")
    selected_folds = []
    for fold_no, (train_frac, test_frac) in enumerate(FOLDS, 1):
        split = int(len(candles) * train_frac)
        end = int(len(candles) * test_frac)
        train = candles[:split]
        test = candles[max(0, split - 250):end]
        eligible = []
        print(f"--- بخش {fold_no}: انتخاب فقط با آموزش تا {train_frac*100:.0f}٪ ---")
        for family, configs in FAMILIES.items():
            for config_no, params in enumerate(configs, 1):
                trades = bt.simulate_strategy_family(train, family, params)
                stats = bt._trade_metrics(trades)
                print(
                    f"{family} config={config_no}: train n={stats['n']} "
                    f"avg={stats['avg']*100:+.3f}% PF={stats['pf']:.2f}"
                )
                if stats["n"] >= 25 and stats["avg"] > 0 and stats["pf"] >= 1.10:
                    eligible.append((stats["avg"], family, params, stats))
        if not eligible:
            print("هیچ استراتژی معکوسی در آموزش معیار مثبت و PF>=1.10 نگرفت؛ این fold رد شد.")
            continue
        _, family, params, train_stats = max(eligible, key=lambda x: x[0])
        split_time = candles[split]["time"]
        selected_folds.append((fold_no, family, params, train_stats, test, split_time))
        print(
            f"انتخاب آموزش: {family} | n={train_stats['n']} "
            f"avg={train_stats['avg']*100:+.3f}% PF={train_stats['pf']:.2f}"
        )

    if not selected_folds:
        print("حکم معکوس: هیچ foldای حتی در آموزش واجد شرایط نشد؛ استراتژی معکوس رد شد.")
        return

    original_fee, original_slip = bt.FEE_PER_SIDE, bt.SLIPPAGE_PER_SIDE
    scenario_results = {}
    try:
        for label, multiplier in (("هزینه پایه", 1.0), ("هزینه ۱.۵ برابر", 1.5), ("هزینه ۲ برابر", 2.0)):
            bt.FEE_PER_SIDE = original_fee * multiplier
            bt.SLIPPAGE_PER_SIDE = original_slip * multiplier
            combined = []
            print(f"--- ارزیابی خارج از نمونه: {label} ---")
            for fold_no, family, params, train_stats, test, split_time in selected_folds:
                trades = bt.simulate_strategy_family(test, family, params)
                trades = [t for t in trades if t["entry_time"] >= split_time]
                stats = bt._trade_metrics(trades)
                print(
                    f"fold {fold_no} {family}: OOS n={stats['n']} "
                    f"win={stats['win']*100:.1f}% avg={stats['avg']*100:+.3f}% "
                    f"compound={stats['compound']*100:+.2f}% DD={stats['dd']*100:.2f}% "
                    f"PF={stats['pf']:.2f}"
                )
                combined.extend(trades)
            stats = bt._trade_metrics(combined)
            scenario_results[label] = stats
            print(
                f"تجمیع {label}: n={stats['n']} win={stats['win']*100:.1f}% "
                f"avg={stats['avg']*100:+.3f}% compound={stats['compound']*100:+.2f}% "
                f"DD={stats['dd']*100:.2f}% PF={stats['pf']:.2f}"
            )
            if label == "هزینه پایه":
                ci = bt._bootstrap_mean_ci([t["net"] for t in combined])
                if ci:
                    print(f"Bootstrap بلوکی ۹۵٪: [{ci[0]*100:+.3f}%, {ci[1]*100:+.3f}%]")
                else:
                    print("Bootstrap: تعداد معاملات کمتر از ۲۰ است.")
    finally:
        bt.FEE_PER_SIDE, bt.SLIPPAGE_PER_SIDE = original_fee, original_slip

    base = scenario_results["هزینه پایه"]
    stressed = scenario_results["هزینه ۲ برابر"]
    if base["n"] >= 60 and base["avg"] > 0 and base["pf"] > 1.10 and stressed["avg"] > 0:
        print("حکم: فقط نامزد paper trading؛ اجرای زنده همچنان ممنوع تا forward test.")
    else:
        print("حکم: استراتژی معکوس نیز معیار پذیرش را نگرفت؛ سیگنال زنده قفل بماند.")


if __name__ == "__main__":
    run()
