from pathlib import Path
from datetime import datetime, timedelta
from nordpool import elspot
import pytz
import bisect
import os

from app_paths import bundle_dir, output_dir as default_output_dir
from battery_optimizer import (
    StationConfig,
    StationState,
    compute_charge_discharge_ratio,
    rerun_for_remaining_day,
)
from excel_output import build_color_map, generate_formatted_excel
from station_config import calculate_usable_battery_capacity, load_config

# Config values (StationConfig fields, total_battery_capacity,
# bottom_unusable_pct, red_line_threshold) now live in station_config.py /
# config.json, editable from the GUI's config window. This module-level
# snapshot is only a fallback default for callers that don't go through
# run_nordpool() (e.g. direct StationConfig-needing calls); run_nordpool()
# itself always reloads fresh so GUI-saved changes apply on the next run
# without restarting the app.
_DEFAULT_APP_CFG = load_config()
BASE_CFG = _DEFAULT_APP_CFG.station_config()

# OTHER CONFIG VALUES
total_battery_capacity = _DEFAULT_APP_CFG.total_battery_capacity
bottom_unusable_pct = _DEFAULT_APP_CFG.bottom_unusable_pct
top_unusable_pct = 5 # 5% of battery capacity is unusable (top) — not currently used below
red_line_threshold = _DEFAULT_APP_CFG.red_line_threshold

# Where excel_template.xlsx (a bundled, read-only resource) lives. Uses
# bundle_dir() rather than raw __file__ so this still resolves correctly
# once frozen by PyInstaller — see README.md.
SCRIPT_DIR = str(bundle_dir())


def datetime_to_slot_index(dt: datetime, slots: list[datetime]) -> int:
    """
    Return the index in *slots* of the first datetime >= *dt*.

    - If *dt* matches a datetime in *slots* exactly, return that index.
    - If *dt* falls between two entries, return the index of the next one.
    - Raises ValueError if *dt* is after the last entry in *slots*.
    """
    index = bisect.bisect_left(slots, dt)

    if index >= len(slots):
        raise ValueError(
            f"{dt} is after the last slot ({slots[-1]}); no valid slot exists."
        )

    return index


def battery_optimizer_run(prices: list[float], state: StationState, slots_elapsed: int, cfg: StationConfig):
    """
    Run the battery optimizer and return the result, starting from the given state and slot index.
    """
    print("=" * 78)
    print(f"  P = {state.station_power:.4f} MW  |  "
          f"Charge:discharge ratio X (informational only, not a solver "
          f"constraint) = {compute_charge_discharge_ratio(state.station_power, cfg):.4f}  |  "
          f"Battery = {state.battery_level:.4f} MWh")
    print("=" * 78)

    result = rerun_for_remaining_day(
            remaining_prices = prices[slots_elapsed:],
            cfg              = cfg,
            updated_state    = state,
            slots_elapsed    = slots_elapsed,
        )
    return result


def fetch_prices():
    """
    Fetch electricity prices from nordpool, in Riga time, from 14:00 today to
    the end of tomorrow. If tomorrow's prices aren't published yet (e.g. after
    midnight), the window moves back one day: 14:00 yesterday to the end of today.
    Returns: dictionary with "datetime" and "price" lists.
    throws: ValueError if the prices cannot be fetched.
    """
    riga_tz = pytz.timezone('Europe/Riga')
    today = datetime.now(riga_tz).date()
    prices_spot = elspot.Prices()

    def fetch_day(day):
        return prices_spot.fetch(end_date=day, areas=["LV"], resolution=15)

    first_day = today
    today_prices = fetch_day(today)
    tomorrow_prices = fetch_day(today + timedelta(days=1))
    if tomorrow_prices:
        days = [today_prices, tomorrow_prices]
    else:
        first_day = today - timedelta(days=1)
        days = [fetch_day(first_day), today_prices]

    if not all(days):
        raise ValueError("Failed to fetch prices from Nordpool. Try again later.")

    window_start = riga_tz.localize(datetime(first_day.year, first_day.month, first_day.day, 14))
    slots = [
        (entry["start"].astimezone(riga_tz), entry["value"])
        for day in days
        for entry in day["areas"]["LV"]["values"]
        if entry["start"] >= window_start
    ]
    prices_list = {
        "datetime": [start for start, _ in slots],
        "price": [price for _, price in slots],
    }

    if first_day != today:
        window_end = prices_list["datetime"][-1] + timedelta(minutes=15)
        print(f"WARNING: Tomorrow's prices aren't published yet. Using prices from "
              f"{window_start:%d.%m.%Y %H:%M} to {window_end:%d.%m.%Y %H:%M}.")

    return prices_list


# ── Live (Nordpool) run ──────────────────────────────────────────────────────

def _run_nordpool_from(
    target: datetime | None,
    station_power: float,
    battery_pct: float,
    initial_charge_price: float,
    output_dir: str | Path | None,
) -> Path:
    """
    Shared implementation for run_nordpool() (from 14:00) and
    run_nordpool_from_now() (from the current moment): fetch live Nordpool
    prices, run the battery optimizer starting at `target` (None means the
    first fetched price, at 14:00), and write a formatted output workbook.
    Returns the path to the generated .xlsx.

    Progress is reported via plain `print()` calls, same as the rest of
    this module — callers that want to capture it (e.g. a GUI) can redirect
    stdout around the call.
    """
    # Reload config fresh on every run so a change saved from the GUI's
    # config window takes effect on the very next run, without needing to
    # restart the app.
    app_cfg = load_config()
    cfg = app_cfg.station_config()

    # Defaults to the OS-managed per-user output folder (see README.md),
    # not SCRIPT_DIR — once packaged, SCRIPT_DIR is inside the app bundle,
    # and generated workbooks would be lost every time the app updates.
    out_dir = Path(output_dir) if output_dir is not None else default_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Fetching prices from nordpool...")
    prices_list = fetch_prices()
    print("=" * 78)
    print(f"Fetched {len(prices_list['price'])} electricity prices")

    if target is None:
        target = prices_list["datetime"][0]
        if target.date() < datetime.now(target.tzinfo).date():
            print(f"WARNING: This schedule starts at 14:00 yesterday ({target:%d.%m.%Y}). "
                  f"To plan from the current time, use \"Run from now\".")

    slot_index = datetime_to_slot_index(target, prices_list["datetime"])
    print(f"Running battery optimizer from {target} (slot index {slot_index})...")

    result = battery_optimizer_run(
        prices=prices_list["price"],
        state=StationState(
            station_power=station_power,
            battery_level=calculate_usable_battery_capacity(battery_pct, app_cfg),
            initial_charge_price=initial_charge_price,
        ),
        slots_elapsed=slot_index,
        cfg=cfg,
    )
    print("Battery optimizer run complete.")
    print(f"  BATTERY SCHEDULE  —  {result.slots_optimised} slots  |  "
          f"Expected revenue: {result.total_revenue:.2f} EUR")
    print("=" * 78)

    src_filepath = os.path.join(SCRIPT_DIR, "excel_template.xlsx")
    timestamp = datetime.now(target.tzinfo).strftime("%Y%m%d_%H%M%S")
    dst_filepath = str(out_dir / f"output_{timestamp}.xlsx")

    generate_formatted_excel(
        template_path=src_filepath,
        output_path=dst_filepath,
        schedule=result.schedule,
        prices=prices_list["price"],
        threshold=app_cfg.red_line_threshold,
        color_map=build_color_map(app_cfg),
        station_power=station_power,
        first_date=prices_list["datetime"][0].date(),
        start_index=slot_index,
    )

    print(f"Done. Output saved to {dst_filepath}")
    return Path(dst_filepath)


def run_nordpool(
    station_power: float,
    battery_pct: float = 12.0,
    initial_charge_price: float = 0.0,
    output_dir: str | Path | None = None,
) -> Path:
    """
    Run the optimizer from 14:00 today, or from 14:00 yesterday if tomorrow's
    prices aren't published yet.
    """
    return _run_nordpool_from(None, station_power, battery_pct, initial_charge_price, output_dir)


def run_nordpool_from_now(
    station_power: float,
    battery_pct: float = 12.0,
    initial_charge_price: float = 0.0,
    output_dir: str | Path | None = None,
) -> Path:
    """
    Run the optimizer to the end of the known prices, starting right now — a
    rerun, e.g. after the station's actual power output has drifted from what
    was assumed at the last 14:00 run.
    """
    riga_tz = pytz.timezone('Europe/Riga')
    now = datetime.now(riga_tz)
    return _run_nordpool_from(now, station_power, battery_pct, initial_charge_price, output_dir)


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    run_nordpool(station_power=0.310)
