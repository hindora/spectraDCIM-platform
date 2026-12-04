# Alarm or alert: the reviewed list

Approved and built on 2026-12-04 (migration 0147). "Today" in the tables below is how it was before. Change a class in Settings > Alarm rules > Alarm or alert.

Settled while building:

- Sensors that go quiet are alerts only when mounted in a rack. The free-standing ones are smoke detectors, fuel gauges, hydrogen and water instruments, and stay alarms. Floor PDUs stay alarms too.
- "Server powered off" from a server's controller had nothing that ended it. "Powered on" now does.

## The test

A condition is an **alarm** if any of these is true:

- somebody on shift must do something within about an hour;
- a safety or backup system is not working.

Otherwise it is an **alert**: it needs attention, not now. An early sign is also an alert when a worse limit behind it is already an alarm, however short its own time is.

Today the class follows severity instead: Critical and Major are alarms, the rest are alerts. Two things go wrong:

- Conditions with hours to respond are alarms, and a trace of smoke is not.
- One condition can be both. A warm rack is an alert when we poll it and an alarm when the sensor sends a trap, because the vendor calls it Major.

"Time" below is how long an operator has before the consequence starts, from the platform's response guidance (`core/response_guide.py`). That text is itself a draft no site has reviewed. "30 days" is how often it was raised on Faber, copies and consequences included; Faber is a simulator with injected faults, so it shows volume here and not at a real site.

## Alarm today, suggest alert

| Condition | Time | 30 days | Why |
|---|---|---|---|
| `endpoint_unreachable` **on servers, sensors and PDUs only** | 30 min | 7,982 | One quiet server or probe is a ticket. On cooling, power, fire and network equipment it stays an alarm: there we are blind to something that can take a room down. |
| `ambient_temp_high` | 30 min | 857 | Warm, not harmful yet. The critical limit (38 or 40 °C, by sensor) is the alarm. |
| `pdu_temp_high` | 30 min | 166 | Warm rack air, read at the PDU. The rack sensor's and the servers' own critical limits are the alarms. The PDU has a critical one only as a trap, so a polled one should be added first. |
| `sensor_mid_temp_high` | 30 min | 0 | Warm air inside a rack. Intake critical is the alarm. |
| `sensor_outlet_temp_high` | 30 min | 0 | Hot exhaust on its own is normal at high load. |
| `humidity_high` | 60 min | 0 | Corrosion takes days. The critical limit (80 %) is the alarm. |
| `pdu_humidity_high` | 60 min | 0 | The rack sensor's critical limit is the alarm. The PDU has none of its own. |
| `humidity_low` | 240 min | 205 | A handling risk. Four hours to respond. |
| `sensor_high_airflow` | 240 min | 0 | Wasted energy, four hours to respond. |
| `battery_temp_high` | 60 min | 0 | Shortens battery life. The critical limit (35 °C) is the alarm. |
| `battery_low_health` | - | 0 | Ageing. Plan the replacement; a failed battery is its own alarm. |
| `cpu_high` | 60 min | 2 | The application owner's matter. On network equipment, above 95 % stays an alarm. |
| `memory_high` | 60 min | 0 | The application owner's matter. |
| `psu_failure` | 120 min | 0 | The other supply carries the load. Replace it this week. |
| `pdu_load_high` | 30 min | 6 | 80 % means add nothing here. 90 % is the alarm. |
| `bulk_fuel_low` | 240 min | 0 | Order fuel. The critical limit (15 %) is the alarm. |
| `makeup_water_low` | 240 min | 0 | Four hours to respond. The critical limit (20 %) is the alarm. |
| `power_factor_low` | - | 0 | An efficiency and billing matter. |
| `phase_imbalance` | - | 0 | Rebalance the load when planned. Losing a phase is its own alarm. |
| `collector_duplicate` | 30 min | 0 | A platform setting to correct; readings still arrive. |
| `auth_failure` | 60 min | 0 | Fix the credentials. Repeated refusals from an unknown source would need their own alarm, which we do not have. |

## Alert today, suggest alarm

| Condition | Time | 30 days | Why |
|---|---|---|---|
| `smoke_alert` | 10 min | 0 | Somebody must go and look within minutes. This is the one I would change first. |
| `ats_not_in_auto` | 60 min | 0 | The site will not transfer by itself if the power fails. |
| `generator_fuel_loss` | 60 min | 7 | A possible leak or theft. No other alarm covers it. |
| `door_held_open` | 15 min | 0 | Somebody has to go and close it. |
| `server_power_off` (when the server's own controller reports it) | 30 min | 1 | The trap for the same thing is already an alarm. Planned work is held back by its maintenance window. |
| `Alarm_HighCHWSupply` (equipment point) | - | 24 | Chilled water is too warm: rooms follow in about 15 minutes. |
| `Alarm_CondPressLimit` (equipment point) | - | 0 | The chiller is cutting back to avoid tripping. Acting now can save it. |
| `Alarm_Transfer` (equipment point, generator) | - | 0 | The trap for the same thing is already critical. |

## Looked at and left alone

| Condition | Why |
|---|---|
| generator_low_fuel | Four hours, but it has no worse limit behind it. If it were an alert, an empty tank would never be an alarm. |
| gas_agent_pressure_low | The room may have no fire suppression. |
| fire_panel_trouble, fire_panel_supervisory | The fire system may not work when needed. |
| ups_battery_failure, charger, rectifier, generator_battery_failure | The load is fine, but the backup is gone and nobody knows when it will be needed. |
| plant_unit_stopped | A cooling unit has stopped. |
| link_down | A network path or its spare is gone. |
| collector_stale, ingest_stalled | We cannot see part or all of the site. |
| All temperature criticals | 10 minutes to act. |
| telemetry_stale, inlet_temp_high, cpu_temp_high, dew_point_high (alerts) | Early signs. The worse condition behind each is already an alarm. |

## What it would change

Measured on Faber's last 30 days, each reading counted once, `server_power_off` not included:

| | Today | With this list |
|---|---|---|
| Alarms raised | 19,184 | 14,603 |
| Alarms outside any incident, one per device and condition | 1,094 | 600 |

Most of that is `endpoint_unreachable` on servers, sensors and PDUs: 4,147 of the 7,982.

## Decisions (all approved as suggested)

1. **Unreachable servers, sensors and PDUs: alert?** The biggest change. Suggested: yes.
2. **One failed power supply: alert?** Suggested: yes. Say no if your service agreement promises same-shift replacement.
3. **PDU at 80 %: alert?** Suggested: yes. Say no if the A and B feeds are sized so that 80 % on one means an overload when the other is lost.
4. **Door held open: alarm?** Suggested: yes for secured rooms.
5. **Early warnings from analytics stay alerts?** For example, a pump that did not prove flow or a chiller whose condenser is climbing. They have 5 to 15 minutes, but they are calculated and not yet proven accurate. Suggested: yes, stay alerts, with `generator_fuel_loss` the one exception.
6. **Should severity follow?** Otherwise the panel shows "Major alert". Suggested: yes. A condition moved to alert shows at most Minor, and one moved to alarm at least Major.

## What was built

- A polled critical temperature limit for PDUs.
- The class stored on the condition, so a poll and a trap agree. Before, only polled rules could hold one.
- A class per device type for `endpoint_unreachable`, and per point for `equipment_alarm`.
- The class shown and editable in the rule editor, with who changed it and when.
- New alarms only. History keeps the class it was raised with, so past counts do not move.
- Emails and tickets send alarms only by default, so they follow this list.

## Every condition with a rule, a trap or a history

Class today: "both" means it depends on who reported it, or on how bad it is.

### Cooling

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `chiller_flow_loss` | Critical | alarm | alarm | 5 min |
| `chiller_high_pressure` | Critical | alarm | alarm | 5 min |
| `chiller_low_evap_temp` | Major | alarm | alarm | - |
| `crah_airflow_loss` | Major | alarm | alarm | - |
| `crah_filter_dirty` | Minor | alert | alert | - |
| `crah_high_temp` | Major | alarm | alarm | - |
| `crah_low_delta_t` | Minor | alert | alert | 240 min |
| `crah_supply_over_setpoint` | Minor | alert | alert | 15 min |
| `makeup_water_critical` | Critical | alarm | alarm | 30 min |
| `makeup_water_low` | Major | alarm | **alert** | 240 min |
| `plant_unit_stopped` | Major | alarm | alarm | - |
| `pump_failed_to_prove` | Minor | alert | alert | 10 min |
| `pump_fault` | Major | alarm | alarm | - |
| `pump_low_flow` | Major | alarm | alarm | - |
| `supply_temp_high` | Critical | alarm | alarm | - |
| `tower_high_vibration` | Major | alarm | alarm | - |
| `tower_low_basin` | Major | alarm | alarm | - |
| `valve_actuator_fault` | Critical | alarm | alarm | - |
| `valve_hunting` | Warning | alert | alert | 120 min |

### Environmental

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `airflow_alert` | Major | alarm | alarm | 30 min |
| `ambient_temp_critical` | Critical | alarm | alarm | 10 min |
| `ambient_temp_high` | Major, Warning | both | **alert** | 30 min |
| `ambient_temp_low` | Warning | alert | alert | 120 min |
| `dew_point_alert` | Critical | alarm | alarm | 30 min |
| `dew_point_critical` | Critical | alarm | alarm | 30 min |
| `dew_point_high` | Warning | alert | alert | 30 min |
| `dew_point_low` | Warning | alert | alert | 240 min |
| `humidity_alert` | Major | alarm | alarm | 60 min |
| `humidity_critical` | Critical | alarm | alarm | 60 min |
| `humidity_high` | Major, Warning | both | **alert** | 60 min |
| `humidity_low` | Major, Warning | both | **alert** | 240 min |
| `hydrogen_critical` | Critical | alarm | alarm | now |
| `hydrogen_high` | Major | alarm | alarm | 30 min |
| `inlet_temp_critical` | Critical | alarm | alarm | 10 min |
| `inlet_temp_high` | Warning | alert | alert | 30 min |
| `inlet_temp_low` | Warning | alert | alert | 120 min |
| `pdu_humidity_high` | Major | alarm | **alert** | 60 min |
| `pdu_temp_high` | Major | alarm | **alert** | 30 min |
| `sensor_ambient_temp_high` | Major | alarm | alarm | 30 min |
| `sensor_high_airflow` | Major | alarm | **alert** | 240 min |
| `sensor_low_airflow` | Critical | alarm | alarm | 30 min |
| `sensor_mid_temp_high` | Major | alarm | **alert** | 30 min |
| `sensor_outlet_temp_high` | Major | alarm | **alert** | 30 min |
| `smoke_detected` | Critical | alarm | alarm | now |

### Fire

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `fire_alarm_active` | Critical | alarm | alarm | now |
| `fire_panel_supervisory` | Major | alarm | alarm | 60 min |
| `fire_panel_trouble` | Major | alarm | alarm | 60 min |
| `gas_agent_pressure_low` | Major | alarm | alarm | 240 min |
| `gas_agent_released` | Critical | alarm | alarm | now |
| `gas_release_imminent` | Critical | alarm | alarm | now |
| `smoke_action` | Major | alarm | alarm | 2 min |
| `smoke_alert` | Minor | alert | **alarm** | 10 min |
| `smoke_fire` | Critical | alarm | alarm | now |

### It equipment

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `cpu_high` | Major, Warning | both | **alert** | 60 min |
| `cpu_high_usage` | Major | alarm | alarm | 60 min |
| `cpu_saturated` | Critical, Major | alarm | alarm | 60 min |
| `cpu_temp_critical` | Critical | alarm | alarm | 10 min |
| `cpu_temp_high` | Warning | alert | alert | 10 min |
| `device_restarted` | Info | alert | alert | - |
| `fan_failure` | Critical | alarm | alarm | 120 min |
| `memory_high` | Major, Warning | both | **alert** | 60 min |
| `psu_failure` | Major | alarm | **alert** | 120 min |
| `rack_failure` | Critical | alarm | alarm | 10 min |
| `server_power_off` | Major | alarm | **alarm** | 30 min |
| `temperature_alert` | Critical | alarm | alarm | - |

### Network

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `bgp_session_down` | Critical | alarm | alarm | 15 min |
| `link_down` | Major | alarm | alarm | 15 min |
| `link_flap` | Critical | alarm | alarm | 30 min |

### Other

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `ats_engine_start` | Info | alert | alert | - |
| `ats_returned_to_auto` | Info | alert | alert | - |
| `battery_disconnected` | Critical | alarm | alarm | - |
| `battery_failure` | Critical | alarm | alarm | - |
| `battery_low_health` | Major | alarm | **alert** | - |
| `breaker_tripped` | Critical | alarm | alarm | - |
| `bypass_active` | Major | alarm | alarm | - |
| `charger_failure` | Critical | alarm | alarm | - |
| `chw_flow_loss` | Critical | alarm | alarm | - |
| `chw_return_temp_high` | Major | alarm | alarm | - |
| `chw_supply_temp_critical` | Critical | alarm | alarm | - |
| `chw_supply_temp_high` | Major | alarm | alarm | - |
| `ct_basin_temp_high` | Major | alarm | alarm | - |
| `cw_return_temp_high` | Major | alarm | alarm | - |
| `cw_supply_temp_critical` | Critical | alarm | alarm | - |
| `cw_supply_temp_high` | Major | alarm | alarm | - |
| `fan_under_speed` | Major | alarm | alarm | - |
| `frequency_out_of_range` | Major | alarm | alarm | - |
| `generator_failed_to_start` | Critical | alarm | alarm | - |
| `generator_overload` | Critical | alarm | alarm | - |
| `generator_running` | Critical | alarm | alarm | - |
| `generator_stopped` | Info | alert | alert | - |
| `generator_transfer_switch` | Critical | alarm | alarm | - |
| `input_voltage_high` | Major | alarm | alarm | - |
| `input_voltage_low` | Major | alarm | alarm | - |
| `mcc_bus_dead` | Critical | alarm | alarm | - |
| `mpp_bus_dead` | Major | alarm | alarm | - |
| `mpp_overload` | Major | alarm | alarm | - |
| `mpp_overload_critical` | Critical | alarm | alarm | - |
| `pdu_frequency_fault` | Major | alarm | alarm | - |
| `phase_imbalance` | Major | alarm | **alert** | - |
| `power_factor_low` | Major | alarm | **alert** | - |
| `rectifier_failure` | Critical | alarm | alarm | - |
| `ups_battery_low` | Critical | alarm | alarm | - |
| `voltage_high` | Major | alarm | alarm | - |
| `voltage_low` | Major | alarm | alarm | - |

### Power

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `ats_fail_to_transfer` | Critical | alarm | alarm | 2 min |
| `ats_not_in_auto` | Minor | alert | **alarm** | 60 min |
| `ats_source_lost` | Major | alarm | alarm | 10 min |
| `ats_transfer_emergency` | Critical | alarm | alarm | 10 min |
| `battery_temp_critical` | Critical | alarm | alarm | now |
| `battery_temp_high` | Major | alarm | **alert** | 60 min |
| `bulk_fuel_critical` | Critical | alarm | alarm | 60 min |
| `bulk_fuel_low` | Major | alarm | **alert** | 240 min |
| `generator_battery_failure` | Critical | alarm | alarm | 60 min |
| `generator_fuel_loss` | Minor | alert | **alarm** | 60 min |
| `generator_low_coolant` | Major | alarm | alarm | 60 min |
| `generator_low_fuel` | Major | alarm | alarm | 240 min |
| `generator_overcrank` | Critical | alarm | alarm | 10 min |
| `generator_temp_high` | Major | alarm | alarm | 10 min |
| `ground_fault` | Critical | alarm | alarm | - |
| `outlet_current_high` | Major | alarm | alarm | - |
| `outlet_failure` | Critical | alarm | alarm | - |
| `outlet_off` | Major | alarm | alarm | - |
| `outlet_on` | Info | alert | alert | - |
| `pdu_load_critical` | Critical | alarm | alarm | 30 min |
| `pdu_load_high` | Major | alarm | **alert** | 30 min |
| `power_draw_high` | Major | alarm | alarm | - |
| `power_load_high` | Major | alarm | alarm | 30 min |
| `switchgear_breaker_trip` | Critical | alarm | alarm | 10 min |
| `switchgear_bus_fault` | Critical | alarm | alarm | now |
| `transformer_oil_temp_critical` | Critical | alarm | alarm | 30 min |
| `transformer_oil_temp_high` | Major | alarm | alarm | 30 min |
| `transformer_winding_temp_critical` | Critical | alarm | alarm | 30 min |
| `transformer_winding_temp_high` | Major | alarm | alarm | 30 min |
| `ups_on_battery` | Critical | alarm | alarm | 2 min |
| `ups_output_overload` | Critical | alarm | alarm | 10 min |
| `ups_phase_failure` | Critical | alarm | alarm | 15 min |

### Security

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `door_held_open` | Minor | alert | **alarm** | 15 min |

### Visibility

| Condition | Severity | Today | Suggested | Time |
|---|---|---|---|---|
| `assignment_stale` | Warning | alert | alert | 30 min |
| `auth_failure` | Major | alarm | **alert** | 60 min |
| `collector_capacity_high` | Major, Warning | both | by severity | 30 min |
| `collector_degraded` | Warning | alert | alert | 30 min |
| `collector_duplicate` | Major | alarm | **alert** | 30 min |
| `collector_misconfigured` | Warning | alert | alert | 30 min |
| `collector_stale` | Critical, Warning | both | by severity | 30 min |
| `discovery_missing` | Warning | alert | alert | - |
| `discovery_replaced` | Minor | alert | alert | - |
| `endpoint_unreachable` | Major | alarm | **alert** on servers, sensors, PDUs | 30 min |
| `ingest_lag_high` | Critical, Warning | both | by severity | 15 min |
| `ingest_stalled` | Critical | alarm | alarm | 15 min |
| `ingest_worker_stale` | Critical | alarm | alarm | 15 min |
| `pool_below_min_members` | Major, Warning | both | by severity | 30 min |
| `pool_rate_budget_exceeded` | Major, Warning | both | by severity | 30 min |
| `telemetry_stale` | Warning | alert | alert | 60 min |

### Equipment points (`equipment_alarm`)

| Point | Today | Suggested |
|---|---|---|
| `Alarm_CondPressLimit` | alert | **alarm** |
| `Alarm_HighCHWSupply` | alert | **alarm** |
| `Alarm_HighReturnAir` | alert | alert |
| `Alarm_HighTHD` | alert | alert |
| `Alarm_SensorFault` | alert | alert |
| `Alarm_Transfer` | alert | **alarm** |
| `Fan_Fault` | alert | alert |
| `Alarm_Fault` | alarm | alarm |
| `Alarm_HighSupplyTemp` | alarm | alarm |
| `Alarm_Leak` | alarm | alarm |
| `Alarm_Overcurrent` | alarm | alarm |
| `Alarm_PhaseLoss` | alarm | alarm |
