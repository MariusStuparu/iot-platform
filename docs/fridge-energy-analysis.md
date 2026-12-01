# Fridge Energy Analysis — Hotpoint Ariston NMTM 1921 VWB

Generated: 2026-04-25 | Data source: device_id=181, plug_power_hourly (TimescaleDB)

> **Superseded — see [Correction — 2026-10-13](#correction--2026-10-13) at the end.** The consumption and duty-cycle
> figures below were computed per *sample* over change-only readings and are inflated ~2.5×. The fridge actually
> runs ~33–40% of the time and uses ~350–400 kWh/year; replacing it does not pay back.

---

## Measured Consumption

| Metric                                 | Value                      |
|----------------------------------------|----------------------------|
| Monitoring window                      | Apr 23–25, 2026 (39 hours) |
| Average continuous draw                | 106 W                      |
| Min hourly avg (compressor off)        | 7 W                        |
| Max hourly avg (compressor running)    | 174 W                      |
| Estimated annual consumption           | **~930 kWh/year**          |
| Annual electricity cost (1.10 RON/kWh) | **~1,023 RON/year**        |

### Your Fridge Specs

| Spec                  | Value                             |
|-----------------------|-----------------------------------|
| Model                 | Hotpoint Ariston NMTM 1921 VWB    |
| Total capacity        | 511 L (429L fridge + 82L freezer) |
| Original energy label | A+ (old EU scale, pre-2021)       |
| No Frost              | No — manual defrost only          |
| Width                 | 700 mm                            |
| Height                | 1,810 mm                          |

> **Why 930 kWh is much worse than the A+ label implies:**
> An A+ fridge of this size when new would have consumed ~300–350 kWh/year.
> The measured 930 kWh/year is ~2.7× its original rated consumption.
> Likely causes:
> - Worn door seals (the #1 cause — warm air leaks in constantly)
> - Ice buildup on the evaporator coil (no No Frost = ice accumulates if not
    > manually defrosted regularly, forcing the compressor to run almost
    > continuously to compensate)
    > Under the current 2021 EU energy label scale, this fridge would be rated
    > Class G even if it were brand new (A+ ≈ Class E/F on the new scale).

---

## Post-De-Icing Verification — 2026-06-15

The freezer was manually de-iced on Saturday 2026-06-13. The plug's only
offline event outside platform-wide outages marks it: device_id=181 stopped
reporting at 15:17 UTC and HC3 flagged it `dead` from 15:38 to 16:30 UTC (the
unit unplugged for the defrost). From 16:31 the compressor ran normally; a
separate 10-minute switch-off followed at 17:42–17:52 UTC. This is the second efficiency intervention
after the door-seal replacement; the goal was to rule out evaporator ice as the
cause of the near-continuous compressor running.

### Before / After (device_id=181, `power`)

| Period               | Avg power | Duty cycle | Compressor-off samples |
|----------------------|-----------|------------|------------------------|
| Before (Jun 5–13)    | 123.5 W   | 95.0%      | 5.0%                   |
| After  (Jun 14–15)   | 127.4 W   | **96.3%**  | 3.7%                   |

**Result: no measurable improvement.** The duty cycle — the fraction of time the
compressor actually runs, and the metric that matters — did not drop. A cleared
evaporator should let the compressor rest *more* between cycles (lower duty,
more off-samples); instead it ran marginally more.

### Caveats on the "after" window

- The window is only ~1.5 days and **Jun 14 includes recovery** — after the
  defrost the cabinet was warm and had to pull back down to temperature,
  inflating that day to 133 W. Jun 15 alone settled to 116 W / 95.7% duty,
  i.e. back on the pre-defrost baseline rather than below it.
- Do **not** compare against the April baseline (106 W) directly — it is summer
  now, so warmer ambient raises the load regardless. The valid comparison is the
  within-June before/after above.

---

## Correction — 2026-10-13

**The fridge was never running near-continuously. Every duty-cycle and consumption figure above is an artifact of
the measurement method, and the replacement recommendation built on them (removed from this document) did not hold.**

### What was wrong

The plug publishes a reading only when its value changes (HC3's `FibaroMQTTBridge` diffed against `lastValues`; the
Zigbee2MQTT path since September does the same — see `CLAUDE.md` § Z2M plug readings). A running compressor's wattage
fluctuates, so it emits a reading every minute or so; an idle compressor sits at 0 W and emits **one** reading for the
whole off period. Counting "% of samples above 20 W" therefore measures how *chatty* the plug is, not how long the
compressor runs. The same bias inflates any plain average of samples, including the hourly averages behind the 106 W /
~930 kWh figure in § Measured Consumption.

The correct method is **time-weighted**: each reading holds until the next one (gaps capped at 3 h, longer gaps
excluded), and duty = time above 20 W ÷ covered time. On the same data (Sep 29 – Oct 4), the sample method gives
**93.2%**; the time-weighted method gives **34.3%**.

### Re-run on the raw archive

Raw readings for May/June are past TimescaleDB's 30-day retention, so they were re-read from the Garage Parquet archive
(`sensor_readings/YYYY/MM/DD/data.parquet`). The archive holds device 181 from 2026-04-23 to 2026-06-27, with one gap
from 2026-05-18 08:40 to 2026-05-21 10:20 UTC. Only fully covered days are used.

**Ambient temperature dominates.** Daily duty tracks the kitchen temperature (device 48, `temp_hour_avg`) closely:

> duty % ≈ −32.2 + 2.70 × T_kitchen (°C)  — r = 0.88, n = 60 days

Each extra °C in the kitchen adds ~2.7 points of duty, and the kitchen warmed from ~24 °C to ~27 °C between May and
late June. Before/after comparisons that span weeks must be adjusted for it; the original ones were not.

#### Door seal (week of 2026-05-19; likely inside the May 18–21 data gap)

| Metric (daily mean)      | Before (May 4–17) | After (May 22 – Jun 4) | Welch t |
|--------------------------|-------------------|------------------------|---------|
| Kitchen temperature      | 24.0 °C           | 25.5 °C                | +7.5    |
| Duty, raw                | 33.3%             | 35.6%                  | +2.3    |
| Duty, kitchen-adjusted   | +0.7 pts          | −0.9 pts (Δ −1.6)      | −1.8    |
| Power while running      | 124.0 W           | 124.3 W                | +0.3    |
| Compressor starts / day  | 12.7              | 12.3                   | −0.9    |

Raw duty rose, but entirely because the kitchen got warmer. Adjusted, the new seal shows a **small improvement of
~1.6 points** — suggestive, not statistically solid.

#### De-icing (2026-06-13 evening; Jun 13–14 excluded as recovery)

| Metric (daily mean)      | Before (Jun 5–12) | After (Jun 15–21) | Welch t |
|--------------------------|-------------------|-------------------|---------|
| Kitchen temperature      | 26.9 °C           | 27.0 °C           | +0.7    |
| Duty                     | 39.9%             | 39.7%             | −0.2    |
| Power while running      | 127.2 W           | 126.2 W           | −0.5    |
| Compressor starts / day  | 12.9              | 11.0              | −4.3    |

No change in duty or power. The one real effect is **fewer, longer cycles** (about 2 fewer starts per day, also
holding through Jun 26). A cleaner evaporator plausibly stopped cutting runs short, but total run time — and energy —
stayed the same.

### Corrected consumption

| Period                         | Avg power (time-weighted) | Duty   | Annualised     |
|--------------------------------|---------------------------|--------|----------------|
| Apr 23 – Jun 27 (60 full days) | 44.3 W                    | 36.5%  | ~390 kWh/yr    |
| Sep 29 – Oct 4                 | 40.7 W                    | 34.3%  | ~360 kWh/yr    |
| Energy counter, Oct 6–12       | 0.96 kWh/day              | —      | ~350 kWh/yr    |

The Apr–Jun figure replaces the compressor-start readings (see below) with running power; taken literally, each of
those single instantaneous readings would be held for a full minute and add ~1.6 W.

That is roughly what the A+ label implies for a 511 L unit (~300–350 kWh/yr), not 2.7× it. At 1.10 RON/kWh the
fridge costs **~385–430 RON/year**, not ~1,023. Against the Samsung RB53DG706BS9EO (159 kWh/yr), the saving is
~210–250 RON/year, so the 4,457 RON purchase pays back in **~17–21 years** — past the new unit's own lifetime.
Replacement is not justified on energy grounds.

### Other observations

- **600–2,200 W readings are compressor start-up surges.** All 169 of them (April – mid-September) are a single
  reading taken immediately after a 0 W reading, i.e. at the instant the compressor starts; the next reading is
  always back at ~120 W. The plug feeds only the fridge. HC3 sampled about once a minute, so it caught a fraction of
  the ~12 daily starts; the Zigbee2MQTT plug reports far less often and has caught only two (2026-09-25 14:51,
  2026-10-05 06:45 UTC).
- **Internal fan removed, 2026-10-04/05.** The fridge was unpowered from Oct 4 19:27 to Oct 5 06:43 UTC (the energy
  counter rose only 0.05 kWh). Afterwards cycling roughly doubled: starts 11.5 → 20.6/day, median run 45 → 30 min,
  median off-time 95 → 47 min, power while running 118.5 → 110.0 W, duty 34.3 → 39.6%; daily energy is essentially
  unchanged (0.92 → 0.96 kWh/day). Without air circulation the compartment stratifies: the thermostat sensor sits in
  a small cold pocket that cools fast (short runs) and is quickly warmed again by the rest of the cabinet (short
  off-times). Starts had been a steady 11–13/day from April to early October, so the change is the fan, not drift.
  Expect warmer upper shelves and more compressor starts until the fan is replaced; a replacement should bring the
  cycling back to the pre-Oct-4 pattern.

### Method for future checks

- Use time-weighted duty and power, never per-sample percentages or plain averages over change-only readings.
- Adjust for kitchen temperature, or compare windows with matching kitchen temperatures.
- Exclude data gaps and the recovery day after any intervention that leaves the cabinet warm.
- For energy, prefer the plug's own cumulative `energy` counter (daily max − min), remembering it resets on re-pair.
