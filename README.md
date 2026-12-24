# Battery Optimizer

A desktop app that schedules a battery at an electricity-generating station. Given 15-minute electricity prices and the station's current power output, it picks the most profitable action for every slot:

- **CHARGE**: store the station's output in the battery instead of selling it.
- **DISCHARGE**: sell the station's output plus energy from the battery.
- **HOLD**: sell the station's output directly and leave the battery alone.

The schedule is written to an Excel workbook with a color-coded price chart. Prices come live from Nordpool (Latvian price area) or from a saved forecast workbook.

- [Getting started](#getting-started)
- [Test mode input files](#test-mode-input-files)
- [How the algorithm works](#how-the-algorithm-works)
- [Settings](#settings)
- [Where files are stored](#where-files-are-stored)
- [Project structure](#project-structure)
- [Building and releasing](#building-and-releasing)

## Getting started

Requires Python 3.13.

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # Windows
.venv/bin/pip install -r requirements.txt       # macOS / Linux
```

With the virtual environment activated:

```bash
python app.py           # desktop app
python calculator.py    # live run from the command line, using the station power set in the file
```

The app has two tabs:

- **Live (Nordpool)**: enter the station power and battery level, then choose **Run from 14:00** or **Run from now**. The second is for rerunning mid-day when the station's output has changed.

  Prices normally run from 14:00 today to the end of tomorrow. If tomorrow's prices aren't published yet, for example after midnight, the app uses 14:00 yesterday to the end of today and shows a warning in the console. In that case **Run from 14:00** starts at 14:00 yesterday, so use **Run from now** to plan from the current time.
- **Test Mode**: run the same optimizer on a saved workbook.

## Test mode input files

Test mode reads the `BESS (15)` sheet by default:

| Cells | Contents |
|---|---|
| `C3` | Station power in kW (use `--power-unit mw` if the sheet is in MW) |
| `B4:B143` | Time labels, for information only |
| `C4:C143` | 140 prices in EUR/MWh, one per 15-minute slot (35 hours) |

From the command line:

```bash
# One file
python test_from_excel.py path/to/file.xlsx --out schedule.csv --xlsx-out schedule.xlsx

# Every workbook in a folder
python test_from_excel.py --input-dir testing_data --output-dir output
```

The output workbook is a copy of `excel_template.xlsx` with the prices, the schedule and the station power (cell `G1`, in kW) filled in. Cells `A1` and `B1` hold the dates of the two days the prices cover. Test mode uses the day the file is generated and the day after, not the original dates of the saved prices. Bars before the start of the schedule are very light grey, because those slots were not planned. Other sheets in the input file are not carried over. Run with `--help` to see every option.

There is no automated test suite. Changes to the optimizer are checked by running saved days through test mode. `.xlsx` and `.csv` files are gitignored, so those saved days are not in the repository.

## How the algorithm works

The code is in `battery_optimizer.py`. Power is in MW, energy in MWh, prices in EUR/MWh, and one slot is 15 minutes (0.25 h).

### Inputs

| Symbol | Meaning |
|---|---|
| **P** | Station's current power output |
| **C** | Battery's maximum charge and discharge rate |
| **S** | Maximum power that can be sold to the grid |
| **B** | Usable battery capacity |
| **Y** | Battery wear cost per MWh cycled, and the minimum price spread for a trade |
| **T** | Minimum price at which to discharge (must be at least Y) |
| **eff** | Share of discharged energy that reaches the grid (1 − discharge loss) |

### Rate limits

| Rate | Formula | Why |
|---|---|---|
| Charging | `min(C, P)` | All station output goes to the battery, up to the battery's limit |
| Discharging | `min(C, max(0, S − P))` | The station's output is sold first, and the battery fills the rest of the sell limit |
| Overflow | `max(0, P − C)` | Output that can't fit into the battery is sold immediately, even while charging |

### Approach

The schedule is solved as a **mixed-integer linear program (MILP)** using `scipy.optimize.milp`, which runs the HiGHS solver. It considers every possible charge/discharge pairing at once and finds the most profitable combination that respects all the limits, to within HiGHS's default optimality tolerance.

**1. List the candidate trades.** A trade `(i, j)` charges in slot `i` and discharges in a later slot `j`. It is a candidate only if:

- `price[j] − price[i] ≥ Y`, so the spread covers the wear cost, and
- `price[j] ≥ T`, so the selling price is high enough.

Energy already in the battery at the start is treated as one extra source, priced at `initial_charge_price`, that can be paired with any slot.

**2. Define the variables.**

- `q_ij ≥ 0`: the energy moved by each trade. This is continuous.
- `y_i ∈ {0, 1}`: whether slot `i` may charge (1) or discharge (0). A slot can't do both, and this yes/no choice is what makes the problem a MILP rather than a plain linear program.

**3. Maximize total profit after wear:**

```
maximize  Σ q_ij · (price[j] · eff − price[i] − Y)
```

Charging gives up `price[i]` per MWh that could have been sold straight away. Discharging earns `price[j] · eff` per MWh taken from the battery.

**4. Respect the limits:**

| Constraint | Formula |
|---|---|
| Charge limit per slot | `Σ_j q_ij ≤ max_charge_energy · y_i` |
| Discharge limit per slot | `Σ_i q_ij ≤ max_discharge_energy · (1 − y_j)` |
| Energy stored at the start | `Σ_j q_(start, j) ≤ initial battery level` |
| Battery capacity | `0 ≤ battery level ≤ B` at every slot boundary |

### Why Y is a cost and not just a filter

Cycling the battery wears it out, so every MWh cycled has a cost. Take prices of 3, 6, 6 and 9 with `Y = 1` and no losses:

| Schedule | Price gain | Wear | Profit |
|---|---|---|---|
| Buy at 3, sell at 6, buy at 6, sell at 9 | 6 | 2 | **4** |
| Buy at 3, sell at 9 | 6 | 1 | **5** |

Both trades in the first schedule pass the `≥ Y` check, so a filter alone would see the two schedules as equal. Subtracting Y from the profit makes the solver prefer one large cycle, and split it only when the extra cycle pays for its own wear.

Y only affects which schedule is chosen. The reported revenue is the actual sales revenue, with no wear cost deducted.

### Reading the schedule

A charge next to a discharge on the chart doesn't mean the two are paired. The energy may be sold much later, while the nearby discharge uses energy stored earlier at a lower price.

### Charge/discharge ratio X

The console prints a ratio X: the number of slots needed to fill the battery divided by the number needed to empty it at the current P. It is for information only, because the rate limits already account for it.

### Fallback

If SciPy is missing or the solver finds no optimal solution, a greedy method is used instead. It takes the same candidate trades from most to least profitable and accepts whatever still fits, stopping once a trade would no longer make a profit after wear and discharge losses. The result respects the same limits but may earn less. A warning is shown when this happens.

### Performance

The number of candidate trades grows with the square of the number of slots. A 140-slot run has roughly 2,500 to 4,500 trades and solves in under a second. A much longer horizon would need the list of trades to be pruned first.

## Settings

Station limits, economic thresholds and chart colors are edited under **Settings…** in the app. Changes apply from the next run, with no restart needed. **Reset to Defaults** only refills the form, so press **Save** to keep the result.

| Setting | Default |
|---|---|
| Max charge rate (C) | 0.4 MW |
| Max sell rate (S) | 0.5 MW |
| Battery capacity (B) | 0.77353 MWh |
| Min price delta (Y) | 40 EUR/MWh |
| Min discharge price (T) | 52.5 EUR/MWh |
| Discharge loss | 2 % |
| Total battery capacity | 0.932 MWh |
| Unusable share at the bottom of the battery | 12 % |
| Price below which chart labels turn red | 12.5 EUR/MWh |

The battery level is entered as a percentage of *total* capacity. The unusable share is subtracted to get the energy that is actually available.

## Where files are stored

Everything the app writes is kept outside the app itself, so installing a new version never deletes settings or past results.

| What | Location |
|---|---|
| Settings (`config.json`), Windows | `%LOCALAPPDATA%/BatteryOptimizer` |
| Settings, macOS | `~/Library/Application Support/BatteryOptimizer` |
| Settings, Linux | `~/.config/BatteryOptimizer` |
| Output workbooks from the app and live runs | `BatteryOptimizer Output` in your Documents folder |

Read-only files that ship with the app, such as `excel_template.xlsx`, are located with `app_paths.bundle_dir()`. In a packaged build `__file__` doesn't point to a real location, so it uses PyInstaller's `sys._MEIPASS` instead.

## Project structure

| File | Purpose |
|---|---|
| `app.py` | Starts the desktop app |
| `battery_optimizer.py` | The scheduling algorithm |
| `calculator.py` | Live runs: fetches Nordpool prices and runs the optimizer |
| `test_from_excel.py` | Test mode: runs the optimizer on a saved workbook |
| `excel_output.py` | Writes the output workbook, shared by both modes |
| `station_config.py` | Loads and saves settings |
| `app_paths.py` | File locations |
| `version.py` | App version |
| `gui/main_window.py` | Main window, tabs and console |
| `gui/worker.py` | Runs jobs in the background so the window doesn't freeze |
| `gui/runners.py` | Connects the GUI to the two run modes |
| `gui/config_window.py`, `gui/chart_colors_window.py` | Settings dialogs |
| `gui/update_check.py` | Checks GitHub for a newer release |

Notes for making changes:

- `test_from_excel.py` must not import `calculator.py`, which loads the `nordpool` package. Shared code belongs in `excel_output.py` or `station_config.py`, which should stay light on dependencies.
- Each settings dialog edits only some of the settings. Save with `dataclasses.replace(load_config(), ...)` so the others aren't overwritten.
- To add a tab, create a `QWidget` and pass it to `self.tabs.addTab(...)` in `MainWindow`. Calling `start_run` with a function runs it in the background and shows its printed output in the console.

## Building and releasing

```bash
pip install pyinstaller
pyinstaller BatteryOptimizer.spec --noconfirm
```

PyInstaller can only build for the system it runs on, so GitHub Actions builds the macOS and Windows apps on their own machines. The workflows are in `.github/workflows`:

| File | Purpose |
|---|---|
| `release.yml` | Runs when a version tag is pushed: builds both apps, then publishes the release |
| `build-macos.yml` | Builds the macOS `.dmg` |
| `build-windows.yml` | Builds the Windows `.zip` |

**To publish a release**, push a version tag:

```bash
git tag v0.2.0
git push origin v0.2.0
```

This builds and self-tests both apps, then publishes a GitHub release with the `.dmg` and the `.zip`. If either build fails, nothing is published. For a build without a release, open the macOS or Windows workflow in the Actions tab, choose **Run workflow**, and download the result from the run's summary page.

**Installing on Windows.** Extract the whole `.zip` and run `BatteryOptimizer.exe` from the extracted folder. It needs the files next to it, so don't move it out on its own. To update, delete the old folder and extract the new one. The app isn't code-signed, so Windows may show a SmartScreen warning the first time.

**Self-test.** Running the built app with `--selftest` checks, without opening a window, that the MILP solver loads, the Excel template is included and HTTPS certificates are available for the update check. It exits with an error code if any check fails.

**Version number.** `version.py` contains `0.0.0-dev` in the repository. Release builds replace it with the tag name, which is also used as the macOS app version.

**Update notification.** On startup the app checks GitHub for a newer release in the background and shows a banner with a link if there is one. This works the same on macOS and Windows. If GitHub can't be reached, nothing is shown and the app works as normal. Development builds (`0.0.0-dev`) skip the check.

**Icons.** `assets/icon.png` is the original. The Windows `icon.ico` made from it is committed, while the macOS `icon.icns` is generated during the GitHub Actions build because it needs Apple's tools.

**Dependencies.** `numpy` and `scipy` are pinned together. Read the comments in `requirements.txt` before changing either version.
