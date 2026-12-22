
# ==========================================
# MAIN - V8.1 FIXED REPORTING
# ==========================================

def build_status_message(direction, data4h, data1h,
                         confirmed, trigger_score,
                         triggered, current_price):
    direction_text = {
        "BUY": "🟢 صعودی",
        "SELL": "🔴 نزولی",
        "NEUTRAL": "⚪ خنثی"
    }.get(direction, "نامشخص")

    if direction == "NEUTRAL":
        result = "⚪ بازار جهت قطعی ندارد؛ فعلاً ورود نمی‌کنیم."
    elif not confirmed:
        result = "⏳ تایم یک‌ساعته هنوز جهت ۴ ساعته را تأیید نکرده است."
    elif not triggered:
        result = (
            f"⏳ نقطه ورود ۱۵ دقیقه‌ای کامل نشده "
            f"({trigger_score}/5 شرط). منتظر می‌مانیم."
        )
    else:
        result = "✅ شرایط ورود تأیید شده است."

    return "\n".join([
        "🐋 BTC SIGNAL ANALYZER V8.1",
        "━━━━━━━━━━━━━━━━━━",
        "📊 گزارش تحلیل بیت‌کوین",
        f"قیمت فعلی: {current_price:.2f}",
        "",
        f"جهت ۴ ساعته: {direction_text}",
        f"امتیاز ۴ ساعته: {data4h['score']}/5",
        f"RSI چهار ساعته: {data4h['rsi']:.1f}",
        "",
        f"امتیاز یک‌ساعته: {data1h['score']}/5",
        f"RSI یک‌ساعته: {data1h['rsi']:.1f}",
        "تأیید یک‌ساعته: " + ("✅ بله" if confirmed else "❌ خیر"),
        "",
        (
            f"قدرت ورود ۱۵ دقیقه: {trigger_score}/5"
            if direction != "NEUTRAL" and confirmed
            else "قدرت ورود ۱۵ دقیقه: بررسی نشد"
        ),
        "",
        result,
        "",
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ])


def main():
    state, sha = load_state()

    candles4h = get_candles("4h")
    candles1h = get_candles("1h")
    candles15m = get_candles("15m")

    data4h = analyze_timeframe(candles4h)
    data1h = analyze_timeframe(candles1h)
    data15m = analyze_timeframe(candles15m)

    direction4h = get_main_direction(data4h)

    confirmed = (
        direction4h != "NEUTRAL"
        and confirm_direction(direction4h, data1h)
    )

    current_price = get_live_price()
    candle_time = candles15m[-1]["time"]

    # Manual run from GitHub Actions
    manual_run = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

    # --------------------------------------
    # Monitor existing trade
    # --------------------------------------
    trade = state.get("active_trade")

    if trade:
        opposite = (
            confirmed
            and direction4h != trade["direction"]
        )

        event = monitor_trade(
            trade,
            current_price,
            opposite
        )

        if event:
            if event == "STOP" and trade.get("target1_hit"):
                message = (
                    "🟡 حد سربه‌سر فعال شد!\n"
                    f"قیمت خروج: {current_price:.2f}\n"
                    "معامله با رسیدن به نقطه ورود بسته شد."
                )
            else:
                message = close_message(
                    event, trade, current_price
                )

            if event == "TARGET1":
                state["active_trade"] = trade
            else:
                state["active_trade"] = None

            save_state(state, sha)
            send_telegram(message)
            return

        # On manual request, report current trade status
        if manual_run:
            send_telegram(
                "🐋 وضعیت معامله فعال BTC\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"جهت معامله: {trade['direction']}\n"
                f"قیمت فعلی: {current_price:.2f}\n"
                f"ورود: {trade['entry']:.2f}\n"
                f"حد ضرر فعلی: {trade['stop']:.2f}\n"
                f"هدف اول: {trade['target1']:.2f}\n"
                f"هدف دوم: {trade['target2']:.2f}\n"
                "وضعیت: در حال پیگیری"
            )
        return

    # --------------------------------------
    # Evaluate a new entry
    # --------------------------------------
    triggered = False
    trigger_score = 0

    if confirmed:
        triggered, trigger_score = entry_trigger(
            direction4h,
            candles15m,
            data15m
        )

    # Prevent a second signal on an already-used candle
    candle_already_used = (
        candle_time <= state.get("last_entry_candle", 0)
    )

    if (
        direction4h != "NEUTRAL"
        and confirmed
        and triggered
        and not candle_already_used
    ):
        trade = create_signal(
            direction4h,
            candles15m
        )

        state["active_trade"] = trade
        state["last_entry_candle"] = candle_time

        save_state(state, sha)

        send_telegram(
            signal_message(trade)
            + f"\nقدرت ورود: {trigger_score}/5"
            + f"\nقیمت لحظه‌ای بازار: {current_price:.2f}"
        )
        return

    # --------------------------------------
    # Send analysis report
    # --------------------------------------
    message = build_status_message(
        direction4h,
        data4h,
        data1h,
        confirmed,
        trigger_score,
        triggered and not candle_already_used,
        current_price
    )

    if candle_already_used:
        message += "\n\n⚠️ این کندل قبلاً برای سیگنال استفاده شده است."

    # Avoid repeated scheduled messages.
    # Manual requests always receive a report.
    report_key = (
        f"{candle_time}-{direction4h}-{confirmed}-"
        f"{trigger_score}-{triggered}"
    )

    if manual_run or state.get("last_report_key") != report_key:
        send_telegram(message)
        state["last_report_key"] = report_key
        save_state(state, sha)


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        print("ERROR:", error)

        try:
            send_telegram(
                "❌ خطای BTC SIGNAL ANALYZER:\n"
                + str(error)[:1000]
            )
        except Exception:
            pass
